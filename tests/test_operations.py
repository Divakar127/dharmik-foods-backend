"""Coupons, cash on delivery, lots, fulfillment, shipping, returns, refunds, reviews and analytics.

Real transactional QA database (disposable qa_<random>_ collections); only the
Razorpay and Shiprocket HTTP calls are mocked.
"""
import unittest
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from pydantic import SecretStr

from tests import test_commerce as commerce_tests


class OperationsTests(unittest.TestCase):
    call = commerce_tests.CommerceTests.call
    login = commerce_tests.CommerceTests.login
    add = commerce_tests.CommerceTests.add
    order_body = commerce_tests.CommerceTests.order_body
    setUp = commerce_tests.CommerceTests.setUp

    @classmethod
    def setUpClass(cls):
        commerce_tests.CommerceTests.setUpClass.__func__(cls)
        cls.staff = {"X-Warehouse-Key": cls.settings.warehouse_api_key}
        cls.saved = (cls.settings.razorpay_key_id, cls.settings.razorpay_key_secret, cls.settings.razorpay_webhook_secret, cls.settings.shiprocket_webhook_token)
        cls.settings.razorpay_key_id = "rzp_test_qa"
        cls.settings.razorpay_key_secret = SecretStr("qa-api-secret")
        cls.settings.razorpay_webhook_secret = SecretStr("qa-webhook-secret")
        cls.settings.shiprocket_webhook_token = SecretStr("qa-courier-token")
        for module in ("lots", "coupons", "returns", "reviews"):
            __import__("app." + module, fromlist=["initialize"]).initialize()

    @classmethod
    def tearDownClass(cls):
        (cls.settings.razorpay_key_id, cls.settings.razorpay_key_secret, cls.settings.razorpay_webhook_secret, cls.settings.shiprocket_webhook_token) = cls.saved
        commerce_tests.CommerceTests.tearDownClass.__func__(cls)

    # helpers -------------------------------------------------------------
    def staff_call(self, path, method="GET", body=None):
        return self.call("warehouse/" + path, method, body, self.staff)

    def customer(self):
        headers, _, _ = self.login()
        self.assertEqual(self.call("auth/me", "PATCH", {"name": "QA Customer", "phone": "+919876543210"}, headers).status_code, 200)
        return headers

    def enable_cod(self, limit="5000.00"):
        response = self.staff_call("checkout-settings", "PUT", {"cod_enabled": True, "cod_max_order_value": limit,
            "cod_requires_verified_phone": False, "return_window_days": 7})
        self.assertEqual(response.status_code, 200, response.text)

    def cod_order(self, headers=None, quantity=2):
        headers = headers or self.customer()
        cart = self.add(headers, quantity)
        response = self.call("orders", "POST", {**self.order_body(cart), "payment_method": "cod"}, headers)
        self.assertEqual(response.status_code, 201, response.text)
        return headers, response.json()

    def stock(self):
        return self.db.collection("products").find_one({"_id": self.product["id"]})["stock"]

    def move(self, order_id, to, **extra):
        current = self.staff_call(f"orders/{order_id}").json()["fulfillment_status"]
        response = self.staff_call(f"orders/{order_id}/status", "POST", {"to": to, "from_status": current, **extra})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def deliver(self, order_id):
        self.move(order_id, "packed")
        shipped = self.staff_call(f"orders/{order_id}/shipment", "POST", {"mode": "manual", "from_status": "packed",
            "courier": "QA Express", "tracking_number": "AWB" + uuid4().hex[:8].upper(), "tracking_url": "https://example.com/t"})
        self.assertEqual(shipped.status_code, 200, shipped.text)
        return self.move(order_id, "delivered")

    # coupons -------------------------------------------------------------
    def test_coupon_discounts_counts_uses_and_is_released_on_cancel(self):
        code = "QA" + uuid4().hex[:6].upper()
        created = self.staff_call("coupons", "POST", {"code": code.lower(), "kind": "percent", "value": "10", "max_discount": "50",
            "per_customer_limit": 1, "usage_limit": 5})
        self.assertEqual(created.status_code, 201, created.text)
        self.assertEqual(created.json()["code"], code)
        self.assertEqual(self.staff_call("coupons", "POST", {"code": code, "kind": "fixed", "value": "5"}).status_code, 409)

        headers = self.customer()
        cart = self.add(headers, 2)
        bad = self.call("cart/coupon", "PUT", {"code": "NOPE123", "version": cart["version"]}, headers)
        self.assertEqual(bad.status_code, 422)
        applied = self.call("cart/coupon", "PUT", {"code": code, "version": cart["version"]}, headers)
        self.assertEqual(applied.status_code, 200, applied.text)
        quote = applied.json()
        subtotal = Decimal(quote["subtotal"])
        expected = min(subtotal * Decimal("0.10"), Decimal("50")).quantize(Decimal("0.01"))
        self.assertEqual(Decimal(quote["discount"]), expected)
        self.assertEqual(Decimal(quote["total"]), subtotal - expected)

        order = self.call("orders", "POST", self.order_body(quote), headers)
        self.assertEqual(order.status_code, 201, order.text)
        order = order.json()
        self.assertEqual(order["coupon"]["code"], code)
        self.assertEqual(Decimal(order["total"]), subtotal - expected)
        self.assertEqual(self.db.collection("coupons").find_one({"_id": code})["used_count"], 1)

        # Second use by the same customer is refused, with a hint to cancel the unpaid order.
        cart = self.add(headers, 1)
        again = self.call("cart/coupon", "PUT", {"code": code, "version": cart["version"]}, headers)
        self.assertEqual(again.status_code, 422)
        self.assertIn(order["number"], again.json()["detail"])

        cancelled = self.call(f"orders/{order['id']}/cancel", "POST", {"reason": "Changed my mind"}, headers)
        self.assertEqual(cancelled.status_code, 200, cancelled.text)
        self.assertEqual(cancelled.json()["fulfillment_status"], "cancelled")
        self.assertEqual(cancelled.json()["payment_status"], "cancelled")
        self.assertEqual(self.db.collection("coupons").find_one({"_id": code})["used_count"], 0)
        self.assertEqual(self.call(f"orders/{order['id']}/payment", "POST", headers=headers).status_code, 409)
        cart = self.call("cart", headers=headers).json()
        self.assertEqual(self.call("cart/coupon", "PUT", {"code": code, "version": cart["version"]}, headers).status_code, 200)

    def test_coupon_minimum_and_expiry_messages(self):
        code = "QA" + uuid4().hex[:6].upper()
        self.staff_call("coupons", "POST", {"code": code, "kind": "fixed", "value": "20", "min_subtotal": "100000"})
        cart = self.add()
        response = self.call("cart/coupon", "PUT", {"code": code, "version": cart["version"]}, self.guest)
        self.assertEqual(response.status_code, 422)
        self.assertIn("more to use this code", response.json()["detail"])
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        self.staff_call(f"coupons/{code}", "PUT", {"kind": "fixed", "value": "20", "ends_on": yesterday, "starts_on": yesterday})
        self.assertIn("expired", self.call("cart/coupon", "PUT", {"code": code, "version": cart["version"]}, self.guest).json()["detail"])

    # cash on delivery + lots ----------------------------------------------
    def test_cod_disabled_by_default_then_allocates_on_order_and_collects_on_delivery(self):
        self.staff_call("checkout-settings", "PUT", {"cod_enabled": False, "cod_max_order_value": "5000", "cod_requires_verified_phone": False, "return_window_days": 7})
        headers = self.customer()
        cart = self.add(headers, 1)
        self.assertEqual(self.call("orders", "POST", {**self.order_body(cart), "payment_method": "cod"}, headers).status_code, 422)
        self.enable_cod()
        self.assertTrue(self.call("payments/config").json()["cod"]["enabled"])
        _, order = self.cod_order(headers, 2)
        self.assertEqual(order["payment_status"], "cod_pending")
        self.assertEqual(order["fulfillment_status"], "processing")
        self.assertEqual(self.stock(), 6)
        delivered = self.deliver(order["id"])
        self.assertEqual(delivered["payment_status"], "paid")
        self.assertTrue(delivered["cod_collected"])
        self.assertEqual([e["status"] for e in delivered["events"]], ["placed", "processing", "packed", "shipped", "delivered"])

    def test_cod_limit(self):
        self.enable_cod(limit="1.00")
        headers = self.customer()
        cart = self.add(headers, 1)
        response = self.call("orders", "POST", {**self.order_body(cart), "payment_method": "cod"}, headers)
        self.assertEqual(response.status_code, 422)
        self.assertIn("up to", response.json()["detail"])

    def test_lots_convert_opening_stock_allocate_fefo_trace_and_block_direct_edits(self):
        pid = self.product["id"]
        soon = (date.today() + timedelta(days=10)).isoformat()
        later = (date.today() + timedelta(days=90)).isoformat()
        received = self.staff_call(f"products/{pid}/lots", "POST", {"lot_code": "B-LATE", "quantity": 5, "best_before": later})
        self.assertEqual(received.status_code, 201, received.text)
        self.staff_call(f"products/{pid}/lots", "POST", {"lot_code": "B-SOON", "quantity": 3, "best_before": soon})
        lots = {lot["lot_code"]: lot for lot in self.staff_call(f"products/{pid}/lots").json()["items"]}
        self.assertEqual(lots["OPENING"]["quantity"], 8, "Existing stock becomes an opening lot")
        product = self.db.collection("products").find_one({"_id": pid})
        self.assertEqual(product["stock"], 16)

        # Direct stock edits are refused once lot-managed.
        current = self.staff_call(f"products/{pid}").json()
        body = {k: v for k, v in current.items() if k not in ("id", "currency", "available", "discount_percent", "variants", "family_name", "family_variety_count", "rating_average", "rating_count")}
        self.assertEqual(self.staff_call(f"products/{pid}", "PUT", {**body, "stock": 99}).status_code, 409)
        self.assertEqual(self.staff_call(f"products/{pid}", "PUT", {**body, "description": current["description"] + " Updated."}).status_code, 200)

        self.enable_cod()
        _, order = self.cod_order(quantity=4)
        stored = self.db.collection("orders").find_one({"_id": order["id"]})
        drawn = [(p["lot_code"], p["quantity"]) for p in stored["items"][0]["lots"]]
        earliest = min([("B-SOON", soon), ("OPENING", product.get("best_before") or "9999"), ("B-LATE", later)], key=lambda x: x[1])[0]
        self.assertEqual(drawn[0][0], earliest, "First-expiry-first-out")
        self.assertEqual(sum(q for _, q in drawn), 4)
        self.assertNotIn("lots", order["items"][0], "Customers never see lot data")
        trace = self.staff_call(f"lots/{stored['items'][0]['lots'][0]['lot_id']}/trace").json()
        self.assertEqual(trace["orders"][0]["number"], order["number"])

        # Cancelling puts units back into the same lots.
        self.move(order["id"], "cancelled")
        self.assertEqual(self.stock(), 16)

        # An expired lot stops counting and can be written off.
        lot = self.db.collection("lots").find_one({"product_id": pid, "lot_code": "B-SOON"})
        self.db.collection("lots").update_one({"_id": lot["_id"]}, {"$set": {"best_before": (date.today() - timedelta(days=1)).isoformat()}})
        from app import lots as lot_module
        lot_module.sweep()
        self.assertEqual(self.stock(), 13)
        alerts = self.staff_call("stock-alerts").json()
        self.assertTrue(any(row["lot_code"] == "B-SOON" for row in alerts["expired"]))
        result = self.staff_call("lots/write-off-expired", "POST").json()
        self.assertGreaterEqual(result["units"], 3)

    # fulfillment, shipping and online refunds -----------------------------
    def paid_online_order(self):
        headers = self.customer()
        cart = self.add(headers, 2)
        order = self.call("orders", "POST", self.order_body(cart), headers).json()
        payment = {"id": "pay_" + order["id"], "order_id": "order_" + order["id"], "amount": int(Decimal(order["total"]) * 100),
            "currency": "INR", "status": "captured", "captured": True, "method": "upi"}
        self.refunds_made = []
        def gateway(method, path, **kwargs):
            if path == "orders":
                return {"id": payment["order_id"], "amount": payment["amount"], "currency": "INR"}
            if path.endswith("/refunds") and method == "GET":
                return {"items": [r for r in self.refunds_made]}
            if path.endswith("/refund"):
                refund = {"id": "rfnd_" + uuid4().hex[:10], "receipt": kwargs["json"]["receipt"], "amount": kwargs["json"]["amount"], "status": "processed"}
                self.refunds_made.append(refund)
                return refund
            if path.endswith("/payments"):
                return {"items": [payment]}
            return payment
        patch("app.payments.gateway", side_effect=gateway).start()
        self.addCleanup(patch.stopall)
        self.assertEqual(self.call(f"orders/{order['id']}/payment", "POST", headers=headers).status_code, 200)
        paid = self.call(f"orders/{order['id']}/payment/status", "POST", headers=headers).json()
        self.assertEqual(paid["payment_status"], "paid")
        return headers, paid

    def test_staff_lifecycle_rejects_stale_and_invalid_moves_and_cancel_refunds(self):
        headers, order = self.paid_online_order()
        self.assertEqual(self.stock(), 6)
        stale = self.staff_call(f"orders/{order['id']}/status", "POST", {"to": "packed", "from_status": "on_hold"})
        self.assertEqual(stale.status_code, 409)
        jump = self.staff_call(f"orders/{order['id']}/status", "POST", {"to": "delivered", "from_status": "processing"})
        self.assertEqual(jump.status_code, 409)
        listing = self.staff_call("orders?view=to_ship").json()
        self.assertTrue(any(o["id"] == order["id"] for o in listing["items"]))

        detail = self.move(order["id"], "cancelled", note="Out of stock locally")
        self.assertEqual(detail["fulfillment_status"], "cancelled")
        self.assertEqual(self.stock(), 8)
        self.assertEqual(len(detail["refunds"]), 1)
        self.assertEqual(detail["refunds"][0]["status"], "processed")
        self.assertEqual(detail["payment_status"], "refunded")
        self.assertEqual(self.refunds_made[0]["amount"], int(Decimal(order["total"]) * 100))
        self.assertEqual(self.staff_call(f"orders/{order['id']}/refunds", "POST", {"amount": "1.00", "reason": "Extra"}).status_code, 409)
        customer_view = self.call(f"orders/{order['id']}", headers=headers).json()
        self.assertEqual(customer_view["status_label"], "Cancelled")
        self.assertFalse(customer_view["can_cancel"])

    def test_customer_cannot_cancel_after_packing_and_courier_webhook_delivers(self):
        headers, order = self.paid_online_order()
        self.move(order["id"], "packed")
        self.assertEqual(self.call(f"orders/{order['id']}/cancel", "POST", {}, headers).status_code, 409)
        awb = "QA" + uuid4().hex[:10].upper()
        self.staff_call(f"orders/{order['id']}/shipment", "POST", {"mode": "manual", "from_status": "packed", "courier": "QA", "tracking_number": awb})
        url = "/api/v1/shipping/courier-updates"
        self.assertEqual(self.api.post(url, json={"awb": awb, "current_status": "DELIVERED"}).status_code, 401)
        ok = self.api.post(url, json={"awb": awb, "current_status": "OUT FOR DELIVERY", "scans": [{"date": "2026-12-20 10:00", "activity": "Out for delivery", "location": "Chennai"}]},
            headers={"x-api-key": "qa-courier-token"})
        self.assertTrue(ok.json()["matched"], ok.text)
        self.api.post(url, json={"awb": awb, "current_status": "DELIVERED"}, headers={"x-api-key": "qa-courier-token"})
        view = self.call(f"orders/{order['id']}", headers=headers).json()
        self.assertEqual(view["fulfillment_status"], "delivered")
        self.assertTrue(view["can_return"])
        self.assertEqual(view["shipment"]["tracking_number"], awb)

    def test_shiprocket_booking_is_mocked_and_recorded(self):
        _, order = self.paid_online_order()
        calls = []
        def fake(method, path, **kwargs):
            calls.append(path)
            if path == "orders/create/adhoc":
                self.assertEqual(kwargs["json"]["payment_method"], "Prepaid")
                return {"order_id": 111, "shipment_id": 222}
            return {"response": {"data": {"awb_code": "SR123456", "courier_name": "QA Couriers"}}}
        with patch("app.shipping.call", side_effect=fake):
            response = self.staff_call(f"orders/{order['id']}/shipment", "POST", {"mode": "shiprocket", "from_status": "processing"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["fulfillment_status"], "shipped")
        self.assertEqual(response.json()["shipment"]["tracking_number"], "SR123456")
        self.assertEqual(calls, ["orders/create/adhoc", "courier/assign/awb"])

    # returns -------------------------------------------------------------
    def test_returns_window_quantities_cod_manual_refund_and_replacement(self):
        self.enable_cod()
        headers, order = self.cod_order(quantity=3)
        line = {"product_id": self.product["id"], "quantity": 1}
        early = self.call(f"orders/{order['id']}/returns", "POST", {"items": [line], "reason": "damaged", "details": "Pack torn", "resolution": "refund"}, headers)
        self.assertEqual(early.status_code, 409, "Not delivered yet")
        self.deliver(order["id"])
        too_many = self.call(f"orders/{order['id']}/returns", "POST", {"items": [{**line, "quantity": 4}], "reason": "damaged", "details": "Pack torn", "resolution": "refund"}, headers)
        self.assertEqual(too_many.status_code, 422)
        first = self.call(f"orders/{order['id']}/returns", "POST", {"items": [line], "reason": "damaged", "details": "Pack torn", "resolution": "refund"}, headers)
        self.assertEqual(first.status_code, 201, first.text)
        ret = first.json()
        self.assertEqual(Decimal(ret["refund_amount"]), Decimal(order["items"][0]["unit_price"]))

        act = lambda rid, **b: self.staff_call(f"returns/{rid}/action", "POST", b)
        self.assertEqual(act(ret["id"], action="refund", from_status="requested").status_code, 409)
        self.assertEqual(act(ret["id"], action="approve", from_status="requested").status_code, 200)
        self.assertEqual(act(ret["id"], action="refund", from_status="approved").status_code, 422, "COD refunds need a reference")
        refunded = act(ret["id"], action="refund", from_status="approved", reference="UPI-REF-1")
        self.assertEqual(refunded.status_code, 200, refunded.text)
        self.assertEqual(refunded.json()["status"], "refunded")
        stored = self.db.collection("orders").find_one({"_id": order["id"]})
        self.assertEqual(stored["refunds"][0]["status"], "processed")

        before = self.stock()
        second = self.call(f"orders/{order['id']}/returns", "POST", {"items": [{**line, "quantity": 2}], "reason": "wrong_item", "details": "Got a different item", "resolution": "replacement"}, headers).json()
        act(second["id"], action="approve", from_status="requested")
        self.assertEqual(act(second["id"], action="receive", from_status="approved", restock=True).status_code, 200)
        self.assertEqual(self.stock(), before + 2)
        replaced = act(second["id"], action="replace", from_status="received").json()
        self.assertEqual(replaced["status"], "replaced")
        self.assertEqual(self.stock(), before)
        replacement = self.db.collection("orders").find_one({"number": replaced["replacement_order_number"]})
        self.assertEqual(replacement["total"], "0.00")
        self.assertEqual(replacement["fulfillment_status"], "processing")
        # Every unit has now been claimed.
        self.assertEqual(self.call(f"orders/{order['id']}/returns", "POST", {"items": [line], "reason": "other", "details": "Another one", "resolution": "refund"}, headers).status_code, 422)

    # reviews -------------------------------------------------------------
    def test_reviews_need_delivery_and_approval_and_appear_on_products(self):
        self.enable_cod()
        headers, order = self.cod_order(quantity=1)
        pid = self.product["id"]
        self.assertFalse(self.call(f"products/{pid}/reviews/me", headers=headers).json()["eligible"])
        self.assertEqual(self.call(f"products/{pid}/reviews/me", "PUT", {"rating": 5, "body": "Lovely"}, headers).status_code, 403)
        self.deliver(order["id"])
        written = self.call(f"products/{pid}/reviews/me", "PUT", {"rating": 4, "title": "Good", "body": "Fresh and tasty"}, headers)
        self.assertEqual(written.status_code, 200, written.text)
        self.assertEqual(written.json()["status"], "pending")
        self.assertEqual(self.call(f"products/{pid}/reviews").json()["summary"]["count"], 0)
        queue = self.staff_call("reviews").json()
        review = next(r for r in queue["items"] if r["id"] == written.json()["id"])
        self.assertEqual(self.staff_call(f"reviews/{review['id']}/moderate", "POST", {"status": "approved", "reply": "Thank you!"}).status_code, 200)
        public = self.call(f"products/{pid}/reviews").json()
        self.assertEqual(public["summary"]["count"], 1)
        self.assertEqual(public["summary"]["average"], 4.0)
        self.assertEqual(public["items"][0]["author"], "QA C.")
        self.assertNotIn("customer_id", public["items"][0])
        product = self.call(f"products/{pid}").json()
        self.assertEqual(product["rating_count"], 1)
        # Editing sends it back to moderation.
        self.call(f"products/{pid}/reviews/me", "PUT", {"rating": 2, "body": "Changed my mind"}, headers)
        self.assertEqual(self.call(f"products/{pid}/reviews").json()["summary"]["count"], 0)

    # analytics -----------------------------------------------------------
    def test_analytics_and_attention(self):
        self.enable_cod()
        _, order = self.cod_order(quantity=2)
        report = self.staff_call("analytics?days=7")
        self.assertEqual(report.status_code, 200, report.text)
        data = report.json()
        self.assertGreaterEqual(data["sales"]["orders"], 1)
        self.assertGreaterEqual(Decimal(data["sales"]["gross"]), Decimal(order["total"]))
        self.assertEqual(len(data["daily"]), 7)
        self.assertTrue(any(p["product_id"] == self.product["id"] for p in data["top_products"]))
        self.assertIn("cod", data["payment_methods"])
        attention = self.staff_call("attention").json()
        self.assertGreaterEqual(attention["orders_to_ship"], 1)
        self.assertEqual(self.call("warehouse/analytics").status_code, 401)


if __name__ == "__main__":
    unittest.main()
