"""Delivery slots, loyalty points, referrals, recommendations, buy again and reminders.

Real transactional QA database (disposable qa_<random>_ collections); WhatsApp
sends are mocked, so no message leaves the machine.
"""
import unittest
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from pydantic import SecretStr

from tests import test_commerce as commerce_tests
from tests import test_operations


class GrowthTests(unittest.TestCase):
    call = commerce_tests.CommerceTests.call
    login = commerce_tests.CommerceTests.login
    add = commerce_tests.CommerceTests.add
    order_body = commerce_tests.CommerceTests.order_body
    setUp = commerce_tests.CommerceTests.setUp
    staff_call = test_operations.OperationsTests.staff_call
    enable_cod = test_operations.OperationsTests.enable_cod
    move = test_operations.OperationsTests.move
    deliver = test_operations.OperationsTests.deliver

    @classmethod
    def setUpClass(cls):
        commerce_tests.CommerceTests.setUpClass.__func__(cls)
        cls.staff = {"X-Warehouse-Key": cls.settings.warehouse_api_key}
        s = cls.settings
        cls.saved = (s.whatsapp_access_token, s.whatsapp_phone_number_id, s.whatsapp_cart_template, s.whatsapp_repeat_template)
        s.whatsapp_access_token, s.whatsapp_phone_number_id = SecretStr("qa-token"), "123456"
        s.whatsapp_cart_template, s.whatsapp_repeat_template = "qa_cart", "qa_repeat"
        for module in ("lots", "coupons", "returns", "reviews", "loyalty", "slots", "reminders"):
            __import__("app." + module, fromlist=["initialize"]).initialize()

    @classmethod
    def tearDownClass(cls):
        s = cls.settings
        (s.whatsapp_access_token, s.whatsapp_phone_number_id, s.whatsapp_cart_template, s.whatsapp_repeat_template) = cls.saved
        commerce_tests.CommerceTests.tearDownClass.__func__(cls)

    def customer(self, phone=None):
        headers, user, _ = self.login()
        phone = phone or "+9198" + str(uuid4().int)[:8]
        self.assertEqual(self.call("auth/me", "PATCH", {"name": "QA Customer", "phone": phone}, headers).status_code, 200)
        return headers, user["id"]

    def place(self, headers, quantity=1, **extra):
        cart = self.add(headers, quantity)
        return self.call("orders", "POST", {**self.order_body(cart), "payment_method": "cod", **extra}, headers)

    def loyalty(self, **changes):
        body = {"enabled": True, "earn_per_100": 10, "point_value": "1.00", "max_redeem_percent": 50, "min_redeem_points": 1,
            "referrals_enabled": True, "referrer_points": 100, "referee_points": 40, **changes}
        response = self.staff_call("loyalty-settings", "PUT", body)
        self.assertEqual(response.status_code, 200, response.text)

    def balance(self, user_id):
        return self.db.collection("users").find_one({"_id": user_id}).get("points_balance", 0)

    # delivery slots -------------------------------------------------------
    def test_slots_cap_bookings_and_free_capacity_on_cancel(self):
        self.enable_cod()
        saved = self.staff_call("slot-settings", "PUT", {"enabled": True, "days_ahead": 2, "lead_hours": 0, "closed_weekdays": [],
            "windows": [{"id": "all-day", "label": "All day", "start": "23:58", "end": "23:59", "capacity": 1}]})
        self.assertEqual(saved.status_code, 200, saved.text)
        bad = self.staff_call("slot-settings", "PUT", {"enabled": True, "windows": []})
        self.assertEqual(bad.status_code, 422)
        offered = self.call("delivery/slots").json()
        day = offered["days"][-1]
        choice = {"date": day["date"], "window_id": "all-day"}
        self.assertEqual(day["windows"][0]["remaining"], 1)

        first, _ = self.customer()
        self.assertEqual(self.place(first).status_code, 422)  # a slot is required while slots are on
        order = self.place(first, delivery_slot=choice)
        self.assertEqual(order.status_code, 201, order.text)
        self.assertIn("All day", order.json()["delivery_slot"]["label"])
        self.assertFalse(next(d for d in self.call("delivery/slots").json()["days"] if d["date"] == day["date"])["windows"][0]["available"])

        second, _ = self.customer()
        self.assertEqual(self.place(second, delivery_slot=choice).status_code, 409)
        self.assertEqual(self.call(f"orders/{order.json()['id']}/cancel", "POST", {"reason": ""}, first).status_code, 200)
        retry = self.call("orders", "POST", {**self.order_body(self.call("cart", headers=second).json()), "payment_method": "cod",
            "delivery_slot": choice}, second)
        self.assertEqual(retry.status_code, 201, retry.text)
        schedule = self.staff_call("slot-settings").json()["schedule"]
        self.assertEqual(next(d for d in schedule if d["date"] == day["date"])["windows"][0]["booked"], 1)
        self.assertIn("delivery_slot", self.staff_call("orders").json()["items"][0])
        self.staff_call("slot-settings", "PUT", {"enabled": False, "windows": []})

    def test_unpaid_orders_holding_slots_or_points_are_released(self):
        from app import reminders
        self.staff_call("slot-settings", "PUT", {"enabled": True, "days_ahead": 2, "lead_hours": 0,
            "windows": [{"id": "late", "label": "Late", "start": "23:58", "end": "23:59", "capacity": 5}]})
        day = self.call("delivery/slots").json()["days"][-1]
        headers, _ = self.customer()
        cart = self.add(headers, 1)
        order = self.call("orders", "POST", {**self.order_body(cart), "delivery_slot": {"date": day["date"], "window_id": "late"}}, headers)
        self.assertEqual(order.status_code, 201, order.text)
        stored = self.db.collection("orders").find_one({"number": order.json()["number"]})
        reminders.release_unpaid()
        self.assertEqual(self.db.collection("orders").find_one({"_id": stored["_id"]})["fulfillment_status"], "on_hold")
        self.db.collection("orders").update_one({"_id": stored["_id"]}, {"$set": {"created_at": stored["created_at"] - timedelta(hours=3)}})
        reminders.release_unpaid()
        after = self.db.collection("orders").find_one({"_id": stored["_id"]})
        self.assertEqual((after["fulfillment_status"], after["payment_status"]), ("cancelled", "cancelled"))
        self.assertTrue(after["delivery_slot"]["released"])
        self.assertEqual(self.db.collection("slot_bookings").find_one({"_id": f"{day['date']}:late"})["count"], 0)
        self.staff_call("slot-settings", "PUT", {"enabled": False, "windows": []})

    # loyalty ---------------------------------------------------------------
    def test_points_are_earned_on_delivery_spent_at_checkout_and_restored_on_cancel(self):
        self.enable_cod()
        self.loyalty()
        headers, user_id = self.customer()
        first = self.place(headers, 2).json()
        self.assertEqual(self.balance(user_id), 0)
        self.deliver(first["id"])
        earned = int(Decimal(first["total"]) / 100 * 10)
        self.assertGreater(earned, 0)
        self.assertEqual(self.balance(user_id), earned)

        cart = self.add(headers, 1)
        self.assertFalse(cart["points"]["applied"])
        usable = cart["points"]["usable_points"]
        self.assertEqual(usable, min(earned, int(Decimal(cart["subtotal"]) / 2)))
        cart = self.call("cart/points", "PUT", {"use": True, "version": cart["version"]}, headers).json()
        self.assertTrue(cart["points"]["applied"])
        self.assertEqual(Decimal(cart["total"]), Decimal(cart["subtotal"]) - Decimal(usable))
        order = self.call("orders", "POST", {**self.order_body(cart), "payment_method": "cod"}, headers)
        self.assertEqual(order.status_code, 201, order.text)
        self.assertEqual(order.json()["points_discount"], f"{usable}.00")
        self.assertEqual(self.balance(user_id), earned - usable)
        self.assertEqual(self.call(f"orders/{order.json()['id']}/cancel", "POST", {"reason": ""}, headers).status_code, 200)
        self.assertEqual(self.balance(user_id), earned)
        summary = self.call("account/rewards", headers=headers).json()
        self.assertEqual([e["reason"] for e in summary["ledger"]], ["restore", "redeem", "earn"])

        # A stale quote that still claims points the customer no longer has is refused.
        cart = self.add(headers, 1)
        cart = self.call("cart/points", "PUT", {"use": True, "version": cart["version"]}, headers).json()
        self.db.collection("users").update_one({"_id": user_id}, {"$set": {"points_balance": 0}})
        self.assertEqual(self.call("orders", "POST", {**self.order_body(cart), "payment_method": "cod"}, headers).status_code, 409)
        self.loyalty(enabled=False, referrals_enabled=False)

    def test_refund_after_delivery_takes_back_points_for_the_refunded_part(self):
        self.enable_cod()
        self.loyalty()
        headers, user_id = self.customer()
        order = self.place(headers, 2).json()
        self.deliver(order["id"])
        earned = self.balance(user_id)
        half = str((Decimal(order["total"]) / 2).quantize(Decimal("0.01")))
        refund = self.staff_call(f"orders/{order['id']}/refunds", "POST", {"amount": half, "reason": "Damaged", "reference": "UPI-QA-1"})
        self.assertEqual(refund.status_code, 200, refund.text)
        self.assertEqual(self.balance(user_id), int((Decimal(order["total"]) - Decimal(half)) / 100 * 10))
        self.assertLess(self.balance(user_id), earned)
        self.loyalty(enabled=False, referrals_enabled=False)

    def test_referral_rewards_both_customers_after_first_delivery(self):
        self.enable_cod()
        self.loyalty()
        friend, friend_id = self.customer()
        code = self.call("account/rewards", headers=friend).json()["referrals"]["code"]
        self.assertRegex(code, r"^[A-Z0-9]{4,8}$")
        self.assertEqual(self.call("account/referral", "POST", {"code": code}, friend).status_code, 422)
        newcomer, newcomer_id = self.customer()
        self.assertEqual(self.call("account/referral", "POST", {"code": "NOPE1234"}, newcomer).status_code, 404)
        joined = self.call("account/referral", "POST", {"code": code.lower()}, newcomer)
        self.assertEqual(joined.status_code, 200, joined.text)
        self.assertFalse(joined.json()["referrals"]["can_enter_code"])
        self.assertEqual(self.call("account/referral", "POST", {"code": code}, newcomer).status_code, 409)
        order = self.place(newcomer).json()
        self.assertEqual(self.balance(friend_id), 0)
        self.deliver(order["id"])
        self.assertEqual(self.balance(friend_id), 100)
        self.assertEqual(self.balance(newcomer_id), 40 + int(Decimal(order["total"]) / 100 * 10))
        self.assertEqual(self.call("account/rewards", headers=friend).json()["referrals"]["joined"], 1)
        # Someone who has already ordered can't add a code afterwards.
        late, _ = self.customer()
        self.assertEqual(self.place(late).status_code, 201)
        self.assertEqual(self.call("account/referral", "POST", {"code": code}, late).status_code, 409)
        self.loyalty(enabled=False, referrals_enabled=False)

    # recommendations, buy again and regular orders --------------------------
    def second_product(self):
        from app.data import seed_products
        seeds = list(seed_products())
        other = next(p for p in seeds[1:] if p["name"] != seeds[0]["name"])
        return self.db.write_product({**other, "sku": "", "stock": 9, "variant_group": ""})

    def test_bought_together_recommendations_and_buy_again(self):
        self.enable_cod()
        other = self.second_product()
        headers, _ = self.customer()
        cart = self.add(headers, 1)
        cart = self.call("cart/items", "PUT", {"product_id": other["id"], "quantity": 1, "version": cart["version"]}, headers).json()
        order = self.call("orders", "POST", {**self.order_body(cart), "payment_method": "cod"}, headers)
        self.assertEqual(order.status_code, 201, order.text)
        recommended = self.call(f"products/{self.product['id']}/recommendations").json()["items"]
        self.assertEqual(recommended[0]["id"], other["id"])
        self.assertEqual((recommended[0]["reason"], recommended[0]["together_count"]), ("bought_together", 1))
        self.assertNotIn(self.product["id"], [r["id"] for r in recommended])
        cart = self.add(headers, 1)
        self.assertEqual(self.call("cart/recommendations", headers=headers).json()["items"][0]["id"], other["id"])
        self.assertEqual({p["id"] for p in self.call("account/buy-again", headers=headers).json()["items"]}, {self.product["id"], other["id"]})

        # Buy again puts what is still on sale back in the cart.
        self.db.collection("products").update_one({"_id": other["id"]}, {"$set": {"status": "draft"}})
        again = self.call(f"orders/{order.json()['id']}/reorder", "POST", {"version": cart["version"]}, headers)
        self.assertEqual(again.status_code, 200, again.text)
        self.assertEqual(again.json()["skipped"], [other["name"]])
        self.assertEqual(again.json()["cart"]["items"][0]["quantity"], 2)
        self.assertEqual(self.call(f"orders/{order.json()['id']}/reorder", "POST", {"version": 0}, headers).status_code, 409)

    def test_regular_order_reminders_are_sent_once_per_due_date(self):
        from app import reminders
        self.enable_cod()
        headers, user_id = self.customer()
        order = self.place(headers).json()
        self.assertEqual(self.call(f"orders/{order['id']}/repeat", "POST", {"every_days": 9}, headers).status_code, 422)
        plan = self.call(f"orders/{order['id']}/repeat", "POST", {"every_days": 14}, headers)
        self.assertEqual(plan.status_code, 201, plan.text)
        self.assertEqual(self.call("account/repeat-plans", headers=headers).json()["due"], [])
        self.db.collection("repeat_plans").update_one({"_id": plan.json()["id"]}, {"$set": {"next_at": self.db.collection("orders").find_one()["created_at"] - timedelta(days=1)}})
        self.assertEqual(len(self.call("account/repeat-plans", headers=headers).json()["due"]), 1)
        with patch("app.messaging.send_template", return_value="wamid.qa") as send:
            reminders.send_due_plans()
            reminders.send_due_plans()
        self.assertEqual(send.call_count, 1)
        self.assertEqual(send.call_args.args[1], "qa_repeat")
        self.assertEqual(send.call_args.args[3], f"orders/{order['id']}")
        self.assertEqual(self.call("account/repeat-plans", headers=headers).json()["due"], [])
        stopped = self.call(f"account/repeat-plans/{plan.json()['id']}", "DELETE", headers=headers)
        self.assertEqual(stopped.json()["items"], [])

    def test_abandoned_cart_reminder_goes_once_to_opted_in_customers(self):
        from app import reminders
        self.enable_cod()
        self.assertEqual(self.staff_call("reminder-settings", "PUT", {"cart_enabled": True, "cart_delay_hours": 2, "cart_quiet_days": 3}).status_code, 200)
        opted, opted_id = self.customer()
        quiet, quiet_id = self.customer()
        self.assertEqual(self.call("account/preferences", "PUT", {"whatsapp_updates": True}, opted).json()["whatsapp_updates"], True)
        for headers in (opted, quiet):
            self.add(headers, 1)
        def age(user_id, hours):
            self.db.collection("carts").update_one({"_id": "user:" + user_id}, {"$set": {"updated_at": self.db.collection("carts").find_one({"_id": "user:" + user_id})["updated_at"] - timedelta(hours=hours)}})
        with patch("app.messaging.send_template", return_value="wamid.qa") as send:
            reminders.send_cart_reminders()
            self.assertEqual(send.call_count, 0)  # too soon
            age(opted_id, 3)
            age(quiet_id, 3)
            reminders.send_cart_reminders()
            reminders.send_cart_reminders()
            self.assertEqual(send.call_count, 1)
            self.assertEqual(send.call_args.args[0][-10:], self.db.collection("users").find_one({"_id": opted_id})["phone"][-10:])
            # A changed cart is not reminded again inside the quiet period.
            self.add(opted, 2)
            age(opted_id, 3)
            reminders.send_cart_reminders()
            self.assertEqual(send.call_count, 1)
        cart = self.call("cart", headers=opted).json()
        order = self.call("orders", "POST", {**self.order_body(cart), "payment_method": "cod"}, opted)
        self.assertEqual(order.status_code, 201, order.text)
        self.assertTrue(self.db.collection("orders").find_one({"number": order.json()["number"]})["recovered_from_reminder"])
        report = self.staff_call("reminder-settings").json()
        self.assertEqual((report["last_30_days"]["cart_reminders_sent"], report["last_30_days"]["orders_recovered"]), (1, 1))
        self.assertTrue(report["cart_template_ready"])
        self.staff_call("reminder-settings", "PUT", {"cart_enabled": False, "cart_delay_hours": 2, "cart_quiet_days": 3})


if __name__ == "__main__":
    unittest.main()
