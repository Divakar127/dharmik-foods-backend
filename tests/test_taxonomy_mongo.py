"""Production-adapter coverage using disposable MongoDB collections only."""
import unittest
from uuid import uuid4
from fastapi.testclient import TestClient


class MongoTaxonomyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app.core.config import settings
        from app import mongo_repository as db
        from app.main import app
        if settings.database_backend != "mongodb" or not settings.mongodb_uri.get_secret_value():
            raise unittest.SkipTest("Requires configured MongoDB replica set")
        cls.db, cls.settings, cls.original = db, settings, settings.mongo_collection_prefix
        cls.prefix = "qa_" + uuid4().hex[:12] + "_"
        settings.mongo_collection_prefix = cls.prefix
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
            cls.settings.mongo_collection_prefix = cls.original

    def create(self, category, collection="Everyday nourishment", **changes):
        body = dict(name="QA department product", description="A product used only for isolated category regression checks.",
                    price="100.00", category=category, collection=collection, pack_size="1 pack", ingredients="Composition details",
                    allergens="See pack", storage="Store as directed", origin="India", stock=5, status="published", **changes)
        response = self.api.post("/api/v1/warehouse/products", json=body, headers=self.staff)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def test_departments_price_filters_and_legacy_categories(self):
        from app.taxonomy import department_for
        legacy = self.create("Pottery")
        food = self.create("Fruits")
        beauty = self.create("Beauty care", "General essentials")
        self.assertEqual(legacy["category"], "Kitchen vessels")
        self.assertTrue(legacy["sku"].startswith("DF-POT-"))
        self.assertEqual(self.db.collection("products").find_one({"_id": legacy["id"]})["category"], "Pottery")
        for department in ("Food", "Non-food"):
            result = self.api.get("/api/v1/products", params={"department":department,"min_price":"100","max_price":"100","in_stock":"true"})
            self.assertEqual(result.status_code, 200, result.text)
            self.assertTrue(all(department_for(item["category"]) == department for item in result.json()["items"]))
        result = self.api.get("/api/v1/products", params={"department":"Non-food","collection":"General essentials"}).json()
        self.assertIn(legacy["id"], [p["id"] for p in result["items"]])
        self.assertIn(beauty["id"], [p["id"] for p in result["items"]])
        self.assertNotIn(food["id"], [p["id"] for p in result["items"]])
        self.assertEqual(self.api.get("/api/v1/products", params={"department":"Food","category":"Kitchen vessels"}).json()["total"], 0)

    def test_legacy_grain_links_and_dietary_boundary(self):
        grain = self.create("Grains & millets", sugar_smart=True, fibre_g="10", sugar_g="1")
        low_fibre = self.create("Fruits", sugar_smart=True, fibre_g="2", sugar_g="1")
        sweet = self.create("Fruits", "Diabetes-Friendly Picks", fibre_g="8", sugar_g="20")
        self.assertEqual(sweet["collection"], "High in fibre, low in sugar")
        self.assertEqual(grain["category"], "Groceries")
        self.assertTrue(grain["sku"].startswith("DF-GRM-"))
        old = self.api.get("/api/v1/products", params={"category":"Grains & millets"}).json()
        new = self.api.get("/api/v1/products", params={"category":"Groceries"}).json()
        self.assertEqual([p["id"] for p in old["items"]], [p["id"] for p in new["items"]])
        nonfood = self.create("Pet care", "General essentials")
        # A malformed historical record must still never leak into a dietary page.
        self.db.collection("products").update_one({"_id":nonfood["id"]},{"$set":{"sugar_smart":True}})
        # The earlier name still works, and shoppers only see foods whose figures match the claim.
        for name in ("High in fibre, low in sugar", "Diabetes-Friendly Picks"):
            result = self.api.get("/api/v1/products", params={"collection":name}).json()
            self.assertEqual([p["id"] for p in result["items"]], [grain["id"]])
        staff = self.api.get("/api/v1/warehouse/products", params={"collection":"High in fibre, low in sugar"}, headers=self.staff).json()
        self.assertLessEqual({grain["id"], low_fibre["id"], sweet["id"]}, {p["id"] for p in staff["items"]})

    def test_shopping_aisles_intersect_filters_and_paginate_in_mongo(self):
        grain = self.create("Grains & millets")
        spices = self.create("Spices")
        beauty = self.create("Beauty care", "General essentials")
        query = {"aisle":"pantry","page_size":100,"min_price":"100","max_price":"100"}
        response = self.api.get("/api/v1/products", params=query)
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        ids = [p["id"] for p in result["items"]]
        self.assertIn(grain["id"], ids)
        self.assertIn(spices["id"], ids)
        self.assertNotIn(beauty["id"], ids)
        first = self.api.get("/api/v1/products", params={**query,"page_size":1}).json()
        self.assertEqual(first["total"], result["total"])
        self.assertEqual(len(first["items"]), 1)
        self.assertEqual(self.api.get("/api/v1/products", params={"aisle":"pantry","category":"Beauty care"}).json()["total"], 0)
        legacy = self.api.get("/api/v1/products", params={"aisle":"pantry","category":"Grains & millets","page_size":100}).json()
        self.assertIn(grain["id"], [p["id"] for p in legacy["items"]])
