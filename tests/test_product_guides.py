"""Product guides against real MongoDB, in disposable prefixed collections."""
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

BASE = {"name": "Guide test kollu", "description": "Horse gram used only by this test.", "price": "90", "category": "Groceries", "collection": "Everyday nourishment",
        "ingredients": "Horse gram", "allergens": "None declared", "storage": "Keep dry", "origin": "Tamil Nadu", "stock": 5, "status": "published",
        "variant_group": "guide-test-kollu"}
GUIDE = {"benefits": [{"text": "A source of protein.", "source": "Indian Food Composition Tables", "source_url": "https://example.org/ifct"}],
         "usage": [{"text": "Soak overnight, then pressure cook."}],
         "recipes": [{"title": "Kollu rasam", "minutes": 30, "serves": 4, "ingredients": ["1 cup kollu", " "], "steps": ["Cook the kollu.", "Simmer with tamarind."]}],
         "videos": [{"title": "Cooking kollu", "url": "https://youtu.be/abcdefghijk"}]}


class ProductGuideTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app.core.config import settings
        from app import mongo_repository as db, storefront_sync
        from app.main import app
        cls.db, cls.settings, cls.old_prefix = db, settings, settings.mongo_collection_prefix
        cls.prefix = settings.mongo_collection_prefix = "qa_" + uuid4().hex[:12] + "_"
        # Never tell the real store about test guides.
        cls.quiet = patch.object(storefront_sync, "publish"); cls.published = cls.quiet.start()
        cls.context = TestClient(app); cls.api = cls.context.__enter__()
        cls.staff = {"X-Warehouse-Key": settings.warehouse_api_key}
        cls.small = db.write_product({**BASE, "pack_size": "250 g", "variant_label": "250 g"})["id"]
        cls.large = db.write_product({**BASE, "pack_size": "1 kg", "variant_label": "1 kg", "price": "320"})["id"]

    @classmethod
    def tearDownClass(cls):
        assert cls.prefix.startswith("qa_")
        for name in cls.db.database().list_collection_names():
            if name.startswith(cls.prefix):
                cls.db.database().drop_collection(name)
        cls.context.__exit__(None, None, None)
        cls.quiet.stop()
        cls.settings.mongo_collection_prefix = cls.old_prefix

    def call(self, path, method="GET", body=None, status=200, staff=True):
        reply = self.api.request(method, f"/api/v1/warehouse/guides{path}", json=body, headers=self.staff if staff else {})
        self.assertEqual(reply.status_code, status, reply.text)
        return reply.json()

    def public(self, ident):
        return self.api.get(f"/api/v1/products/{ident}").json()["guide"]

    def test_draft_review_approval_and_take_down(self):
        path = f"/{self.small}"
        self.call(path, staff=False, status=401)
        self.call("/999999", status=404)
        empty = self.call(path)
        self.assertEqual((empty["state"], empty["version"], empty["product"]["packs"]), ("none", 0, ["250 g", "1 kg"]))
        saved = self.call(path, "PUT", {"version": 0, "guide": GUIDE})
        self.assertEqual((saved["state"], saved["problems"], saved["guide"]["recipes"][0]["ingredients"]), ("draft", [], ["1 cup kollu"]))
        self.assertIsNone(self.public(self.small))
        self.call(path, "PUT", {"version": 0, "guide": GUIDE}, status=409)
        self.call(f"{path}/approve", "POST", {"version": saved["version"], "name": "Asha", "checked": True}, status=409)

        sent = self.call(f"{path}/submit", "POST", {"version": saved["version"], "name": "Ravi"})
        self.assertEqual(sent["state"], "review")
        self.assertEqual(self.api.get("/api/v1/warehouse/attention", headers=self.staff).json()["guides_review"], 1)
        self.call(f"{path}/approve", "POST", {"version": sent["version"], "name": "Asha", "checked": False}, status=422)
        self.assertIsNone(self.public(self.small))
        self.published.reset_mock()
        live = self.call(f"{path}/approve", "POST", {"version": sent["version"], "name": "Asha", "checked": True})
        self.published.assert_called_once()
        self.assertEqual((live["state"], [entry["name"] for entry in live["history"]]), ("live", ["Asha", "Ravi"]))
        # The other pack size shares the guide, empty parts are left out and the list stays light.
        guide = self.public(self.large)
        self.assertEqual(guide["videos"][0]["youtube_id"], "abcdefghijk")
        self.assertNotIn("avoid", guide)
        self.assertTrue(all("guide" not in item for item in self.api.get("/api/v1/products").json()["items"]))

        # Editing a live guide leaves the approved copy on the store until the next approval.
        changed = self.call(path, "PUT", {"version": live["version"], "guide": {**GUIDE, "usage": [{"text": "A different way to use it."}]}})
        self.assertEqual((changed["state"], changed["editing"]), ("draft", True))
        self.assertEqual(self.public(self.small)["usage"][0]["text"], "Soak overnight, then pressure cook.")
        again = self.call(f"{path}/submit", "POST", {"version": changed["version"], "name": "Ravi"})
        back = self.call(f"{path}/send-back", "POST", {"version": again["version"], "name": "Asha"})
        self.assertEqual(back["state"], "draft")

        # Renaming moves the products to another group; the guide still belongs to them.
        self.db.collection("products").update_many({"_id": {"$in": [self.small, self.large]}}, {"$set": {"variant_group": "guide-test-renamed"}})
        self.assertIsNotNone(self.public(self.small))
        listed = {item["id"]: item for item in self.call("")["items"]}
        self.assertEqual((len(listed), listed[self.small]["filled"]["recipes"]), (1, 1))
        down = self.call(f"{path}/take-down", "POST", {"version": back["version"], "name": "Asha"})
        self.assertEqual((down["state"], down["editing"]), ("draft", False))
        self.assertIsNone(self.public(self.small))

    def test_rules_for_claims_links_and_recipes(self):
        from pydantic import ValidationError
        from app.product_guides import Guide, Video, problems, youtube_id
        def said(**parts):
            return " ".join(problems(Guide(**parts)))
        source = {"source": "A study"}
        self.assertIn("say where this comes from", said(benefits=[{"text": "A source of iron."}]))
        for text in ("Cures kidney stones.", "Prevents diabetes.", "Helps treat asthma."):
            self.assertIn("take out", said(benefits=[{"text": text, **source}]), text)
        # Warnings about illness are allowed where they belong.
        self.assertEqual(said(avoid=[{"text": "Ask your doctor first if you have diabetes."}]), "")
        self.assertEqual(said(effects=[{"text": "Keeps you full for longer.", **source}]), "")
        self.assertIn("ingredients and steps", said(recipes=[{"title": "Rasam"}]))
        self.assertIn("at least one part", said())
        for url in ("https://www.youtube.com/watch?v=abcdefghijk&t=4", "https://m.youtube.com/shorts/abcdefghijk", "https://youtu.be/abcdefghijk?si=x"):
            self.assertEqual(youtube_id(url), "abcdefghijk", url)
        self.assertEqual(Video(title="Clip", url="https://example.org/a.mp4").url, "https://example.org/a.mp4")
        for url in ("http://example.org/a.mp4", "https://example.org/page", "javascript:alert(1)", "https://youtube.com.evil.example/watch?v=abcdefghijk"):
            with self.assertRaises(ValidationError, msg=url):
                Video(title="Clip", url=url)


if __name__ == "__main__":
    unittest.main()
