"""Family discovery is derived from published SKU data, never from pack counts."""
import unittest
from urllib.parse import urlencode
from tests import test_catalog as fixture

class FamilyTests(unittest.TestCase):
    setUpClass=classmethod(fixture.CatalogTests.setUpClass.__func__)
    tearDownClass=classmethod(fixture.CatalogTests.tearDownClass.__func__)
    start=classmethod(fixture.CatalogTests.start.__func__)
    call=fixture.CatalogTests.call
    product=fixture.CatalogTests.product

    def family(self,slug,**changes):
        body=dict(slug=slug,name="QA range",introduction="A real range introduction maintained by warehouse.",category="Groceries",status="published",facets=["brand","origin","preparation"],**changes)
        status,result=self.call("/warehouse/families","POST",body,True)
        self.assertEqual(status,201,result)
        return result

    def sku(self,family,variety,brand,size,**changes):
        body={**self.product(),"sku":"","category":"Groceries","family_slug":family,"variety_name":variety,"brand":brand,"pack_size":size,"stock":5,"status":"published","preparation":"Whole","price":"100.00",**changes}
        status,result=self.call("/warehouse/products","POST",body,True)
        self.assertEqual(status,201,result)
        return result

    def test_varieties_are_not_multiplied_by_brands_and_packs(self):
        self.family("qa-honey")
        created=[self.sku("qa-honey",variety,brand,size) for variety in ("Variety A","Variety B") for brand in ("Brand A","Brand B") for size in ("250 g","500 g","1 kg")]
        status,detail=self.call("/families/qa-honey")
        self.assertEqual(status,200)
        self.assertEqual((detail["variety_count"],detail["brand_count"],detail["pack_size_count"],detail["sku_count"]),(2,2,3,12))
        self.assertEqual(detail["available_variety_count"],2)
        self.assertEqual(len({item["variant_group"] for item in created}),4)
        _,page=self.call("/products?family=qa-honey&page_size=100")
        self.assertEqual(page["total"],4)
        self.assertTrue(all(len(item["variants"])==3 for item in page["items"]))
        self.assertTrue(all(option["family_slug"]=="qa-honey" for item in page["items"] for option in item["variants"]))
        _,filtered=self.call("/products?"+urlencode({"family":"qa-honey","brand":"brand a","preparation":"Whole","page_size":1}))
        self.assertEqual(filtered["total"],2)
        self.assertEqual(len(filtered["items"]),1)
        self.assertEqual(filtered["items"][0]["brand"],"Brand A")

    def test_draft_products_and_empty_families_do_not_inflate_public_counts(self):
        self.family("qa-empty")
        self.sku("qa-empty","Hidden variety","Private brand","250 g",status="draft",image_url="/food/photos/almonds.webp")
        _,directory=self.call("/families")
        self.assertNotIn("qa-empty",[family["slug"] for family in directory["items"]])
        self.assertEqual(self.call("/families/qa-empty")[1]["variety_count"],0)
        product=self.sku("qa-empty","Visible variety","Public brand","500 g",stock=0,image_url="/food/photos/millet.webp")
        _,family=self.call("/families/qa-empty")
        self.assertEqual(family["variety_count"],1)
        self.assertEqual(family["available_variety_count"],0)
        self.assertEqual(family["facet_options"]["brand"],["Public brand"])
        self.assertEqual(product["available"],False)
        self.assertEqual(family["image_url"],"/food/photos/millet.webp")
        _,staff=self.call("/warehouse/families",staff=True)
        self.assertEqual(next(row for row in staff["items"] if row["slug"]=="qa-empty")["image_url"],"")

    def test_family_writes_require_staff_and_detect_conflicts(self):
        self.assertIn(self.call("/warehouse/families")[0],(401,403))
        family=self.family("qa-version")
        self.assertEqual(self.call("/warehouse/families","POST",family,True)[0],409)
        body={**family,"name":"Updated family"}
        self.assertEqual(self.call("/warehouse/families/qa-version","PUT",body,True)[0],200)
        self.assertEqual(self.call("/warehouse/families/qa-version","PUT",body,True)[0],409)
        self.assertEqual(self.call("/warehouse/families/qa-version","PUT",{**body,"version":2,"category":"Fruits"},True)[0],409)
        self.assertEqual(self.call("/warehouse/families/qa-version","PUT",{**body,"version":2,"status":"draft"},True)[0],200)
        self.assertEqual(self.call("/families/qa-version")[0],404)

    def test_product_binding_category_and_duplicate_packs(self):
        self.family("qa-validation")
        first=self.sku("qa-validation","One variety","One brand","250 g")
        body={**self.product(),"sku":"","family_slug":"qa-validation","variety_name":"One variety","brand":"One brand","pack_size":"250 g","category":"Groceries"}
        self.assertEqual(self.call("/warehouse/products","POST",body,True)[0],409)
        self.assertEqual(self.call("/warehouse/products","POST",{**body,"pack_size":"250g"},True)[0],409)
        self.assertEqual(self.call("/warehouse/products","POST",{**body,"family_slug":"not-created"},True)[0],404)
        self.assertEqual(self.call("/warehouse/products","POST",{**body,"variety_name":""},True)[0],422)
        self.assertEqual(self.call("/warehouse/products","POST",{**body,"category":"Fruits"},True)[0],422)
        second=self.sku("qa-validation","Other variety","One brand","250 g")
        self.assertNotEqual(first["sku"],second["sku"])
        self.assertNotEqual(first["variant_group"],second["variant_group"])

    def test_more_than_twenty_four_skus_can_form_a_single_family(self):
        self.family("qa-deep-range")
        for number in range(12):
            for size in ("250 g","500 g","1 kg"):
                self.sku("qa-deep-range",f"Variety {number}","Brand",size)
        _,family=self.call("/families/qa-deep-range")
        self.assertEqual(family["variety_count"],12)
        self.assertEqual(family["sku_count"],36)
        _,page=self.call("/products?family=qa-deep-range&page_size=100")
        self.assertEqual(page["total"],12)
        self.assertTrue(all(len(product["variants"])==3 for product in page["items"]))
