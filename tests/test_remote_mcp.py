"""Remote partner MCP endpoint, end to end over HTTP, using disposable QA Mongo collections.

A real MCP client connects to /mcp through the full API app, exactly as a
partner's agent would, authenticating with keys issued through the staff API.
"""
import functools
import json
import unittest
from contextlib import asynccontextmanager
from unittest import mock
from uuid import uuid4

import httpx2
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

BASE = "http://testserver"


def payload(result):
    return json.loads(result.content[0].text)


def error_text(result):
    return result.content[0].text if result.content else ""


def live(test):
    """Run a test inside one API lifespan, started and stopped in the test's own task (anyio requires it)."""
    @functools.wraps(test)
    async def wrapped(self):
        async with self.app.router.lifespan_context(self.app), \
                httpx2.AsyncClient(transport=httpx2.ASGITransport(app=self.app), base_url=BASE) as http:
            self.http = http
            await test(self)
    return wrapped


class RemoteMCPTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        from app.core.config import settings
        from app import mongo_repository as db
        if not settings.warehouse_api_key or not settings.mongodb_uri.get_secret_value():
            raise unittest.SkipTest("Needs WAREHOUSE_API_KEY and MongoDB")
        cls.settings, cls.db = settings, db
        cls.old_prefix = settings.mongo_collection_prefix
        cls.prefix = "qa_" + uuid4().hex[:12] + "_"
        settings.mongo_collection_prefix = cls.prefix
        from app.main import app
        cls.app = app
        cls.addClassCleanup(cls.cleanup)

    @classmethod
    def cleanup(cls):
        try:
            for name in cls.db.database().list_collection_names():
                if name.startswith(cls.prefix):
                    cls.db.database().drop_collection(name)
        finally:
            cls.settings.mongo_collection_prefix = cls.old_prefix
            cls.db.close()

    # ---- helpers -----------------------------------------------------------------------
    async def staff(self, method, path, body=None):
        response = await self.http.request(method, f"/api/v1/warehouse/{path}", json=body,
                                           headers={"X-Warehouse-Key": self.settings.warehouse_api_key})
        return response.status_code, (response.json() if response.content else None)

    async def new_client(self, scopes, **extra):
        status, client = await self.staff("POST", "api-clients", {"name": f"QA partner {uuid4().hex[:6]}", "scopes": scopes, **extra})
        self.assertEqual(status, 201, client)
        status, key = await self.staff("POST", f"api-clients/{client['id']}/keys", {"label": "test"})
        self.assertEqual(status, 201, key)
        self.assertTrue(key["key"].startswith("dmk_"))
        return client, key

    @asynccontextmanager
    async def connect(self, key):
        """An MCP client session, as a partner's agent would open it. Opened and closed in the same task."""
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=self.app), base_url=BASE,
                                      headers={"Authorization": f"Bearer {key}"}) as http, \
                streamable_http_client(f"{BASE}/mcp", http_client=http) as (read, write), \
                ClientSession(read, write) as session:
            await session.initialize()
            yield session

    async def status_with(self, key):
        """HTTP status for an MCP initialize request with this key."""
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "qa", "version": "1"}}}
        response = await self.http.post("/mcp", json=init, headers={
            "Accept": "application/json, text/event-stream", "Authorization": f"Bearer {key}"})
        return response.status_code

    async def new_product(self, **changes):
        body = dict(sku="", name="QA ragi flour", description="Food for the remote MCP regression test.", price="120.50",
                    category="Grains & millets", collection="Balanced eating", pack_size="500 g", ingredients="Ragi",
                    allergens="None", storage="Cool and dry", origin="India", stock=4, status="published", **changes)
        status, product = await self.staff("POST", "products", body)
        self.assertEqual(status, 201, product)
        return product

    # ---- tests -------------------------------------------------------------------------
    @live
    async def test_requires_a_valid_key_and_advertises_metadata(self):
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "qa", "version": "1"}}}
        headers = {"Accept": "application/json, text/event-stream"}
        missing = await self.http.post("/mcp", json=init, headers=headers)
        self.assertEqual(missing.status_code, 401)
        self.assertIn("resource_metadata", missing.headers.get("www-authenticate", ""))
        wrong = await self.http.post("/mcp", json=init, headers={**headers, "Authorization": "Bearer dmk_" + "x" * 43})
        self.assertEqual(wrong.status_code, 401)
        metadata = await self.http.get("/.well-known/oauth-protected-resource/mcp")
        self.assertEqual(metadata.status_code, 200)
        self.assertTrue(metadata.json()["resource"].endswith("/mcp"))
        # The rest of the API is unaffected by the root mount.
        self.assertEqual((await self.http.get("/health")).status_code, 200)

    @live
    async def test_scoped_writes_are_versioned_audited_and_published(self):
        product = await self.new_product()
        client, key = await self.new_client(["catalog:read", "inventory:write"])
        async with self.connect(key["key"]) as session:
            await self.scoped_writes(session, client, product)

    async def scoped_writes(self, session, client, product):
        me = payload(await session.call_tool("whoami", {}))
        self.assertEqual(me["client_id"], client["id"])
        self.assertEqual(sorted(me["scopes"]), ["catalog:read", "inventory:write"])

        current = payload(await session.call_tool("get_catalog_product", {"product_id": product["id"]}))
        with mock.patch("app.storefront_sync.publish") as publish:
            updated = payload(await session.call_tool("update_stock", {
                "product_id": product["id"], "version": current["version"], "stock": 37, "location": "B-07"}))
            publish.assert_called_once()
        self.assertEqual((updated["stock"], updated["location"]), (37, "B-07"))
        self.assertEqual(updated["version"], current["version"] + 1)
        self.assertEqual(updated["price"], current["price"])  # untouched fields are preserved

        stale = await session.call_tool("update_stock", {"product_id": product["id"], "version": current["version"], "stock": 1})
        self.assertTrue(stale.is_error)
        self.assertIn("409", error_text(stale))

        denied = await session.call_tool("update_price", {"product_id": product["id"], "version": updated["version"], "price": "99.00"})
        self.assertTrue(denied.is_error)
        self.assertIn("pricing:write", error_text(denied))
        self.assertTrue((await session.call_tool("search_customers", {})).is_error)

        status, audit = await self.staff("GET", "audit")
        mine = [e for e in audit if e["product_id"] == product["id"] and e["actor"] == f"api:{client['id']}"]
        self.assertEqual(len(mine), 1)

        status, log = await self.staff("GET", f"api-activity?client_id={client['id']}")
        tools = {(e["tool"], e["ok"]) for e in log["items"]}
        self.assertIn(("update_stock", True), tools)
        self.assertIn(("update_stock", False), tools)
        self.assertIn(("update_price", False), tools)

    @live
    async def test_pricing_validation_and_shopper_view(self):
        product = await self.new_product()
        _, key = await self.new_client(["catalog:read", "pricing:write"])
        async with self.connect(key["key"]) as session:
            await self.pricing(session, product)

    async def pricing(self, session, product):
        bad = await session.call_tool("update_price", {"product_id": product["id"], "version": product["version"],
                                                       "price": "200.00", "compare_at_price": "150.00"})
        self.assertTrue(bad.is_error)
        self.assertIn("Invalid data", error_text(bad))
        good = payload(await session.call_tool("update_price", {"product_id": product["id"], "version": product["version"],
                                                                "price": "99.00", "compare_at_price": "150.00"}))
        self.assertEqual((good["price"], good["compare_at_price"]), ("99.00", "150.00"))
        shopper = payload(await session.call_tool("get_product", {"product_id": product["id"]}))
        self.assertEqual(shopper["price"], "99.00")

    @live
    async def test_revoked_keys_suspended_clients_and_rate_limits(self):
        client, key = await self.new_client(["catalog:read"], rate_limit_per_minute=5)
        async with self.connect(key["key"]) as session:
            results = [await session.call_tool("catalog_options", {}) for _ in range(6)]
        self.assertFalse(any(r.is_error for r in results[:5]))
        self.assertTrue(results[5].is_error)
        self.assertIn("Rate limit", error_text(results[5]))

        status, _ = await self.staff("DELETE", f"api-clients/{client['id']}/keys/{key['id']}")
        self.assertEqual(status, 200)
        self.assertEqual(await self.status_with(key["key"]), 401)

        other, other_key = await self.new_client(["catalog:read"])
        status, _ = await self.staff("PATCH", f"api-clients/{other['id']}", {"version": other["version"], "status": "suspended"})
        self.assertEqual(status, 200)
        self.assertEqual(await self.status_with(other_key["key"]), 401)

    @live
    async def test_staff_client_management_never_returns_key_hashes(self):
        client, key = await self.new_client(["catalog:read"])
        status, listed = await self.staff("GET", "api-clients")
        self.assertEqual(status, 200)
        self.assertIn("customers:read", listed["scopes"])
        text = json.dumps(listed)
        self.assertNotIn(key["key"], text)
        self.assertNotIn("hash", text)
        status, conflict = await self.staff("PATCH", f"api-clients/{client['id']}", {"version": 99, "name": "Renamed"})
        self.assertEqual(status, 409)
        status, _ = await self.staff("POST", "api-clients", {"name": "Bad", "scopes": ["everything"]})
        self.assertEqual(status, 422)


