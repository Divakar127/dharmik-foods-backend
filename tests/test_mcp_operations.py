"""Partner MCP tools for running the store, end to end over HTTP on disposable QA collections."""
import asyncio
import secrets
import unittest
from datetime import date, timedelta
from unittest import mock
from uuid import uuid4

from pydantic import SecretStr

from tests import test_remote_mcp as remote
from tests.test_remote_mcp import error_text, live, payload

YES = "Yes, go ahead"


class ToolCatalogueTests(unittest.TestCase):
    def test_every_tool_names_a_real_scope_that_its_description_mentions(self):
        from app import api_clients
        from app.remote_mcp import create_remote_server
        server = create_remote_server()
        open_tools = set()
        for tool in asyncio.run(server.list_tools()):
            scopes = server.tool_scopes[tool.name]
            self.assertLessEqual(set(scopes), set(api_clients.SCOPES), tool.name)
            for scope in scopes:
                self.assertIn(scope, tool.description, tool.name)
            if not scopes:
                open_tools.add(tool.name)
        self.assertEqual(open_tools, {"whoami", "search_products", "get_product", "catalog_options", "check_delivery"})


class McpOperationsTests(unittest.IsolatedAsyncioTestCase):
    setUpClass = classmethod(remote.RemoteMCPTests.setUpClass.__func__)
    cleanup = classmethod(remote.RemoteMCPTests.cleanup.__func__)
    staff = remote.RemoteMCPTests.staff
    new_client = remote.RemoteMCPTests.new_client
    connect = remote.RemoteMCPTests.connect
    new_product = remote.RemoteMCPTests.new_product

    async def ok(self, session, tool, **args):
        result = await session.call_tool(tool, args)
        self.assertFalse(result.is_error, f"{tool}: {error_text(result)}")
        return payload(result)

    async def refused(self, session, expect, tool, **args):
        result = await session.call_tool(tool, args)
        self.assertTrue(result.is_error, f"{tool} should have been refused")
        self.assertIn(expect, error_text(result))

    async def shop(self, method, path, body=None, headers=None, status=200):
        response = await self.http.request(method, f"/api/v1/{path}", json=body, headers=headers or {})
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    async def cod_order(self, product, quantity=2):
        """A real cash-on-delivery order placed through the shop."""
        claims = {"sub": uuid4().hex, "email": f"{uuid4().hex}@example.com", "name": "QA Customer"}
        with mock.patch.multiple(self.settings, google_client_id="qa.apps.googleusercontent.com", google_client_secret=SecretStr("qa-only")):
            start = await self.shop("POST", "auth/google/start")
            with mock.patch("app.commerce.verify_google", return_value=claims):
                session = await self.shop("POST", "auth/google/callback", {"state": start["state"], "code": "qa", "guest_token": ""})
        headers = {"Authorization": f"Bearer {session['token']}"}
        await self.shop("PATCH", "auth/me", {"name": "QA Customer", "phone": "+919876543210"}, headers)
        cart = await self.shop("GET", "cart", headers=headers)
        cart = await self.shop("PUT", "cart/items", {"product_id": product["id"], "quantity": quantity, "version": cart["version"]}, headers)
        address = {"recipient": "QA Customer", "line1": "123 Test Street", "city": "Chennai", "state": "Tamil Nadu", "postal_code": "600001"}
        order = await self.shop("POST", "orders", {"address": address, "cart_version": cart["version"], "quote_token": cart["quote_token"],
                                "idempotency_key": uuid4().hex, "acknowledge_unpaid": True, "payment_method": "cod"}, headers, 201)
        return order, headers

    def stock(self, product):
        return self.db.collection("products").find_one({"_id": product["id"]})["stock"]

    # ---- tests -----------------------------------------------------------------------
    @live
    async def test_only_permitted_tools_are_listed_and_the_rest_are_still_refused(self):
        _, key = await self.new_client(["catalog:read", "inventory:write"])
        async with self.connect(key["key"]) as session:
            names = {tool.name for tool in (await session.list_tools()).tools}
            self.assertLessEqual({"whoami", "edit_products", "receive_batch", "list_batches"}, names)
            self.assertFalse({"list_orders", "refund_order", "create_product", "search_customers", "update_store_settings"} & names)
            me = await self.ok(session, "whoami")
            self.assertIn("orders:read", me["not_granted"])
            self.assertNotIn("catalog:read", me["not_granted"])
            await self.refused(session, "orders:read", "list_orders")
            await self.refused(session, "settings:manage", "update_store_settings", user_confirmation=YES, checkout={"cod_enabled": True})

    @live
    async def test_quick_product_edits(self):
        first, second = await self.new_product(), await self.new_plain("QA foxtail rava")
        client, key = await self.new_client(["catalog:read", "products:write"])
        async with self.connect(key["key"]) as session:
            listed = await self.ok(session, "list_catalog_products", page_size=100)
            row = next(item for item in listed["items"] if item["id"] == first["id"])
            self.assertEqual((row["version"], row["stock"], row["price"]), (first["version"], 4, "120.50"))
            self.assertNotIn("description", row)
            full = await self.ok(session, "list_catalog_products", page_size=100, detail="full")
            self.assertIn("description", full["items"][0])
            self.assertEqual((await self.ok(session, "list_catalog_products", status="draft"))["total"], 0)

            with mock.patch("app.storefront_sync.publish") as publish:
                done = await self.ok(session, "edit_products", edits=[
                    {"product_id": first["id"], "version": first["version"], "changes": {"search_aliases": ["ragi maavu"]}},
                    {"product_id": second["id"], "version": 99, "changes": {"taste_notes": "Nutty"}},
                    {"product_id": 999999, "version": 1, "changes": {"name": "Nothing"}}])
                publish.assert_called_once()
            self.assertEqual([r["ok"] for r in done["results"]], [True, False, False])
            self.assertIn("409", done["results"][1]["error"])
            self.assertIn("404", done["results"][2]["error"])
            after = await self.ok(session, "get_catalog_product", product_id=first["id"])
            self.assertEqual((after["search_aliases"], after["description"], after["stock"]), (["ragi maavu"], first["description"], 4))
            # The product has no image, an old problem: it is reported, and did not block the edit above.
            self.assertTrue(any("Still to fix" in w for w in done["results"][0]["review_warnings"]))

            await self.refused(session, "price", "edit_products", edits=[{"product_id": first["id"], "version": after["version"], "changes": {"price": "-1"}}])
            wrong = await session.call_tool("edit_products", {"edits": [{"product_id": first["id"], "version": after["version"], "changes": {"colour": "red"}}]})
            self.assertTrue(wrong.is_error)
            # A new problem is refused: this would copy another product.
            await self.refused(session, "Duplicate", "edit_products", edits=[{"product_id": first["id"], "version": after["version"], "changes": {"name": second["name"]}}])
            history = (await session.call_tool("list_product_changes", {"product_id": first["id"]})).content
            self.assertEqual(len(history), 2)  # Created, then edited.
            self.assertTrue(all(f'"product_id": {first["id"]}' in entry.text for entry in history))

        _, stock_key = await self.new_client(["catalog:read", "inventory:write"])
        async with self.connect(stock_key["key"]) as session:
            version = after["version"]
            saved = await self.ok(session, "edit_products", edits=[{"product_id": first["id"], "version": version, "changes": {"stock": 9, "best_before": "2030-01-31"}}])
            self.assertEqual((saved["results"][0]["stock"], saved["results"][0]["best_before"]), (9, "2030-01-31"))
            await self.refused(session, "pricing:write", "edit_products", edits=[{"product_id": first["id"], "version": version + 1, "changes": {"price": "99"}}])
            await self.refused(session, "products:write", "edit_products", edits=[{"product_id": first["id"], "version": version + 1, "changes": {"price": "99", "stock": 1}}])
            cleared = await self.ok(session, "edit_products", edits=[{"product_id": first["id"], "version": version + 1, "changes": {"best_before": None}}])
            self.assertNotIn("best_before", cleared["results"][0])
            gaps = await self.ok(session, "find_catalog_gaps")
            self.assertIn(first["id"], next(i for i in gaps["issues"] if i["issue"] == "no_image")["product_ids"])

    async def new_plain(self, name):
        status, product = await self.staff("POST", "products", dict(name=name, description="Another item for the MCP operations test.", price="80",
            category="Grains & millets", collection="Balanced eating", pack_size="500 g", ingredients="Millet", allergens="None", storage="Cool and dry",
            origin="India", stock=10, status="published"))
        self.assertEqual(status, 201, product)
        return product

    @live
    async def test_batches_drive_stock(self):
        product = await self.new_plain("QA kodo batches")
        _, key = await self.new_client(["catalog:read", "inventory:write", "orders:read"])
        async with self.connect(key["key"]) as session:
            soon, past = (date.today() + timedelta(days=5)).isoformat(), (date.today() - timedelta(days=5)).isoformat()
            state = await self.ok(session, "receive_batch", product_id=product["id"], batch={"lot_code": "B1", "quantity": 6, "best_before": soon})
            self.assertEqual({lot["lot_code"]: lot["quantity"] for lot in state["items"]}, {"B1": 6, "OPENING": 10})
            self.assertEqual(self.stock(product), 16)
            batch = next(lot for lot in state["items"] if lot["lot_code"] == "B1")
            await self.ok(session, "adjust_batch", batch_id=batch["id"], quantity=5, reason="One torn")
            self.assertEqual(self.stock(product), 15)
            current = await self.ok(session, "get_catalog_product", product_id=product["id"])
            await self.refused(session, "batch lots", "edit_products", edits=[{"product_id": product["id"], "version": current["version"], "changes": {"stock": 3}}])
            await self.ok(session, "receive_batch", product_id=product["id"], batch={"lot_code": "OLD", "quantity": 4, "best_before": past})
            alerts = await self.ok(session, "get_stock_alerts", expiring_within_days=10)
            self.assertIn("OLD", [r["lot_code"] for r in alerts["expired"]])
            self.assertIn("B1", [r["lot_code"] for r in alerts["expiring"]])
            self.assertEqual((await self.ok(session, "write_off_expired_batches", user_confirmation=YES))["units"], 4)
            self.assertEqual((await self.ok(session, "trace_batch", batch_id=batch["id"]))["orders"], [])
            await self.refused(session, "404", "trace_batch", batch_id="0" * 32)

    @live
    async def test_orders_returns_and_refunds(self):
        self.db.collection("pages").update_one({"_id": "delivery"}, {"$set": {"enabled": True, "areas": [{"pincode": "600001", "label": "QA area", "enabled": True}]}}, upsert=True)
        product = await self.new_plain("QA samai orders")
        client, key = await self.new_client(["catalog:read", "orders:read", "orders:write", "settings:manage", "customers:read"], rate_limit_per_minute=600)
        _, money_key = await self.new_client(["orders:read", "orders:write", "refunds:write"])
        async with self.connect(key["key"]) as session, self.connect(money_key["key"]) as money:
            await self.ok(session, "update_store_settings", user_confirmation=YES, checkout={"cod_enabled": True, "cod_max_order_value": "5000"})
            order, headers = await self.cod_order(product)
            self.assertEqual(self.stock(product), 8)
            listed = await self.ok(session, "list_orders", view="to_ship")
            self.assertIn(order["number"], [o["number"] for o in listed["items"]])
            seen = await self.ok(session, "get_order", order=order["number"])
            self.assertEqual((seen["id"], seen["shipping_address"]["postal_code"]), (order["id"], "600001"))
            self.assertNotIn("idempotency_key", seen)
            who = await self.ok(session, "get_customer", customer_id=seen["customer_id"])
            self.assertEqual(who["metrics"]["order_count"], 1)

            await self.refused(session, "409", "update_order_status", order=order["id"], from_status="packed", to="shipped")
            await self.refused(session, "refunds:write", "cancel_order", order=order["id"], from_status="processing", user_confirmation=YES)
            missing = await session.call_tool("ship_order", {"order": order["id"], "shipment": {"mode": "manual", "from_status": "processing"}})
            self.assertTrue(missing.is_error)  # No user confirmation, no shipment.
            shipped = await self.ok(session, "ship_order", order=order["number"], user_confirmation=YES,
                                    shipment={"mode": "manual", "from_status": "processing", "courier": "QA Courier", "tracking_number": "QA123"})
            self.assertEqual(shipped["fulfillment_status"], "shipped")
            self.assertIn(f"api:{client['id']}", {e["actor"] for e in shipped["events"]})
            delivered = await self.ok(session, "update_order_status", order=order["id"], from_status="shipped", to="delivered")
            self.assertEqual(delivered["payment_status"], "paid")

            # Customers never see which app handled their order.
            own = await self.shop("GET", f"orders/{order['id']}", headers=headers)
            self.assertNotIn("api:", str(own["events"]))

            back = await self.shop("POST", f"orders/{order['id']}/returns", {"items": [{"product_id": product["id"], "quantity": 1}],
                                   "reason": "damaged", "details": "Pack arrived open", "resolution": "refund"}, headers, 201)
            self.assertEqual((await self.ok(session, "list_returns", status="requested"))["total"], 1)
            await self.ok(session, "process_return", return_id=back["id"], action={"action": "approve", "from_status": "requested"}, user_confirmation=YES)
            refund = {"action": "refund", "from_status": "approved", "reference": "QA-UPI-1"}
            await self.refused(session, "refunds:write", "process_return", return_id=back["id"], action=refund, user_confirmation=YES)
            done = await self.ok(money, "process_return", return_id=back["id"], action=refund, user_confirmation=YES)
            self.assertEqual(done["status"], "refunded")
            await self.refused(money, "409", "refund_order", order=order["id"], refund={"amount": "9999", "reason": "Too much", "reference": "x"}, user_confirmation=YES)
            rest = await self.ok(money, "refund_order", order=order["id"], refund={"amount": "10", "reason": "Goodwill", "reference": "QA-UPI-2"}, user_confirmation=YES)
            self.assertEqual(len(rest["refunds"]), 2)
            own = await self.shop("GET", f"orders/{order['id']}", headers=headers)
            self.assertNotIn("api:", str(own["refunds"]) + str(own["events"]))
            self.assertNotIn("api:", str(await self.shop("GET", f"orders/{order['id']}/returns", headers=headers)))

            second, _ = await self.cod_order(product, 1)
            before = self.stock(product)
            cancelled = await self.ok(money, "cancel_order", order=second["number"], from_status="processing", user_confirmation=YES)
            self.assertEqual((cancelled["fulfillment_status"], self.stock(product)), ("cancelled", before + 1))
            await self.refused(session, "404", "get_order", order="DF-1999-000001")

        # The warehouse itself is still recorded as the warehouse.
        third, _ = await self.cod_order(product, 1)
        status, moved = await self.staff("POST", f"orders/{third['id']}/status", {"to": "packed", "from_status": "processing"})
        self.assertEqual((status, moved["events"][-1]["actor"]), (200, "warehouse"))
        log = (await self.staff("GET", "api-activity?writes_only=true"))[1]["items"]
        self.assertTrue(any(YES in entry["target"] and entry["tool"] == "cancel_order" for entry in log))

    @live
    async def test_promotions(self):
        one, two = await self.new_plain("QA varagu combo"), await self.new_plain("QA thinai combo")
        _, key = await self.new_client(["promotions:manage"])
        async with self.connect(key["key"]) as session:
            code = "QA" + secrets.token_hex(3).upper()
            await self.ok(session, "create_coupon", coupon={"code": code, "kind": "percent", "value": "10", "max_discount": "100", "ends_on": "2030-12-31"})
            changed = await self.ok(session, "edit_coupon", code=code, changes={"active": False, "ends_on": None})
            self.assertEqual((changed["active"], changed["ends_on"], changed["max_discount"], changed["value"]), (False, None, "100.00", "10.00"))
            await self.refused(session, "90%", "edit_coupon", code=code, changes={"value": "95"})
            combo = await self.ok(session, "create_combo", combo={"name": "QA pair", "items": [{"product_id": one["id"]}, {"product_id": two["id"]}], "saving_percent": 10})
            self.assertFalse(combo["visible"])
            live_combo = await self.ok(session, "edit_combo", combo_id=combo["id"], version=1, changes={"active": True, "saving_percent": 20})
            self.assertEqual((live_combo["visible"], live_combo["price"], len(live_combo["items"])), (True, "128.00", 2))
            await self.refused(session, "409", "edit_combo", combo_id=combo["id"], version=1, changes={"active": False})
            listed = await self.ok(session, "list_promotions")
            self.assertEqual((len(listed["coupons"]), len(listed["combos"])), (1, 1))
            await self.ok(session, "delete_combo", combo_id=combo["id"], user_confirmation=YES)
            await self.refused(session, "404", "edit_combo", combo_id=combo["id"], version=2, changes={"active": False})

    @live
    async def test_customer_care_settings_delivery_and_reports(self):
        from app import commerce
        product = await self.new_plain("QA panivaragu care")
        review = uuid4().hex
        self.db.collection("reviews").insert_one({"_id": review, "product_id": product["id"], "user_id": uuid4().hex, "rating": 2, "body": "Too coarse", "author": "QA C.",
                                                  "status": "pending", "created_at": commerce.now(), "updated_at": commerce.now()})
        await self.shop("POST", "contact/enquiries", {"submission_id": str(uuid4()), "name": "QA Person", "email": "qa@example.com", "topic": "order",
                        "subject": "Where is it?", "message": "Please tell me where my order is.", "consent": True}, status=201)
        _, key = await self.new_client(["catalog:read", "support:manage", "settings:manage", "delivery:write", "insights:read"], rate_limit_per_minute=600)
        async with self.connect(key["key"]) as session:
            queue = await self.ok(session, "get_work_queue")
            self.assertEqual((queue["reviews_to_approve"], queue["new_messages"]), (1, 1))

            self.assertEqual((await self.ok(session, "list_reviews"))["total"], 1)
            await self.ok(session, "moderate_review", review_id=review, status="approved", reply="Thank you, we will grind it finer.")
            self.assertEqual((await self.ok(session, "moderate_review", review_id=review, status="approved"))["reply"], "Thank you, we will grind it finer.")

            message = (await self.ok(session, "list_enquiries"))["items"][0]
            noted = await self.ok(session, "update_enquiry", enquiry_id=message["id"], version=message["version"], notes="Called back")
            closed = await self.ok(session, "update_enquiry", enquiry_id=message["id"], version=noted["version"], status="resolved")
            self.assertEqual((closed["status"], closed["notes"]), ("resolved", "Called back"))
            self.assertEqual((await self.ok(session, "list_restock_requests"))["waiting"], 0)
            await self.refused(session, "404", "close_restock_request", request_id="0" * 64, outcome="remove")

            before = await self.ok(session, "get_store_settings")
            saved = await self.ok(session, "update_store_settings", user_confirmation=YES, checkout={"return_window_days": 10}, loyalty_points={"earn_per_100": 3})
            self.assertEqual(saved["saved"], ["checkout", "loyalty"])
            await self.refused(session, "return_window_days", "update_store_settings", user_confirmation=YES, checkout={"return_window_days": 900}, loyalty_points={"earn_per_100": 9})
            after = await self.ok(session, "get_store_settings")
            self.assertEqual((after["checkout"]["return_window_days"], after["loyalty"]["earn_per_100"]), (10, 3))
            self.assertEqual(after["checkout"]["cod_max_order_value"], before["checkout"]["cod_max_order_value"])
            self.assertEqual(after["delivery_slots"], before["delivery_slots"])

            version = (await self.ok(session, "get_delivery_settings"))["version"]
            first = await self.ok(session, "edit_delivery_areas", version=version, delivery_enabled=True,
                                  add=[{"pincode": "641001", "label": "QA Town"}, {"pincode": "641002", "label": "QA Village"}])
            second = await self.ok(session, "edit_delivery_areas", version=first["version"], disable=["641001"])
            self.assertEqual((second["areas"] - first["areas"], first["areas_enabled"] - second["areas_enabled"]), (0, 1))
            await self.refused(session, "409", "edit_delivery_areas", version=version, remove=["641002"])
            await self.refused(session, "Not in the delivery list", "edit_delivery_areas", version=second["version"], remove=["110001"])
            self.assertFalse((await self.ok(session, "check_delivery", pincode="641001"))["available"])

            report = await self.ok(session, "get_sales_report", days=7)
            self.assertEqual(len(report["daily"]), 7)

    @live
    async def test_suppliers(self):
        client, key = await self.new_client(["vendors:manage"])
        async with self.connect(key["key"]) as session:
            vendor = await self.ok(session, "create_vendor", vendor={"business_name": "QA Mills", "name": "QA Owner", "phone": "9876543210"})
            moved = await self.ok(session, "update_vendor", vendor_id=vendor["id"], changes={"version": vendor["version"], "stage": "screening"})
            self.assertEqual((moved["stage"], moved["business_name"], moved["activity"][0]["by"]), ("screening", "QA Mills", client["name"]))
            await self.refused(session, "409", "update_vendor", vendor_id=vendor["id"], changes={"version": vendor["version"], "stage": "samples"})
            await self.ok(session, "add_vendor_note", vendor_id=vendor["id"], entry={"kind": "call", "text": "Asked for samples"})
            self.assertEqual((await self.ok(session, "list_vendors", stage="screening"))["total"], 1)
            self.assertIn("Asked for samples", str((await self.ok(session, "get_vendor", vendor_id=vendor["id"]))["activity"]))


if __name__ == "__main__":
    unittest.main()
