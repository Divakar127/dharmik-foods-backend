"""Offer validation and real MongoDB warehouse-to-checkout regressions."""
import unittest
from pydantic import ValidationError
from app.schemas import ProductWrite
from app.data import seed_products
from app.merchandising import fields
from tests import test_commerce as commerce_tests


class OfferValidationTests(unittest.TestCase):
    def test_original_price_and_discount_are_truthful(self):
        seed = {**next(seed_products()), "price": "150.00", "compare_at_price": "200.00"}
        product = ProductWrite.model_validate(seed).model_dump(mode="json")
        self.assertEqual(fields(product)["discount_percent"], 25)
        for invalid in ("149.99", "150.00", "0", "-10", "NaN"):
            with self.assertRaises(ValidationError):
                ProductWrite.model_validate({**seed, "compare_at_price": invalid})
        with self.assertRaises(ValidationError):
            ProductWrite.model_validate({**seed, "badge_text": "x" * 33})
        with self.assertRaises(ValidationError):
            ProductWrite.model_validate({**seed, "badge_tone": "arbitrary"})

    def test_legacy_products_need_no_migration_or_fake_offer(self):
        defaults = fields(next(seed_products()))
        self.assertIsNone(defaults["compare_at_price"])
        self.assertEqual(defaults["discount_percent"], 0)
        self.assertEqual(defaults["badge_text"], "")
        self.assertFalse(defaults["force_sold_out"])


class WarehouseOfferTests(unittest.TestCase):
    call = commerce_tests.CommerceTests.call
    login = commerce_tests.CommerceTests.login
    add = commerce_tests.CommerceTests.add
    setUp = commerce_tests.CommerceTests.setUp

    @classmethod
    def setUpClass(cls):
        commerce_tests.CommerceTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        commerce_tests.CommerceTests.tearDownClass.__func__(cls)

    def body(self):
        return {key: self.product[key] for key in ProductWrite.model_fields if key in self.product}

    def update(self, changes):
        response = self.call(f"warehouse/products/{self.product['id']}", "PUT",
            {**self.body(), **changes, "version": self.product["version"]}, {"X-Warehouse-Key": self.settings.warehouse_api_key})
        self.assertEqual(response.status_code, 200, response.text)
        self.product = response.json()
        return self.product

    def test_warehouse_offers_reach_public_cards_and_actual_cart_price(self):
        self.update({"price": "150.00", "compare_at_price": "200.00", "badge_text": "Best seller", "badge_tone": "green", "show_discount": True, "show_stock": False, "low_stock_threshold": 5})
        public = self.call(f"products/{self.product['id']}").json()
        self.assertEqual(public["compare_at_price"], "200.00")
        self.assertEqual(public["discount_percent"], 25)
        self.assertEqual(public["badge_text"], "Best seller")
        self.assertFalse(public["show_stock"])
        cart = self.add(quantity=2)
        self.assertEqual(cart["subtotal"], "300.00")
        self.assertEqual(cart["items"][0]["unit_price"], "150.00")
        # A higher original price must never become the charged price.
        self.update({"compare_at_price": None, "badge_text": "", "show_discount": False})
        self.assertEqual(self.product["discount_percent"], 0)

    def test_sold_out_override_keeps_stock_but_blocks_cart_and_in_stock_filter(self):
        self.update({"force_sold_out": True})
        self.assertEqual(self.product["stock"], 8)
        self.assertFalse(self.product["available"])
        result = self.call("products?in_stock=true&page_size=100").json()
        self.assertNotIn(self.product["id"], [p["id"] for p in result["items"]])
        cart = self.call("cart", headers=self.guest).json()
        response = self.call("cart/items", "PUT", {"product_id": self.product["id"], "quantity": 1, "version": cart["version"]}, self.guest)
        self.assertEqual(response.status_code, 409)
        self.update({"force_sold_out": False})
        self.assertTrue(self.product["available"])

    def test_mongo_price_boundaries_and_combined_search(self):
        price = self.product["price"]
        result = self.call(f"products?min_price={price}&max_price={price}&in_stock=true&page_size=100").json()
        self.assertIn(self.product["id"], [p["id"] for p in result["items"]])
        from decimal import Decimal
        self.assertTrue(all(Decimal(p["price"]) == Decimal(price) for p in result["items"]))
        excluded = self.call(f"products?min_price={Decimal(price) + Decimal('0.01')}&q={self.product['sku']}").json()
        self.assertNotIn(self.product["id"], [p["id"] for p in excluded["items"]])
        self.assertEqual(self.call("products?min_price=250&max_price=100").status_code, 422)

    def test_warehouse_protection_validation_and_stale_version(self):
        path = f"warehouse/products/{self.product['id']}"
        body = {**self.body(), "version": self.product["version"], "compare_at_price": "0.01"}
        staff = {"X-Warehouse-Key": self.settings.warehouse_api_key}
        self.assertEqual(self.call(path, "PUT", body, self.guest).status_code, 401)
        self.assertEqual(self.call(path, "PUT", body, staff).status_code, 422)
        old = {**self.body(), "version": self.product["version"]}
        self.update({"badge_text": "New arrival"})
        self.assertEqual(self.call(path, "PUT", old, staff).status_code, 409)
