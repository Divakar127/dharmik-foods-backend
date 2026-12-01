"""Customer onboarding and staff insights, with providers mocked and isolated Mongo data."""
import secrets
import unittest
from datetime import timedelta
from unittest.mock import Mock, patch
from uuid import uuid4
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import SecretStr


class CustomerInsightTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app.core.config import settings
        from app import mongo_repository as db, commerce
        from app.main import app
        cls.settings, cls.db, cls.commerce = settings, db, commerce
        names = ("mongo_collection_prefix", "whatsapp_access_token", "whatsapp_phone_number_id", "whatsapp_otp_template", "whatsapp_otp_secret", "google_client_id", "google_client_secret")
        cls.old = {key: getattr(settings, key) for key in names}
        cls.prefix = "qa_"+uuid4().hex[:12]+"_"
        settings.mongo_collection_prefix = cls.prefix
        settings.whatsapp_access_token = SecretStr("test-meta-token")
        settings.whatsapp_phone_number_id = "123456"
        settings.whatsapp_otp_template = "test_authentication"
        settings.whatsapp_otp_secret = SecretStr("test-secret-at-least-thirty-two-characters")
        settings.google_client_id = "test-client"
        settings.google_client_secret = SecretStr("test-google-secret")
        cls.context = TestClient(app)
        cls.api = cls.context.__enter__()
        cls.staff = {"X-Warehouse-Key": settings.warehouse_api_key}

    @classmethod
    def tearDownClass(cls):
        try:
            for name in cls.db.database().list_collection_names():
                if name.startswith(cls.prefix): cls.db.database().drop_collection(name)
            cls.context.__exit__(None, None, None)
        finally:
            for key, value in cls.old.items(): setattr(cls.settings, key, value)

    def setUp(self):
        self.phone = "+919"+str(secrets.randbelow(1000000000)).zfill(9)
        self.db.collection("auth_limits").delete_many({})
        patch("app.whatsapp_auth.requests.post", return_value=Mock(json=lambda: {"messages": [{"id": "test-message"}]}, raise_for_status=lambda: None)).start()
        patch("app.whatsapp_auth.secrets.randbelow", return_value=123456).start()
        self.addCleanup(patch.stopall)

    def start(self):
        response = self.api.post("/api/v1/auth/whatsapp/start", json={"phone": self.phone, "consent": True})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["challenge_id"]

    def verify(self, challenge):
        return self.api.post("/api/v1/auth/whatsapp/verify", json={"phone": self.phone, "challenge_id": challenge, "code": "123456"})

    def login(self):
        response = self.verify(self.start())
        self.assertEqual(response.status_code, 200, response.text)
        return response.json(), {"Authorization": "Bearer "+response.json()["token"]}

    def test_new_customer_name_and_returning_identity(self):
        result, headers = self.login()
        ident = result["user"]["id"]
        self.assertTrue(result["user"]["needs_name"])
        self.assertFalse(result["user"]["profile_complete"])
        self.assertEqual(self.db.collection("users").count_documents({"whatsapp_phone": self.phone}), 1)
        self.assertEqual(self.db.collection("customer_logins").count_documents({"user_id": ident}), 1)
        for name in ("", "A", "Customer", "12345", "x"*121, "Full\nName"):
            self.assertEqual(self.api.patch("/api/v1/auth/name", json={"name": name}, headers=headers).status_code, 422, name)
        self.assertEqual(self.api.patch("/api/v1/auth/name", json={"name": "Test Person"}).status_code, 401)
        self.assertEqual(self.api.patch("/api/v1/auth/name", json={"name": "Test Person", "phone": "+919999999999"}, headers=headers).status_code, 422)
        saved = self.api.patch("/api/v1/auth/name", json={"name": "  அருண் குமார்  "}, headers=headers)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["name"], "அருண் குமார்")
        self.assertFalse(saved.json()["needs_name"])
        self.assertTrue(saved.json()["profile_complete"])
        self.assertTrue(saved.json()["phone_verified"])
        self.assertEqual(saved.json()["phone"], self.phone)
        for _ in range(2): self.api.get("/api/v1/auth/me", headers=headers)
        self.assertEqual(self.db.collection("customer_logins").count_documents({"user_id": ident}), 1)
        again, _ = self.login()
        self.assertEqual(again["user"]["id"], ident)
        self.assertEqual(again["user"]["name"], "அருண் குமார்")
        self.assertFalse(again["user"]["needs_name"])
        self.assertEqual(self.db.collection("users").find_one({"_id": ident})["login_count"], 2)
        self.assertEqual(self.db.collection("users").count_documents({"whatsapp_phone": self.phone}), 1)

    def test_failed_login_transaction_leaves_no_customer_or_history(self):
        challenge = self.start()
        with patch("app.commerce.record_login", side_effect=HTTPException(503, "Temporary write failure")):
            self.assertEqual(self.verify(challenge).status_code, 503)
        self.assertIsNone(self.db.collection("users").find_one({"whatsapp_phone": self.phone}))
        self.assertIsNotNone(self.db.collection("otp_challenges").find_one({"challenge": challenge}))
        verified = self.verify(challenge)
        self.assertEqual(verified.status_code, 200, verified.text)
        ident = verified.json()["user"]["id"]
        self.assertEqual(self.db.collection("customer_logins").count_documents({"user_id": ident}), 1)
        self.assertEqual(self.verify(challenge).status_code, 401)
        self.assertEqual(self.db.collection("customer_logins").count_documents({"user_id": ident}), 1)

    def test_google_login_records_success_without_duplicate_customer(self):
        sub = uuid4().hex
        with patch("app.commerce.verify_google", return_value={"sub": sub, "email": "qa@example.com", "name": "Google Customer"}):
            ids = []
            for _ in range(2):
                state = self.api.post("/api/v1/auth/google/start").json()["state"]
                response = self.api.post("/api/v1/auth/google/callback", json={"state": state, "code": "test-code"})
                self.assertEqual(response.status_code, 200, response.text)
                ids.append(response.json()["user"]["id"])
        self.assertEqual(ids[0], ids[1])
        self.assertEqual(self.db.collection("customer_logins").count_documents({"user_id": ids[0], "provider": "google"}), 2)

    def test_staff_insights_financial_accuracy_history_and_privacy(self):
        result, headers = self.login()
        ident = result["user"]["id"]
        self.api.patch("/api/v1/auth/name", json={"name": "Customer QA [1]"}, headers=headers)
        now = self.commerce.now()
        self.db.collection("users").update_one({"_id": ident}, {"$set": {"google_sub": "private-google-sub", "private_secret": "never-expose-this"}})
        for i in range(12):
            self.db.collection("orders").insert_one({"_id": uuid4().hex, "user_id": ident, "idempotency_key": str(i), "number": "QA-"+uuid4().hex,
                "created_at": now+timedelta(seconds=i), "total": "100.10", "payment_status": "paid" if i<5 else "unpaid",
                "fulfillment_status": "ready" if i<5 else "on_hold", "shipping_address": {"recipient": "QA Customer", "line1": "QA address"},
                "items": [{"name": "QA product", "sku": "QA-001", "quantity": 2, "unit_price": "50.05", "line_total": "100.10"}]})
        for _ in range(10): self.commerce.record_login(ident, "whatsapp", now)
        path = "/api/v1/warehouse/customers/"+ident
        self.assertEqual(self.api.get(path).status_code, 401)
        detail = self.api.get(path, headers=self.staff)
        self.assertEqual(detail.status_code, 200, detail.text)
        body = detail.json()
        self.assertEqual(body["metrics"]["order_count"], 12)
        self.assertEqual(body["metrics"]["paid_order_count"], 5)
        self.assertEqual(body["metrics"]["unpaid_order_count"], 7)
        self.assertEqual(body["metrics"]["paid_total"], "500.50")
        self.assertEqual(body["metrics"]["prepared_total"], "1201.20")
        self.assertEqual(body["metrics"]["recorded_logins"], 11)
        self.assertEqual(body["metrics"]["active_sessions"], 1)
        self.assertEqual(len(body["orders"]["items"]), 10)
        self.assertEqual(len(body["logins"]["items"]), 10)
        second = self.api.get(path, params={"orders_page": 2, "logins_page": 2}, headers=self.staff).json()
        self.assertEqual(len(second["orders"]["items"]), 2)
        self.assertEqual(len(second["logins"]["items"]), 1)
        self.assertNotIn("private-google-sub", detail.text)
        self.assertNotIn("never-expose-this", detail.text)
        self.assertNotIn(result["token"], detail.text)
        listing = self.api.get("/api/v1/warehouse/customers", params={"q": "Customer QA [1]"}, headers=self.staff).json()
        self.assertEqual(listing["total"], 1)
        self.assertEqual(listing["items"][0]["paid_total"], "500.50")
        other, _ = self.login_other()
        empty = self.api.get("/api/v1/warehouse/customers/"+other["user"]["id"], headers=self.staff).json()
        self.assertEqual(empty["orders"]["total"], 0)

    def login_other(self):
        self.phone = "+918"+str(secrets.randbelow(1000000000)).zfill(9)
        return self.login()

    def test_legacy_history_is_not_fabricated(self):
        ident = uuid4().hex
        self.db.collection("users").insert_one({"_id": ident, "name": "Legacy Customer", "created_at": self.commerce.now(), "last_login_at": self.commerce.now()})
        body = self.api.get("/api/v1/warehouse/customers/"+ident, headers=self.staff).json()
        self.assertIsNotNone(body["customer"]["last_login_at"])
        self.assertEqual(body["metrics"]["recorded_logins"], 0)
        self.assertEqual(body["logins"]["items"], [])
        self.assertEqual(self.api.get("/api/v1/warehouse/customers/"+uuid4().hex, headers=self.staff).status_code, 404)


if __name__ == "__main__": unittest.main()