class StorefrontSyncTests(unittest.TestCase):
    def test_only_successful_storefront_writes_publish(self):
        from app.storefront_sync import affects_storefront
        self.assertTrue(affects_storefront("PUT", "/api/v1/warehouse/products/4", 200))
        self.assertTrue(affects_storefront("PUT", "/api/v1/warehouse/homepage", 200))
        self.assertTrue(affects_storefront("PUT", "/api/v1/warehouse/theme", 200))
        self.assertTrue(affects_storefront("POST", "/api/v1/warehouse/guides/4/approve", 200))
        self.assertTrue(affects_storefront("POST", "/api/v1/warehouse/guides/4/take-down", 200))
        self.assertFalse(affects_storefront("PUT", "/api/v1/warehouse/guides/4", 200))
        self.assertFalse(affects_storefront("POST", "/api/v1/warehouse/guides/4/submit", 200))
        self.assertFalse(affects_storefront("GET", "/api/v1/warehouse/products", 200))
        self.assertFalse(affects_storefront("PUT", "/api/v1/warehouse/products/4", 409))
        self.assertFalse(affects_storefront("POST", "/api/v1/warehouse/api-clients", 201))
        self.assertFalse(affects_storefront("POST", "/api/v1/cart/items", 200))


if __name__ == "__main__":
    unittest.main()
