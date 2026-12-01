"""Real MongoDB variety grouping and SKU-safe cart/order behavior in QA collections."""
import secrets
import unittest
from datetime import timedelta
from uuid import uuid4
from fastapi.testclient import TestClient


class VarietyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app.core.config import settings
        from app import mongo_repository as db, commerce
        from app.main import app
        cls.settings, cls.db, cls.commerce = settings, db, commerce
        cls.original = settings.mongo_collection_prefix
        cls.prefix = "qa_"+uuid4().hex[:12]+"_"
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
        finally: cls.settings.mongo_collection_prefix = cls.original

    def setUp(self):
        from app.data import seed_products
        self.base = {**next(seed_products()), "sku":"", "name":"QA Variety Ragi", "variant_group":"qa-ragi", "variant_label":"250 g", "pack_size":"250 g", "price":"100.00", "stock":5, "best_before":None, "status":"published"}
        for name in ("products", "variant_groups", "carts", "orders", "users", "customer_sessions"):
            self.db.collection(name).delete_many({})

    def create(self, **changes):
        response = self.api.post("/api/v1/warehouse/products", json={**self.base, **changes}, headers=self.staff)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def test_one_card_per_family_with_published_options_and_exact_sku_selection(self):
        first = self.create(stock=0)
        second = self.create(variant_label="500 g", pack_size="500 g", price="180.00")
        third = self.create(variant_label="1 kg", pack_size="1 kg", price="320.00")
        hidden = self.create(variant_label="Secret option", status="draft", price="400.00")
        page = self.api.get("/api/v1/products", params={"page_size":1}).json()
        self.assertEqual(page["total"], 1)
        self.assertEqual(page["items"][0]["id"], second["id"], "Choose an available representative")
        self.assertEqual({p["id"] for p in page["items"][0]["variants"]}, {first["id"], second["id"], third["id"]})
        self.assertNotIn("Secret option", str(page))
        self.assertEqual(self.api.get("/api/v1/products/"+str(hidden["id"])).status_code, 404)
        for query in (third["sku"].lower(), third["sku"].replace("-", "")):
            exact = self.api.get("/api/v1/products", params={"q":query}).json()
            self.assertEqual(exact["items"][0]["id"], third["id"])
        detail = self.api.get("/api/v1/products/"+str(first["id"])).json()
        self.assertFalse(detail["available"])
        self.assertEqual(len(detail["variants"]), 3)
        staff = self.api.get("/api/v1/warehouse/products", headers=self.staff).json()
        self.assertEqual(staff["total"], 4, "Warehouse keeps every separately stocked SKU")

    def test_pagination_filters_and_sort_apply_to_families(self):
        self.create()
        selected = self.create(variant_label="500 g", price="180.00")
        self.create(variant_group="qa-other", variant_label="Small", price="50.00")
        self.create(variant_group="qa-other", variant_label="Large", price="80.00")
        result = self.api.get("/api/v1/products", params={"page_size":1, "sort":"price-asc"}).json()
        self.assertEqual(result["total"], 2)
        self.assertEqual(result["items"][0]["price"], "50.00")
        filtered = self.api.get("/api/v1/products", params={"min_price":"150", "max_price":"200"}).json()
        self.assertEqual(filtered["total"], 1)
        self.assertEqual(filtered["items"][0]["id"], selected["id"])
        self.assertEqual(len(filtered["items"][0]["variants"]), 2)

    def test_family_validation_and_edit_conflicts(self):
        first = self.create()
        for changes, status in [({"variant_label":""},422), ({"variant_group":""},422), ({"variant_label":"250 G"},409), ({"category":"Nuts & seeds","variant_label":"Different category"},422)]:
            response = self.api.post("/api/v1/warehouse/products", json={**self.base, **changes}, headers=self.staff)
            self.assertEqual(response.status_code, status, response.text)
        from app.schemas import ProductWrite
        payload = {key:first[key] for key in ProductWrite.model_fields}
        payload.update(version=first["version"], variant_label="Small pack")
        self.assertEqual(self.api.put("/api/v1/warehouse/products/"+str(first["id"]), json=payload, headers=self.staff).status_code, 200)
        self.assertEqual(self.api.put("/api/v1/warehouse/products/"+str(first["id"]), json=payload, headers=self.staff).status_code, 409)
        self.assertEqual(self.api.post("/api/v1/warehouse/products", json=self.base).status_code, 401)

    def test_each_selected_sku_keeps_own_cart_price_stock_and_order_snapshot(self):
        first = self.create()
        second = self.create(variant_label="500 g", pack_size="500 g", price="180.00", stock=2)
        sold = self.create(variant_label="1 kg", pack_size="1 kg", price="320.00", stock=0)
        guest = secrets.token_urlsafe(32)
        headers = {"X-Cart-Token":guest}
        one = self.api.put("/api/v1/cart/items", json={"product_id":first["id"],"quantity":1,"version":0}, headers=headers).json()
        two_response = self.api.put("/api/v1/cart/items", json={"product_id":second["id"],"quantity":2,"version":one["version"]}, headers=headers)
        self.assertEqual(two_response.status_code, 200, two_response.text)
        two = two_response.json()
        self.assertEqual(two["total"], "460.00")
        self.assertEqual({p["sku"] for p in two["items"]}, {first["sku"],second["sku"]})
        self.assertEqual(self.api.put("/api/v1/cart/items", json={"product_id":second["id"],"quantity":3,"version":two["version"]}, headers=headers).status_code, 409)
        self.assertEqual(self.api.put("/api/v1/cart/items", json={"product_id":sold["id"],"quantity":1,"version":two["version"]}, headers=headers).status_code, 409)
        current = {"_id":uuid4().hex,"name":"Variety QA Customer","email":"qa@example.com","phone":"+919000000001","phone_verified":True,"created_at":self.commerce.now()}
        self.db.collection("users").insert_one(current)
        self.commerce.merge_guest(current, guest)
        cart = self.commerce.get_cart(current, "")
        self.assertEqual(len(cart["items"]), 2)
        token = secrets.token_urlsafe(32)
        self.db.collection("customer_sessions").insert_one({"_id":self.commerce.digest(token),"user_id":current["_id"],"expires_at":self.commerce.now()+timedelta(days=1)})
        self.db.collection("pages").update_one({"_id":"delivery"},{"$set":{"enabled":True,"areas":[{"pincode":"641005","enabled":True,"label":"QA area"}]}})
        response = self.api.post("/api/v1/orders", headers={"Authorization":"Bearer "+token}, json={"address":{"recipient":"Variety QA Customer","line1":"QA delivery address","line2":"","city":"Coimbatore","state":"Tamil Nadu","postal_code":"641005","country":"India"},"cart_version":cart["version"],"quote_token":cart["quote_token"],"idempotency_key":uuid4().hex,"acknowledge_unpaid":True})
        self.assertEqual(response.status_code, 201, response.text)
        order = response.json()
        self.assertEqual(order["total"], "460.00")
        self.assertEqual({p["variant_label"] for p in order["items"]}, {"250 g", "500 g"})
        self.assertEqual({(p["product_id"],p["pack_size"]) for p in order["items"]}, {(first["id"],"250 g"),(second["id"],"500 g")})


if __name__ == "__main__": unittest.main()
