"""Order confirmation emails: when they are queued, what they say, and how failures are retried.

Real transactional QA database; Razorpay and the mail server are mocked.
"""
import smtplib
import unittest
from datetime import timedelta
from unittest.mock import patch

from pydantic import SecretStr

from tests import test_operations, test_payments


class Mail:
    """Turns mail on for one test and collects what would have been sent."""
    def mail_on(self):
        from app import order_emails
        self.emails = order_emails
        for name, value in {"smtp_host": "smtp.example.com", "smtp_username": "qa", "smtp_password": SecretStr("qa"),
                "email_from": "orders@example.com", "email_reply_to": "", "storefront_url": "https://store.example.com"}.items():
            patcher = patch.object(self.settings, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        # Each test sees only its own orders.
        self.db.collection("orders").update_many({}, {"$unset": {"confirmation_email": ""}})

    def send(self, error=None):
        with patch("app.order_emails.deliver", side_effect=error) as deliver:
            self.emails.send_due()
        return [call.args[0] for call in deliver.call_args_list]

    def state(self, ident):
        return self.db.collection("orders").find_one({"_id": ident}).get("confirmation_email")

    def make_due(self, ident):
        self.db.collection("orders").update_one({"_id": ident}, {"$set": {"confirmation_email.next_at": self.commerce.now() - timedelta(seconds=1)}})


class CashOrderEmailTests(Mail, unittest.TestCase):
    call = test_operations.OperationsTests.call
    login = test_operations.OperationsTests.login
    add = test_operations.OperationsTests.add
    order_body = test_operations.OperationsTests.order_body
    setUp = test_operations.OperationsTests.setUp
    setUpClass = classmethod(test_operations.OperationsTests.setUpClass.__func__)
    tearDownClass = classmethod(test_operations.OperationsTests.tearDownClass.__func__)
    staff_call = test_operations.OperationsTests.staff_call
    customer = test_operations.OperationsTests.customer
    enable_cod = test_operations.OperationsTests.enable_cod
    cod_order = test_operations.OperationsTests.cod_order
    move = test_operations.OperationsTests.move

    def test_cash_order_is_emailed_once_with_escaped_details(self):
        self.mail_on()
        self.enable_cod()
        headers, order = self.cod_order()
        self.assertNotIn("confirmation_email", order)
        self.assertNotIn("confirmation_email", self.call(f"orders/{order['id']}", headers=headers).json())
        self.db.collection("orders").update_one({"_id": order["id"]}, {"$set": {"customer.name": "<b>QA</b>"}})
        sent = self.send()
        self.assertEqual(len(sent), 1)
        message = sent[0]
        self.assertEqual(message["To"], order["customer"]["email"])
        self.assertEqual(message["Subject"], f"Order confirmed: {order['number']}")
        text = message.get_body(("plain",)).get_content()
        html = message.get_body(("html",)).get_content()
        for body in (text, html):
            self.assertIn(f"https://store.example.com/orders/{order['id']}", body)
            self.assertIn("To pay on delivery", body)
            self.assertIn("within 7 days of delivery", body)
            self.assertIn(self.emails.money(order["total"]), body)
        self.assertNotIn("<b>QA</b>", html)
        self.assertIn("&lt;b&gt;QA&lt;/b&gt;", html)
        self.assertEqual(self.state(order["id"])["status"], "sent")
        self.make_due(order["id"])
        self.assertEqual(self.send(), [])

    def test_failures_wait_retry_then_stop_and_keep_the_order(self):
        self.mail_on()
        self.enable_cod()
        _, order = self.cod_order()
        refused = smtplib.SMTPServerDisconnected("down")
        self.assertEqual(len(self.send(refused)), 1)
        self.assertEqual(self.state(order["id"])["status"], "pending")
        self.assertEqual(self.send(), [], "Not retried before its delay")
        for _ in self.emails.RETRY_MINUTES:
            self.make_due(order["id"])
            self.assertEqual(len(self.send(refused)), 1)
        self.assertEqual(self.state(order["id"])["status"], "failed")
        self.make_due(order["id"])
        self.assertEqual(self.send(), [])
        self.assertEqual(self.staff_call(f"orders/{order['id']}").json()["fulfillment_status"], "processing")

    def test_unsent_when_off_cancelled_or_too_old(self):
        self.mail_on()
        self.enable_cod()
        _, order = self.cod_order()
        with patch.object(self.settings, "smtp_host", ""):
            self.assertEqual(self.send(), [])
        self.assertEqual(self.state(order["id"])["attempts"], 0)
        self.move(order["id"], "cancelled")
        self.assertEqual(self.send(), [])
        self.assertEqual(self.state(order["id"])["status"], "skipped")
        self.add_stock()
        _, late = self.cod_order()
        self.db.collection("orders").update_one({"_id": late["id"]}, {"$set": {"confirmation_email.queued_at": self.commerce.now() - timedelta(days=3)}})
        self.assertEqual(self.send(), [])
        self.assertEqual(self.state(late["id"])["status"], "skipped")

    def add_stock(self):
        self.db.collection("products").update_one({"_id": self.product["id"]}, {"$set": {"stock": 8}})

    def test_an_abandoned_claim_is_picked_up_again(self):
        self.mail_on()
        self.enable_cod()
        _, order = self.cod_order()
        self.assertEqual(self.emails.claim()["_id"], order["id"])
        self.assertIsNone(self.emails.claim(), "Another worker can't take a claimed email")
        self.make_due(order["id"])
        self.assertEqual(len(self.send()), 1)

    def test_connection_is_encrypted_before_sign_in(self):
        self.mail_on()
        with patch("app.order_emails.smtplib.SMTP") as smtp:
            self.emails.deliver("message")
        names = [call[0] for call in smtp.return_value.method_calls]
        self.assertEqual(names, ["starttls", "login", "send_message"])


class OnlineOrderEmailTests(Mail, unittest.TestCase):
    call = test_payments.PaymentTests.call
    login = test_payments.PaymentTests.login
    add = test_payments.PaymentTests.add
    order_body = test_payments.PaymentTests.order_body
    setUp = test_payments.PaymentTests.setUp
    setUpClass = classmethod(test_payments.PaymentTests.setUpClass.__func__)
    tearDownClass = classmethod(test_payments.PaymentTests.tearDownClass.__func__)
    prepare = test_payments.PaymentTests.prepare
    verify = test_payments.PaymentTests.verify
    webhook = test_payments.PaymentTests.webhook

    def test_only_a_verified_payment_sends_and_replays_do_not_repeat(self):
        self.mail_on()
        self.prepare()
        self.assertIsNone(self.state(self.order["id"]))
        self.assertEqual(self.send(), [])
        self.assertEqual(self.verify().status_code, 200)
        sent = self.send()
        self.assertEqual(len(sent), 1)
        self.assertIn("Total paid", sent[0].get_body(("plain",)).get_content())
        self.assertEqual(self.webhook().status_code, 200)
        self.assertEqual(self.verify().status_code, 200)
        self.assertEqual(self.send(), [])

    def test_payment_needing_review_is_not_called_confirmed(self):
        self.mail_on()
        self.prepare()
        self.db.collection("products").update_one({"_id": self.product["id"]}, {"$set": {"stock": 0}})
        self.assertEqual(self.verify().status_code, 200)
        message = self.send()[0]
        self.assertIn("We've received your payment", message["Subject"])
        self.assertNotIn("confirmed:", message["Subject"])


if __name__ == "__main__":
    unittest.main()
