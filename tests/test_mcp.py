"""Offline MCP boundary tests; no credentials or production writes."""
import unittest
import json
import os
from pathlib import Path
import sys

import httpx
from mcp.server.mcpserver.exceptions import ToolError
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from app.mcp_server import API, MCPSettings, create_server
import test_catalog as catalog_fixture


def config(**kwargs):
    return MCPSettings(_env_file=None, warehouse_api_key="", **kwargs)


class MCPTests(unittest.IsolatedAsyncioTestCase):
    async def test_public_tools_and_validation(self):
        seen = []

        def handler(request):
            seen.append(request)
            return httpx.Response(200, json={"items": [], "total": 0})

        server = create_server(config(), transport=httpx.MockTransport(handler))
        self.assertEqual({t.name for t in await server.list_tools()},
                         {"search_products", "get_product", "catalog_options", "check_delivery"})
        result = await server.call_tool("search_products", {"q": "millet", "page_size": 5})
        self.assertFalse(result.is_error)
        self.assertEqual(seen[0].url.params["q"], "millet")
        self.assertNotIn("x-warehouse-key", seen[0].headers)
        with self.assertRaises(ToolError):
            await server.call_tool("search_products", {"page_size": 101})
        with self.assertRaises(ToolError):
            await server.call_tool("check_delivery", {"pincode": "bad"})
        self.assertEqual(len(seen), 1)

    async def test_staff_auth_and_write_gates(self):
        cfg = MCPSettings(_env_file=None, mcp_enable_staff=True, warehouse_api_key="test-key")
        seen = []

        def handler(request):
            seen.append(request)
            return httpx.Response(200, json=[])

        server = create_server(cfg, transport=httpx.MockTransport(handler))
        names = {t.name for t in await server.list_tools()}
        self.assertIn("list_inventory", names)
        self.assertNotIn("delete_product", names)
        self.assertFalse((await server.call_tool("list_inventory", {})).is_error)
        self.assertEqual(seen[0].headers["x-warehouse-key"], "test-key")
        with self.assertRaisesRegex(ToolError, "writes are disabled"):
            await API(cfg).request("DELETE", "/api/v1/warehouse/products/1", staff=True)
        with self.assertRaises(ValueError):
            create_server(config(mcp_enable_staff=True))
        with self.assertRaises(ValueError):
            create_server(config(mcp_enable_writes=True))

    async def test_conflicts_and_errors_are_redacted(self):
        cfg = MCPSettings(_env_file=None, mcp_enable_staff=True, mcp_enable_writes=True,
                          warehouse_api_key="private-test-key")
        for status in (401, 409, 422, 500, 307):
            server = create_server(cfg, transport=httpx.MockTransport(
                lambda request: httpx.Response(status, json={"detail": "private-test-key"})))
            with self.assertRaises(ToolError) as error:
                await server.call_tool("delete_product", {"product_id": 1, "version": 2})
            self.assertIn(str(status), str(error.exception))
            self.assertNotIn("private-test-key", str(error.exception))

    async def test_delete_preserves_version(self):
        seen = []

        def handler(request):
            seen.append(request)
            return httpx.Response(204)

        cfg = MCPSettings(_env_file=None, mcp_enable_staff=True, mcp_enable_writes=True,
                          warehouse_api_key="test-key")
        server = create_server(cfg, transport=httpx.MockTransport(handler))
        tools = {t.name: t for t in await server.list_tools()}
        self.assertTrue(tools["delete_product"].annotations.destructive_hint)
        self.assertIn("product", tools["update_product"].input_schema["properties"])
        result = await server.call_tool("delete_product", {"product_id": 7, "version": 3})
        self.assertFalse(result.is_error)
        self.assertEqual(seen[0].method, "DELETE")
        self.assertEqual(seen[0].url.path, "/api/v1/warehouse/products/7")
        self.assertEqual(seen[0].url.params["version"], "3")

    def test_origin_restrictions(self):
        for url in ("http://example.com", "https://user:secret@example.com",
                    "https://example.com?key=secret", "https://example.com/api"):
            with self.assertRaises(ValueError):
                config(mcp_api_base_url=url)


class MCPProtocolTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        catalog_fixture.CatalogTests.setUpClass()

    @classmethod
    def tearDownClass(cls):
        catalog_fixture.CatalogTests.tearDownClass()

    async def test_stdio_product_lifecycle_and_conflict(self):
        env = {**os.environ, "MCP_API_BASE_URL": catalog_fixture.CatalogTests.base,
               "MCP_ENABLE_STAFF": "true", "MCP_ENABLE_WRITES": "true",
               "WAREHOUSE_API_KEY": catalog_fixture.CatalogTests.key}
        executable = sys.executable
        params = StdioServerParameters(command=executable, args=["-m", "app.mcp_server"],
                                       cwd=str(Path(__file__).resolve().parents[1]), env=env)
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as client:
                await client.initialize()
                self.assertIn("create_product", {t.name for t in (await client.list_tools()).tools})
                body = catalog_fixture.CatalogTests().product()
                created = await client.call_tool("create_product", {"product": body})
                self.assertFalse(created.is_error)
                product = json.loads(created.content[0].text)
                ident = product["id"]
                hidden = await client.call_tool("get_product", {"product_id": ident})
                self.assertTrue(hidden.is_error)
                published = await client.call_tool("update_product", {"product_id": ident,
                    "product": {**body, "version": product["version"], "status": "published"}})
                self.assertFalse(published.is_error)
                visible = await client.call_tool("get_product", {"product_id": ident})
                self.assertFalse(visible.is_error)
                stale = await client.call_tool("delete_product", {"product_id": ident, "version": product["version"]})
                self.assertTrue(stale.is_error)
                self.assertIn("409", str(stale.content))
                deleted = await client.call_tool("delete_product", {"product_id": ident,
                    "version": json.loads(published.content[0].text)["version"]})
                self.assertFalse(deleted.is_error)


if __name__ == "__main__":
    unittest.main()
