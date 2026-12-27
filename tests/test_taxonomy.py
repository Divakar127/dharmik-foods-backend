"""Department filtering, legacy catalog compatibility and new product boundaries."""
import unittest
from urllib.parse import urlencode
from tests import test_catalog as catalog_fixture


class TaxonomyTests(unittest.TestCase):
    setUpClass = classmethod(catalog_fixture.CatalogTests.setUpClass.__func__)
    tearDownClass = classmethod(catalog_fixture.CatalogTests.tearDownClass.__func__)
    start = classmethod(catalog_fixture.CatalogTests.start.__func__)
    call = catalog_fixture.CatalogTests.call
    product = catalog_fixture.CatalogTests.product

    def test_department_directory_matches_supplied_range(self):
        status, options = self.call("/catalog/options")
        self.assertEqual(status, 200)
        self.assertEqual([group["name"] for group in options["departments"]], ["Food", "Non-food"])
        self.assertEqual([len(group["categories"]) for group in options["departments"]], [20, 8])
        self.assertEqual(len(options["categories"]), 28)
        for name in ("Fruits", "Vegetables", "Sugar", "Ayurvedic", "Nursery", "Pet care"):
            self.assertIn(name, options["categories"])

    def test_every_category_can_receive_a_product_and_stable_sku(self):
        from app.taxonomy import DEPARTMENTS, CODES
        for group in DEPARTMENTS:
            for category in group["categories"]:
                body = {**self.product(), "sku": "", "category": category["name"], "name": "QA " + category["name"], "collection": "General essentials" if group["name"] == "Non-food" else "Everyday nourishment"}
                status, created = self.call("/warehouse/products", "POST", body, True)
                self.assertEqual(status, 201, (category["name"], created))
                self.assertTrue(created["sku"].startswith("DF-" + CODES[category["name"]] + "-"))
                updated = {**body, "sku": created["sku"], "version": created["version"], "status": "published"}
                self.assertEqual(self.call(f"/warehouse/products/{created['id']}", "PUT", updated, True)[0], 200)
                status, page = self.call("/products?" + urlencode({"department": group["name"], "category": category["name"]}))
                self.assertEqual(status, 200)
                self.assertIn(created["id"], [item["id"] for item in page["items"]])

    def test_legacy_categories_are_readable_and_old_links_work(self):
        for old, new in (("Grains & millets", "Groceries"), ("Nuts & seeds", "Dry fruits, nuts & seeds"), ("Drinks & infusions", "Beverages")):
            _, legacy = self.call("/products?" + urlencode({"category": old, "page_size": 100}))
            _, current = self.call("/products?" + urlencode({"category": new, "page_size": 100}))
            self.assertEqual([p["id"] for p in legacy["items"]], [p["id"] for p in current["items"]])
            self.assertTrue(all(p["category"] == new for p in legacy["items"]))

    def test_department_filter_intersects_category_and_preserves_prices(self):
        _, food = self.call("/products?department=Food&page_size=100")
        _, nonfood = self.call("/products?department=Non-food&page_size=100")
        self.assertFalse({p["id"] for p in food["items"]} & {p["id"] for p in nonfood["items"]})
        self.assertEqual(self.call("/products?department=Food&category=Nursery")[1]["total"], 0)
        self.assertEqual(self.call("/products?department=Unknown")[0], 422)

    def test_nonfood_rejects_dietary_claims(self):
        body = {**self.product(), "sku": "", "category": "Beauty care", "collection": "General essentials"}
        for changes in ({"collection": "High in fibre, low in sugar"}, {"collection": "Diabetes-Friendly Picks"}, {"sugar_smart": True}, {"protein_g": "2"}, {"glycemic_index": 30, "glycemic_source": "https://example.com/evidence"}):
            self.assertEqual(self.call("/warehouse/products", "POST", {**body, **changes}, True)[0], 422)

    def test_shopping_departments_filter_before_pagination_and_keep_legacy_skus(self):
        from app.taxonomy import SHOPPING_DEPARTMENTS, CATEGORIES, canonical_category
        groups = {group["id"]: group for group in SHOPPING_DEPARTMENTS}
        assigned = [category for group in groups.values() for category in group["categories"]]
        self.assertEqual(set(assigned), set(CATEGORIES))
        self.assertEqual(len(assigned), len(set(assigned)))
        _, options = self.call("/catalog/options")
        self.assertEqual(options["shopping_departments"], SHOPPING_DEPARTMENTS)
        for aisle, group in groups.items():
            status, result = self.call("/products?" + urlencode({"aisle":aisle,"page_size":100}))
            self.assertEqual(status, 200)
            self.assertTrue(all(canonical_category(p["category"]) in group["categories"] for p in result["items"]))
        _, all_pantry = self.call("/products?aisle=pantry&page_size=100&sort=price-asc")
        self.assertGreater(all_pantry["total"], 0)
        _, first = self.call("/products?aisle=pantry&page_size=1&sort=price-asc")
        self.assertEqual(first["total"], all_pantry["total"])
        self.assertEqual(first["items"][0]["sku"], all_pantry["items"][0]["sku"])
        self.assertEqual(self.call("/products?aisle=pantry&category=Beauty%20care")[1]["total"], 0)
        self.assertEqual(self.call("/products?aisle=unknown")[0], 422)
        _, legacy = self.call("/products?aisle=pantry&category=Grains%20%26%20millets&page_size=100")
        self.assertTrue(all(p["category"] == "Groceries" for p in legacy["items"]))
        _, beauty = self.call("/products?aisle=beauty&collection=Diabetes-Friendly%20Picks")
        self.assertEqual(beauty["total"], 0)
