"""Family reads and writes against disposable MongoDB collections."""
import unittest
from tests import test_taxonomy_mongo as fixture

class MongoFamilyTests(unittest.TestCase):
    setUpClass=classmethod(fixture.MongoTaxonomyTests.setUpClass.__func__)
    tearDownClass=classmethod(fixture.MongoTaxonomyTests.tearDownClass.__func__)
    def create(self,category,**changes):
        body=dict(name="QA family product",description="Isolated family regression product.",price="100",category=category,collection="Everyday nourishment",pack_size="1 pack",ingredients="Grain",allergens="See label",storage="Dry",origin="India",stock=5,status="published")
        body.update(changes)
        response=self.api.post("/api/v1/warehouse/products",json=body,headers=self.staff)
        self.assertEqual(response.status_code,201,response.text)
        return response.json()

    def test_family_counts_filters_and_optimistic_writes(self):
        body=dict(slug="qa-family",name="QA range",introduction="A configured range with multiple varieties and packs.",category="Groceries",status="published",featured=True,facets=["brand","origin","preparation"])
        response=self.api.post("/api/v1/warehouse/families",json=body,headers=self.staff)
        self.assertEqual(response.status_code,201,response.text)
        config=response.json()
        for variety in ("Type A","Type B"):
            for brand in ("Brand A","Brand B"):
                for size in ("250 g","500 g","1 kg"):
                    self.create("Groceries",family_slug="qa-family",variety_name=variety,brand=brand,preparation="Whole",pack_size=size)
        detail=self.api.get("/api/v1/families/qa-family").json()
        self.assertEqual((detail["variety_count"],detail["sku_count"],detail["brand_count"],detail["pack_size_count"]),(2,12,2,3))
        self.assertEqual(detail["available_variety_count"],2)
        page=self.api.get("/api/v1/products",params={"family":"qa-family","brand":"brand a","preparation":"whole","page_size":1}).json()
        self.assertEqual(page["total"],2)
        self.assertEqual(len(page["items"]),1)
        self.assertEqual(len(page["items"][0]["variants"]),3)
        self.assertTrue(all(p["brand"]=="Brand A" for p in page["items"][0]["variants"]))
        import secrets
        records=list(self.db.collection("products").find({"family_slug":"qa-family","variety_name":"Type A"}))
        a=next(p for p in records if p["brand"]=="Brand A" and p["pack_size"]=="250 g")
        b=next(p for p in records if p["brand"]=="Brand B" and p["pack_size"]=="500 g")
        headers={"X-Cart-Token":secrets.token_urlsafe(32)}
        one=self.api.put("/api/v1/cart/items",headers=headers,json={"product_id":a["_id"],"quantity":1,"version":0}).json()
        cart=self.api.put("/api/v1/cart/items",headers=headers,json={"product_id":b["_id"],"quantity":1,"version":one["version"]})
        self.assertEqual(cart.status_code,200,cart.text)
        self.assertEqual({p["product_id"] for p in cart.json()["items"]},{a["_id"],b["_id"]})
        self.assertEqual(cart.json()["total"],"200.00")
        response=self.api.post("/api/v1/warehouse/products",json=dict(name="Duplicate",description="Duplicate pack regression test",price="100",category="Groceries",collection="Everyday nourishment",pack_size="0.25 kg",ingredients="Grain",allergens="None",storage="Dry",origin="India",family_slug="qa-family",variety_name="Type A",brand="Brand A"),headers=self.staff)
        self.assertEqual(response.status_code,409,response.text)
        self.assertEqual(self.api.put("/api/v1/warehouse/families/qa-family",json={**config,"name":"Updated"},headers=self.staff).status_code,200)
        self.assertEqual(self.api.put("/api/v1/warehouse/families/qa-family",json=config,headers=self.staff).status_code,409)
        self.assertEqual(self.api.get("/api/v1/warehouse/families").status_code,401)
