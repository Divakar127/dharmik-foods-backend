"""Contact intake and warehouse handling against disposable Mongo collections."""
import unittest
from uuid import uuid4
from fastapi.testclient import TestClient


class EnquiryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app.core.config import settings
        from app import mongo_repository as db
        from app.main import app
        cls.db, cls.settings = db, settings
        cls.old_prefix = settings.mongo_collection_prefix
        cls.prefix = "qa_" + uuid4().hex[:12] + "_"
        settings.mongo_collection_prefix = cls.prefix
        cls.context = TestClient(app)
        cls.api = cls.context.__enter__()
        cls.staff = {"X-Warehouse-Key": settings.warehouse_api_key}

    @classmethod
    def tearDownClass(cls):
        for name in cls.db.database().list_collection_names():
            if name.startswith(cls.prefix):
                cls.db.database().drop_collection(name)
        cls.context.__exit__(None, None, None)
        cls.settings.mongo_collection_prefix = cls.old_prefix

    def payload(self, **changes):
        return {"submission_id": str(uuid4()), "name": "Contact QA", "email": uuid4().hex+"@example.com",
                "phone": "9876543210", "topic": "product", "subject": "Ingredient enquiry",
                "message": "Please confirm the ingredients in this product.", "consent": True, **changes}

    def submit(self, body):
        return self.api.post("/api/v1/contact/enquiries", json=body)

    def test_guest_receipt_idempotency_and_private_details(self):
        body = self.payload()
        response = self.submit(body)
        self.assertEqual(response.status_code, 201, response.text)
        receipt = response.json()
        self.assertEqual(set(receipt), {"reference", "status"})
        self.assertEqual(receipt["status"], "received")
        self.assertEqual(self.submit(body).json(), receipt)
        self.assertEqual(self.submit({**body, "message": "A different message with the same request key."}).status_code, 409)
        self.assertEqual(self.db.collection("enquiries").count_documents({"reference": receipt["reference"]}), 1)
        items = self.api.get("/api/v1/warehouse/enquiries", params={"q": receipt["reference"]}, headers=self.staff).json()
        self.assertEqual(items["total"], 1)
        ident = items["items"][0]["id"]
        path = "/api/v1/warehouse/enquiries/"+ident
        self.assertEqual(self.api.get(path).status_code, 401)
        detail = self.api.get(path, headers=self.staff).json()
        self.assertEqual(detail["phone"], "+919876543210")
        self.assertNotIn("request_key", detail)
        self.assertNotIn("fingerprint", detail)
        update = {"version": detail["version"], "status": "in_progress", "notes": "Checking supplier information."}
        self.assertEqual(self.api.put(path, json=update).status_code, 401)
        saved = self.api.put(path, json=update, headers=self.staff)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["notes"], update["notes"])
        self.assertEqual(saved.json()["version"], 2)
        self.assertEqual(self.api.put(path, json=update, headers=self.staff).status_code, 409)
        self.assertEqual(self.submit(body).json(), receipt)
        filtered = self.api.get("/api/v1/warehouse/enquiries", params={"q": receipt["reference"], "status": "new"}, headers=self.staff).json()
        self.assertEqual(filtered["total"], 0)
        self.assertGreaterEqual(filtered["counts"]["in_progress"], 1)

    def test_validation_and_authentication(self):
        for changes in ({"consent": False}, {"email": "invalid"}, {"phone": "123"}, {"subject": "a"}, {"message": "short"}, {"topic": "unknown"}, {"notes": "not allowed"}, {"submission_id": "bad"}):
            self.assertEqual(self.submit(self.payload(**changes)).status_code, 422, changes)
        self.assertEqual(self.submit(self.payload(website="https://bot.example")).status_code, 400)
        self.assertEqual(self.api.get("/api/v1/warehouse/enquiries").status_code, 401)
        self.assertEqual(self.api.get("/api/v1/warehouse/enquiries", headers={"X-Warehouse-Key":"incorrect"}).status_code, 401)
        self.assertEqual(self.api.get("/api/v1/warehouse/enquiries/"+"0"*32, headers=self.staff).status_code, 404)
        self.assertEqual(self.api.get("/api/v1/warehouse/enquiries", params={"status":"invalid"}, headers=self.staff).status_code, 422)

    def test_rate_limit_and_literal_search(self):
        email = uuid4().hex+"@example.com"
        for i in range(5):
            self.assertEqual(self.submit(self.payload(email=email, subject=f"Rate test [{i}]", phone="")).status_code, 201)
        self.assertEqual(self.submit(self.payload(email=email)).status_code, 429)
        results = self.api.get("/api/v1/warehouse/enquiries", params={"q":"Rate test [1]", "page_size":1}, headers=self.staff).json()
        self.assertEqual(results["total"], 1)
        self.assertEqual(len(results["items"]), 1)


if __name__ == "__main__":
    unittest.main()
