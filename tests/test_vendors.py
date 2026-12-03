"""Isolated Mongo-compatible vendor lifecycle tests. No external database or messages."""
import unittest
from datetime import date, timedelta
from unittest.mock import patch
from uuid import uuid4
import mongomock
from fastapi.testclient import TestClient
from app.main import app
from app.core.config import settings
from app import vendors

BASE = "/api/v1/warehouse/vendors"


class VendorTests(unittest.TestCase):
    def setUp(self):
        self.mongo = mongomock.MongoClient(tz_aware=True)
        self.database = self.mongo["vendor_qa"]
        self.patch = patch("app.mongo_repository.collection", side_effect=lambda name: self.database[name])
        self.patch.start()
        self.old_backend, self.old_key = settings.database_backend, settings.warehouse_api_key
        settings.database_backend = "mongodb"
        settings.warehouse_api_key = "isolated-vendor-test-key"
        self.staff = {"X-Warehouse-Key": settings.warehouse_api_key}
        vendors.initialize()
        # No lifespan: all vendor collections are supplied by the mock above.
        self.api = TestClient(app)

    def tearDown(self):
        self.api.close()
        self.patch.stop()
        self.mongo.close()
        settings.database_backend, settings.warehouse_api_key = self.old_backend, self.old_key

    def payload(self, **changes):
        return {"submission_id": str(uuid4()), "business_name": "QA Honey [Makers]", "brand_name": "QA Honey", "name": "Test Supplier",
                "email": uuid4().hex + "@example.com", "phone": "9876543210", "business_type": "producer", "city": "Coimbatore",
                "state": "Tamil Nadu", "categories": ["Groceries"], "channels": ["online", "store"],
                "product_summary": "Several honey varieties with different pack sizes.", "supply_capacity": "100 jars monthly; 7 day lead time.",
                "consent": True, **changes}

    def submit(self, body):
        return self.api.post("/api/v1/vendors/applications", json=body)

    def first(self, **params):
        return self.api.get(BASE, params=params, headers=self.staff).json()["items"][0]

    def test_intake_privacy_and_lifecycle(self):
        body = self.payload(gstin="33aabcu9603r1zx", fssai_number="1 2345 6789 01234")
        result = self.submit(body)
        self.assertEqual(result.status_code, 201, result.text)
        receipt = result.json()
        self.assertEqual(set(receipt), {"reference", "status"})
        self.assertEqual(self.submit(body).json(), receipt)
        self.assertEqual(self.submit({**body, "business_name": "Different"}).status_code, 409)
        self.assertEqual(self.api.get(BASE).status_code, 401)
        row = self.first(q=receipt["reference"])
        self.assertEqual(row["stage"], "new")
        self.assertTrue(row["flags"]["unassigned"])
        url = f"{BASE}/{row['id']}"
        self.assertEqual(self.api.get(url).status_code, 401)
        detail = self.api.get(url, headers=self.staff).json()
        self.assertEqual(detail["phone"], "+919876543210")
        self.assertEqual(detail["gstin"], "33AABCU9603R1ZX")
        self.assertEqual(detail["fssai_number"], "12345678901234")
        self.assertNotIn("fingerprint", detail)
        self.assertEqual(detail["activity"][0]["kind"], "system")

        version = detail["version"]
        steps = [{"stage": "screening", "owner": "Priya", "follow_up": (date.today() - timedelta(days=1)).isoformat()},
                 {"stage": "samples", "samples": [{"id": "sample1", "product": "Wild honey 250 g", "result": "passed"}]},
                 {"stage": "compliance", "documents": [{"id": "doc001", "kind": "fssai", "number": "12345678901234", "expires_on": (date.today() + timedelta(days=10)).isoformat(), "verified": True}]},
                 {"stage": "terms", "terms": {"payment_terms": "Net 30", "lead_time_days": 7}, "scores": {"quality": 5, "price": 4}},
                 {"stage": "active", "decision_reason": "Strong range and verified licence", "approved_channels": ["online"]}]
        for step in steps:
            self.assertEqual(self.api.patch(url, json={"version": version, **step}).status_code, 401)
            saved = self.api.patch(url, json={"version": version, "by": "QA", **step}, headers=self.staff)
            self.assertEqual(saved.status_code, 200, saved.text)
            self.assertEqual(saved.json()["version"], version + 1)
            self.assertEqual(self.api.patch(url, json={"version": version, **step}, headers=self.staff).status_code, 409)
            version += 1
        final = saved.json()
        self.assertEqual(final["stage"], "active")
        self.assertEqual(final["score"], 4.5)
        self.assertIsNotNone(final["decided_at"])
        self.assertEqual(final["flags"]["documents_expiring"], 1)
        kinds = [entry["kind"] for entry in final["activity"]]
        for kind in ("stage", "owner", "follow_up", "sample", "document", "terms", "score"):
            self.assertIn(kind, kinds)
        noted = self.api.post(f"{url}/activity", json={"kind": "call", "text": "Agreed first order.", "by": "QA"}, headers=self.staff)
        self.assertEqual(noted.status_code, 201, noted.text)
        self.assertEqual(noted.json()["activity"][0]["text"], "Agreed first order.")
        self.assertEqual(noted.json()["version"], version)
        self.assertEqual(self.database.products.count_documents({}), 0)

        listing = self.api.get(BASE, params={"stage": "active"}, headers=self.staff).json()
        self.assertEqual(listing["total"], 1)
        self.assertEqual(listing["counts"]["active"], 1)
        self.assertEqual(listing["kpis"]["active"], 1)
        self.assertEqual(listing["owners"], ["Priya"])
        self.assertEqual(listing["kpis"]["documents_expiring"], 1)
        self.assertEqual(self.api.get(BASE, params={"attention": "true"}, headers=self.staff).json()["total"], 1)

        status = self.api.post("/api/v1/vendors/status", json={"reference": receipt["reference"].lower(), "email": body["email"].upper()})
        self.assertEqual(status.status_code, 200, status.text)
        self.assertEqual(status.json()["state"], "approved")
        self.assertNotIn("decision_reason", status.json())
        self.assertEqual(self.api.post("/api/v1/vendors/status", json={"reference": receipt["reference"], "email": "other@example.com"}).status_code, 404)

    def test_waiting_on_vendor_is_shown_to_the_applicant(self):
        body = self.payload()
        reference = self.submit(body).json()["reference"]
        row = self.first(q=reference)
        url = f"{BASE}/{row['id']}"
        saved = self.api.patch(url, json={"version": row["version"], "waiting_on_vendor": True, "waiting_note": "Please send your FSSAI licence."}, headers=self.staff).json()
        self.assertTrue(saved["waiting_on_vendor"])
        status = self.api.post("/api/v1/vendors/status", json={"reference": reference, "email": body["email"]}).json()
        self.assertEqual(status["state"], "action_needed")
        self.assertEqual(status["message"], "Please send your FSSAI licence.")

    def test_manual_create_duplicates_and_export(self):
        body = self.payload(gstin="33AABCU9603R1ZX")
        self.submit(body)
        made = self.api.post(BASE, json={"business_name": "=Trade Fair Oils", "name": "Ravi", "phone": "9876543210", "gstin": "33AABCU9603R1ZX",
                                          "categories": ["Oils & ghee"], "source": "trade_fair", "owner": "Priya", "by": "QA"}, headers=self.staff)
        self.assertEqual(made.status_code, 201, made.text)
        self.assertEqual(made.json()["source"], "trade_fair")
        self.assertEqual(made.json()["owner"], "Priya")
        detail = self.api.get(f"{BASE}/{made.json()['id']}", headers=self.staff).json()
        self.assertEqual(len(detail["duplicates"]), 1)
        csv = self.api.get(f"{BASE}/export", headers=self.staff)
        self.assertEqual(csv.status_code, 200)
        self.assertIn("text/csv", csv.headers["content-type"])
        self.assertIn("'=Trade Fair Oils", csv.text)
        self.assertEqual(self.api.get(f"{BASE}/export").status_code, 401)

    def test_validation_and_abuse_controls(self):
        for change in [{"consent": False}, {"categories": []}, {"categories": ["Fake"]}, {"channels": []}, {"channels": ["unknown"]}, {"phone": "123"},
                       {"email": "invalid"}, {"catalog_url": "javascript:alert(1)"}, {"catalog_url": "https://user:secret@example.com"},
                       {"stage": "active"}, {"notes": "not permitted"}, {"product_summary": "short"}, {"gstin": "NOTAGSTIN"}, {"fssai_number": "123"}]:
            result = self.submit(self.payload(**change))
            self.assertEqual(result.status_code, 422, (change, result.text))
        self.assertEqual(self.submit(self.payload(website="bot")).status_code, 400)
        email = "rate@example.com"
        for _ in range(5):
            self.assertEqual(self.submit(self.payload(email=email)).status_code, 201)
        self.assertEqual(self.submit(self.payload(email=email)).status_code, 429)
        self.assertEqual(self.api.get(BASE, headers={"X-Warehouse-Key": "wrong"}).status_code, 401)
        self.assertEqual(self.api.get(BASE, params={"stage": "invalid"}, headers=self.staff).status_code, 422)
        self.assertEqual(self.api.get(f"{BASE}/{'0' * 32}", headers=self.staff).status_code, 404)
        row = self.first()
        bad = self.api.patch(f"{BASE}/{row['id']}", json={"version": row["version"], "scores": {"quality": 9}}, headers=self.staff)
        self.assertEqual(bad.status_code, 422)

    def test_legacy_records_are_upgraded(self):
        self.database.vendors.insert_one({"_id": "a" * 32, "reference": "DFV-AAAAAAAAAAAA", "business_name": "Old Co", "name": "Old", "email": "Old@Example.com",
                                          "phone": "+919876543210", "status": "info_requested", "notes": "Asked for samples", "assigned_to": "Priya",
                                          "history": [{"status": "new", "at": vendors.now()}], "product_summary": "x" * 30, "categories": [], "channels": ["online"],
                                          "created_at": vendors.now(), "updated_at": vendors.now(), "version": 3})
        vendors.initialize()
        detail = self.api.get(f"{BASE}/{'a' * 32}", headers=self.staff).json()
        self.assertEqual(detail["stage"], "screening")
        self.assertTrue(detail["waiting_on_vendor"])
        self.assertEqual(detail["owner"], "Priya")
        self.assertIn("Asked for samples", [entry["text"] for entry in detail["activity"]])

    def test_search_and_pagination(self):
        for i in range(3):
            self.assertEqual(self.submit(self.payload(business_name=f"QA [Makers] {i}")).status_code, 201)
        first = self.api.get(BASE, params={"q": "[Makers]", "page_size": 2}, headers=self.staff).json()
        self.assertEqual(first["total"], 3)
        self.assertEqual(len(first["items"]), 2)
        second = self.api.get(BASE, params={"q": "[Makers]", "page_size": 2, "page": 2}, headers=self.staff).json()
        self.assertEqual(len(second["items"]), 1)
        self.assertNotEqual(second["items"][0]["id"], first["items"][0]["id"])


if __name__ == "__main__":
    unittest.main()
