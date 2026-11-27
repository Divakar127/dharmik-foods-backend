"""Real transactional QA database; only Razorpay HTTP requests are mocked."""
import hashlib
import hmac
import json
import unittest
from decimal import Decimal
from unittest.mock import patch
from pydantic import SecretStr
from tests import test_commerce as commerce_tests


class PaymentTests(unittest.TestCase):
    call = commerce_tests.CommerceTests.call
    login = commerce_tests.CommerceTests.login
    add = commerce_tests.CommerceTests.add
    order_body = commerce_tests.CommerceTests.order_body
    setUp = commerce_tests.CommerceTests.setUp

    @classmethod
    def setUpClass(cls):
        commerce_tests.CommerceTests.setUpClass.__func__(cls)
        cls.payment_original = (cls.settings.razorpay_key_id, cls.settings.razorpay_key_secret, cls.settings.razorpay_webhook_secret)
        cls.settings.razorpay_key_id = "rzp_test_qa"
        cls.settings.razorpay_key_secret = SecretStr("qa-api-secret")
        cls.settings.razorpay_webhook_secret = SecretStr("qa-webhook-secret")

    @classmethod
    def tearDownClass(cls):
        cls.settings.razorpay_key_id, cls.settings.razorpay_key_secret, cls.settings.razorpay_webhook_secret = cls.payment_original
        commerce_tests.CommerceTests.tearDownClass.__func__(cls)

    def prepare(self):
        self.headers, _, _ = self.login()
        self.call("auth/me", "PATCH", {"name": "QA Customer", "phone": "+919876543210"}, self.headers)
        cart = self.add(self.headers)
        response = self.call("orders", "POST", self.order_body(cart), self.headers)
        self.assertEqual(response.status_code, 201, response.text)
        self.order = response.json()
        self.route = f"orders/{self.order['id']}/payment"
        self.gateway_id = "order_" + self.order["id"]
        self.payment = {"id": "pay_" + self.order["id"], "order_id": self.gateway_id,
            "amount": int(Decimal(self.order["total"]) * 100), "currency": "INR", "status": "captured", "captured": True, "method": "upi"}
        def gateway(method, path, **kwargs):
            if path == "orders":
                self.assertEqual(kwargs["json"]["amount"], self.payment["amount"])
                self.assertFalse(kwargs["json"]["partial_payment"])
                return {"id": self.gateway_id, "amount": self.payment["amount"], "currency": "INR"}
            if path.endswith("/payments"):
                return {"items": [self.payment]}
            return self.payment
        self.mock = patch("app.payments.gateway", side_effect=gateway).start()
        self.addCleanup(patch.stopall)
        started = self.call(self.route, "POST", headers=self.headers)
        self.assertEqual(started.status_code, 200, started.text)
        self.assertEqual(started.json()["gateway_order_id"], self.gateway_id)
        self.verification = {"razorpay_order_id": self.gateway_id, "razorpay_payment_id": self.payment["id"],
            "razorpay_signature": hmac.new(b"qa-api-secret", f"{self.gateway_id}|{self.payment['id']}".encode(), hashlib.sha256).hexdigest()}

    def verify(self, body=None, headers=None):
        return self.call(self.route + "/verify", "POST", body or self.verification, headers or self.headers)

    def webhook(self, kind="payment.captured", signature=None):
        body = json.dumps({"event": kind, "payload": {"payment": {"entity": self.payment}}}).encode()
        signature = signature or hmac.new(b"qa-webhook-secret", body, hashlib.sha256).hexdigest()
        return self.api.post("/api/v1/payments/razorpay/webhook", content=body, headers={"X-Razorpay-Signature": signature})

    def test_capture_callback_and_webhooks_allocate_only_once(self):
        self.prepare()
        self.assertEqual(self.call(self.route, "POST", headers=self.headers).status_code, 200)
        self.assertEqual(sum(c.args[1] == "orders" for c in self.mock.call_args_list), 1, "Retry reuses gateway order")
        for response in [self.verify(), self.verify(), self.webhook(), self.webhook("payment.failed")]:
            self.assertEqual(response.status_code, 200, response.text)
        stored = self.db.collection("orders").find_one({"_id": self.order["id"]})
        self.assertEqual(stored["payment_status"], "paid")
        self.assertEqual(stored["fulfillment_status"], "processing")
        self.assertTrue(stored["inventory_reserved"])
        self.assertEqual(self.db.collection("products").find_one({"_id": self.product["id"]})["stock"], 6)

    def test_forgery_wrong_owner_amount_and_authorization_never_mark_paid(self):
        self.prepare()
        other, _, _ = self.login()
        self.assertEqual(self.verify(headers=other).status_code, 404)
        self.assertEqual(self.verify({**self.verification, "razorpay_signature": "0" * 64}).status_code, 400)
        self.assertEqual(self.webhook(signature="0" * 64).status_code, 400)
        self.payment["amount"] += 1
        self.assertEqual(self.verify().status_code, 409)
        self.payment["amount"] -= 1
        self.payment.update(status="authorized", captured=False)
        self.assertEqual(self.verify().status_code, 409)
        self.assertEqual(self.db.collection("orders").find_one({"_id": self.order["id"]})["payment_status"], "unpaid")
        self.assertEqual(self.db.collection("products").find_one({"_id": self.product["id"]})["stock"], 8)

    def test_dropped_callback_reconciles_and_stock_change_holds_fulfillment(self):
        self.prepare()
        self.db.collection("products").update_one({"_id": self.product["id"]}, {"$set": {"stock": 0}})
        response = self.call(self.route + "/status", "POST", headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["payment_status"], "paid")
        self.assertEqual(response.json()["fulfillment_status"], "review_required")
        self.assertFalse(response.json()["inventory_reserved"])
        self.assertEqual(self.db.collection("products").find_one({"_id": self.product["id"]})["stock"], 0)

    def test_webhook_can_settle_without_browser_and_disabled_config_fails_closed(self):
        self.prepare()
        self.assertEqual(self.webhook().status_code, 200)
        self.assertEqual(self.db.collection("orders").find_one({"_id": self.order["id"]})["payment_status"], "paid")
        old = self.settings.razorpay_key_secret
        try:
            self.settings.razorpay_key_secret = SecretStr("")
            self.assertFalse(self.call("payments/config").json()["enabled"])
            self.assertEqual(self.call(self.route, "POST", headers=self.headers).status_code, 503)
        finally:
            self.settings.razorpay_key_secret = old
