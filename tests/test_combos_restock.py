"""Combo savings, gift orders and back-in-stock messages.

Real transactional QA database (disposable qa_<random>_ collections); WhatsApp and
SMTP are mocked, so no message leaves the machine.
"""
import unittest
from decimal import Decimal
from unittest.mock import patch

from pydantic import SecretStr

from app.data import seed_products
from tests import test_commerce as commerce_tests
from tests import test_operations


class ComboRestockTests(unittest.TestCase):
    call = commerce_tests.CommerceTests.call
    login = commerce_tests.CommerceTests.login
    add = commerce_tests.CommerceTests.add
    order_body = commerce_tests.CommerceTests.order_body
    staff_call = test_operations.OperationsTests.staff_call
    enable_cod = test_operations.OperationsTests.enable_cod

    @classmethod
    def setUpClass(cls):
        commerce_tests.CommerceTests.setUpClass.__func__(cls)
        cls.staff = {"X-Warehouse-Key": cls.settings.warehouse_api_key}

    @classmethod
    def tearDownClass(cls):
        commerce_tests.CommerceTests.tearDownClass.__func__(cls)

    def setUp(self):
        commerce_tests.CommerceTests.setUp(self)
        self.other = self.db.write_product({**next(seed_products()), "sku": "", "stock": 8, "name": "QA Second Product", "price": "33.33"})
        self.db.collection("combos").delete_many({})  # This run's own qa_ collection.
        self.db.collection("restock_alerts").delete_many({})

    def customer(self):
        headers, _, _ = self.login()
        self.assertEqual(self.call("auth/me", "PATCH", {"name": "QA Customer", "phone": "+919876543210"}, headers).status_code, 200)
        return headers

    def combo(self, **changes):
        body = {"name": "QA starter pack", "items": [{"product_id": self.product["id"], "quantity": 2}, {"product_id": self.other["id"]}],
            "saving_percent": 10, "active": True, **changes}
        response = self.staff_call("combos", "POST", body)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def take(self, combo, headers=None):
        headers = headers or self.guest
        version = self.call("cart", headers=headers).json()["version"]
        return self.call(f"cart/combos/{combo['id']}", "POST", {"version": version}, headers)

    def set_product(self, product, **fields):
        self.db.collection("products").update_one({"_id": product["id"]}, {"$set": fields})

    # combos ----------------------------------------------------------------
    def test_combo_saving_follows_complete_sets_and_reaches_the_order(self):
        combo = self.combo()
        regular = Decimal(str(self.product["price"])) * 2 + Decimal("33.33")
        saving = Decimal(combo["saving"])
        self.assertEqual(saving, (regular / 10).quantize(Decimal("0.01"), rounding="ROUND_DOWN"))
        self.assertEqual([c["id"] for c in self.call("combos").json()["items"]], [combo["id"]])

        headers = self.customer()
        cart = self.take(combo, headers).json()
        self.assertEqual((cart["item_count"], Decimal(cart["combo_discount"]), Decimal(cart["total"])), (3, saving, regular - saving))
        cart = self.take(combo, headers).json()
        self.assertEqual((cart["combos"][0]["sets"], Decimal(cart["discount"])), (2, saving * 2))
        # One fewer of a product leaves one complete set.
        cart = self.call("cart/items", "PUT", {"product_id": self.product["id"], "quantity": 3, "version": cart["version"]}, headers).json()
        self.assertEqual(Decimal(cart["combo_discount"]), saving)

        # A promo code applies to what is left after the combo saving.
        self.staff_call("coupons", "POST", {"code": "QAHALF", "kind": "percent", "value": "50"})
        cart = self.call("cart/coupon", "PUT", {"code": "QAHALF", "version": cart["version"]}, headers).json()
        subtotal = Decimal(cart["subtotal"])
        half = ((subtotal - saving) / 2).quantize(Decimal("0.01"), rounding="ROUND_DOWN")
        self.assertEqual((Decimal(cart["discount"]), Decimal(cart["total"])), (saving + half, subtotal - saving - half))
        order = self.call("orders", "POST", self.order_body(cart), headers)
        self.assertEqual(order.status_code, 201, order.text)
        self.assertEqual((Decimal(order.json()["combo_discount"]), order.json()["combos"][0]["name"]), (saving, "QA starter pack"))

    def test_changed_combo_needs_a_fresh_bill(self):
        combo = self.combo()
        headers = self.customer()
        cart = self.take(combo, headers).json()
        body = {key: combo[key] for key in ("name", "saving_percent", "version")} | {"items": [{"product_id": self.product["id"], "quantity": 2}, {"product_id": self.other["id"]}]}
        self.assertEqual(self.staff_call(f"combos/{combo['id']}", "PUT", {**body, "active": False}).status_code, 200)
        self.assertEqual(self.staff_call(f"combos/{combo['id']}", "PUT", {**body, "active": True}).status_code, 409)
        self.assertEqual(self.call("orders", "POST", self.order_body(cart), headers).status_code, 409)
        self.assertEqual(self.call("cart", headers=headers).json()["combo_discount"], "0.00")
        self.assertEqual(self.call("combos").json()["items"], [])

    def test_units_count_once_and_the_best_saving_wins(self):
        self.combo(name="Small saving", saving_percent=5)
        best = self.combo(name="Best saving", saving_percent=20)
        cart = self.take(best).json()
        self.assertEqual([(c["name"], c["sets"]) for c in cart["combos"]], [("Best saving", 1)])

    def test_combo_is_all_or_nothing_and_validated(self):
        combo = self.combo()
        self.set_product(self.other, stock=0)
        self.assertFalse(self.call("combos").json()["items"][0]["available"])
        self.assertEqual(self.take(combo).status_code, 409)
        self.assertEqual(self.call("cart", headers=self.guest).json()["items"], [])
        self.set_product(self.other, stock=8, status="draft")
        self.assertEqual(self.call("combos").json()["items"], [])
        self.assertFalse(self.staff_call("combos").json()[0]["visible"])
        one = [{"product_id": self.product["id"]}]
        for items, percent in ((one, 10), (one * 2, 10), ([{"product_id": 999999, "quantity": 2}], 10), ([{**one[0], "quantity": 2}], 60)):
            self.assertEqual(self.staff_call("combos", "POST", {"name": "QA bad", "items": items, "saving_percent": percent}).status_code, 422)
        self.assertEqual(self.call("warehouse/combos").status_code, 401)
        self.assertEqual(self.staff_call(f"combos/{combo['id']}", "DELETE").status_code, 204)

    # gifts -----------------------------------------------------------------
    def test_gift_details_are_saved_and_cash_on_delivery_is_refused(self):
        self.enable_cod()
        headers = self.customer()
        gift = {"recipient_phone": "98400 12345", "sender_name": "QA Sender", "message": "Happy Pongal!\nWith love"}
        body = {**self.order_body(self.add(headers)), "gift": gift}
        self.assertEqual(self.call("orders", "POST", {**body, "payment_method": "cod"}, headers).status_code, 422)
        for bad in ({"recipient_phone": "12345"}, {"message": "x" * 301}, {"sender_name": ""}, {"message": "bell\u0007"}):
            self.assertEqual(self.call("orders", "POST", {**body, "gift": {**gift, **bad}}, headers).status_code, 422, bad)
        order = self.call("orders", "POST", body, headers)
        self.assertEqual(order.status_code, 201, order.text)
        self.assertEqual(order.json()["gift"], {**gift, "recipient_phone": "+919840012345"})
        saved = self.db.collection("orders").find_one({"_id": order.json()["id"]})
        with patch("app.shipping.call", side_effect=[{"shipment_id": 1}, {"response": {"data": {"awb_code": "A1"}}}]) as courier:
            from app import shipping
            shipping.book(saved, 1, 10, 10, 10)
        self.assertEqual(courier.call_args_list[0].kwargs["json"]["billing_phone"], "9840012345")

    # back in stock ---------------------------------------------------------
    def alert(self, **changes):
        return self.call(f"products/{self.product['id']}/restock-alerts", "POST", {"phone": "98765 43210", "consent": True, **changes})

    def test_restock_requests_are_checked_and_listed_for_staff(self):
        self.assertEqual(self.alert().status_code, 409)  # Still on sale.
        self.set_product(self.product, stock=0)
        for bad in ({"consent": False}, {"phone": "12345"}, {"phone": ""}, {"email": "a@example.com"}, {"phone": "", "email": "nope"}):
            self.assertEqual(self.alert(**bad).status_code, 422, bad)
        self.assertEqual(self.alert(website="spam").status_code, 400)
        self.assertEqual(self.alert().json(), self.alert(phone="+919876543210").json())
        self.assertEqual(self.alert(phone="", email="QA@Example.com").status_code, 201)
        group = self.staff_call("restock-alerts").json()["items"][0]
        self.assertFalse(group["available"])
        self.assertEqual([c["contact"] for c in group["contacts"]], ["+919876543210", "qa@example.com"])
        self.set_product(self.product, stock=5)
        self.assertTrue(self.staff_call("restock-alerts").json()["items"][0]["available"])
        first, second = (c["id"] for c in group["contacts"])
        self.assertEqual(self.staff_call(f"restock-alerts/{first}/contacted", "POST").json()["waiting"], 1)
        self.assertEqual(self.staff_call(f"restock-alerts/{first}/contacted", "POST").status_code, 409)
        self.assertEqual(self.staff_call(f"restock-alerts/{second}", "DELETE").json()["items"], [])
        self.assertEqual(self.call("warehouse/restock-alerts").status_code, 401)

    def test_restock_messages_go_once_when_stock_returns(self):
        from app import messaging, restock
        s = self.settings
        names = ("whatsapp_access_token", "whatsapp_phone_number_id", "whatsapp_restock_template", "smtp_host", "email_from", "storefront_url")
        saved = {name: getattr(s, name) for name in names}
        self.set_product(self.product, stock=0)
        self.alert()
        self.alert(phone="", email="qa@example.com")
        try:
            for name, value in zip(names, (SecretStr("qa-token"), "123456", "qa_restock", "smtp.example.invalid", "shop@example.com", "https://shop.example.com")):
                setattr(s, name, value)
            with patch("app.messaging.send_template", return_value="id") as whatsapp, patch("app.order_emails.deliver") as mail:
                self.assertEqual(restock.send_due(), 0)
                self.set_product(self.product, stock=5)
                self.assertEqual(restock.send_due(), 2)
                self.assertEqual(restock.send_due(), 0)
                whatsapp.assert_called_once_with("+919876543210", "qa_restock", [self.product["name"]], f"products/{self.product['id']}")
                message = mail.call_args.args[0]
                self.assertEqual(message["To"], "qa@example.com")
                self.assertIn(f"https://shop.example.com/products/{self.product['id']}", message.get_body(("plain",)).get_content())
                # Selling out again: the same person can ask again. A failed WhatsApp is left to staff.
                self.set_product(self.product, stock=0)
                self.alert()
                self.set_product(self.product, stock=5)
                whatsapp.side_effect = messaging.NotSent("no")
                self.assertEqual((restock.send_due(), restock.send_due()), (0, 0))
                self.assertEqual(whatsapp.call_count, 2)
            self.assertEqual(self.staff_call("restock-alerts").json()["items"][0]["contacts"][0]["status"], "failed")
        finally:
            for name, value in saved.items():
                setattr(s, name, value)


if __name__ == "__main__":
    unittest.main()
