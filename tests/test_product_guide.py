"""Catalog-aware product tools on the partner MCP: guide, family profile, placement, draft review and enforced saves.

A real MCP client drives the workflow an agent follows, against disposable QA Mongo collections.
"""
import unittest

import test_remote_mcp as base
from test_remote_mcp import error_text, live, payload


class ProductGuideTests(base.RemoteMCPTests):
    # The inherited remote MCP tests already run in their own module.
    test_requires_a_valid_key_and_advertises_metadata = None
    test_scoped_writes_are_versioned_audited_and_published = None
    test_pricing_validation_and_shopper_view = None
    test_revoked_keys_suspended_clients_and_rate_limits = None
    test_staff_client_management_never_returns_key_hashes = None

    async def honey_family(self):
        status, family = await self.staff("POST", "families", {
            "slug": "qa-honey", "name": "QA Honey", "introduction": "Single-origin honeys from light and floral to dark and bold.",
            "category": "Groceries", "status": "published", "lens": "spectrum", "facets": ["brand", "origin"],
            "display": {"primary": {"label": "Taste", "low": "Light", "high": "Bold"},
                        "secondary": {"label": "Thickness", "low": "Runny", "high": "Thick"}}})
        self.assertEqual(status, 201, family)
        for variety, level, swatch, uses in (("Wildflower", 2, "#f1d27c", "Tea, Breakfast"), ("Jamun", 5, "#5a2c10", "baking; Desserts")):
            status, made = await self.staff("POST", "products", self.draft(
                name=f"QA {variety} honey", variety_name=variety, flavour_level=level, swatch=swatch, best_for=uses,
                variety_group="Raw", stock=5, status="published", image_url="https://example.com/honey.webp"))
            self.assertEqual(status, 201, made)

    def draft(self, **changes):
        return {"name": "QA Kashmiri saffron honey", "description": "Raw honey infused with Kashmiri saffron. " * 4, "price": "450",
                "category": "Groceries", "collection": "Mindful sugar", "pack_size": "250 g", "family_slug": "qa-honey",
                "variety_name": "Kashmiri saffron", "brand": "QA Farms", "ingredients": "Honey, saffron", "allergens": "None",
                "storage": "Cool and dry", "origin": "Kashmir", "status": "draft", **changes}

    @live
    async def test_agent_workflow_classifies_profiles_reviews_and_enforces(self):
        await self.honey_family()
        client, key = await self.new_client(["catalog:read", "products:write"])
        async with self.connect(key["key"]) as session:
            tools = {tool.name for tool in (await session.list_tools()).tools}
            self.assertTrue({"catalog_guide", "get_family_profile", "suggest_placement", "check_product_draft"} <= tools)
            prompts = {prompt.name for prompt in (await session.list_prompts()).prompts}
            self.assertIn("add_product", prompts)
            prompt = await session.get_prompt("add_product", {"product": "saffron honey"})
            self.assertIn("catalog_guide", prompt.messages[0].content.text)

            guide = payload(await session.call_tool("catalog_guide", {}))
            groceries = next(c for d in guide["departments"] for c in d["categories"] if c["name"] == "Groceries")
            self.assertEqual(groceries["sku_code"], "GRC")
            self.assertIn("qa-honey", [f["slug"] for f in groceries["families"]])
            self.assertIn("spectrum", guide["lenses"])
            self.assertIn("allergens", guide["must_ask_user"])

            profile = payload(await session.call_tool("get_family_profile", {"slug": "qa-honey"}))
            self.assertEqual(profile["lens"]["mode"], "spectrum")
            self.assertEqual(profile["scales"]["flavour_level"], "Taste: 1-2 = Light, 3 = Medium, 4-5 = Bold")
            self.assertEqual(profile["a_new_variety_should_set"]["required"], ["flavour_level"])
            self.assertEqual(profile["vocabulary_in_use"]["best_for"], ["Baking", "Breakfast", "Desserts", "Tea"])
            self.assertEqual(sorted(v["variety_name"] for v in profile["varieties"]), ["Jamun", "Wildflower"])

            placed = payload(await session.call_tool("suggest_placement", {"name": "Saffron honey", "details": "raw honey"}))
            self.assertEqual(placed["families"][0]["slug"], "qa-honey")
            self.assertEqual(placed["categories"][0]["category"], "Groceries")
            nothing = payload(await session.call_tool("suggest_placement", {"name": "Zqxv widget"}))
            self.assertEqual(nothing["match"], "none")

            review = payload(await session.call_tool("check_product_draft", {"product": self.draft(status="published")}))
            self.assertFalse(review["ready"])
            self.assertTrue(any("needs flavour_level" in e and "Taste (Light → Bold)" in e for e in review["errors"]), review["errors"])
            self.assertTrue(any("No image" in e for e in review["errors"]))
            self.assertEqual(review["placement"]["aisle"], "Groceries & cooking")
            wrong = payload(await session.call_tool("check_product_draft", {"product": self.draft(category="Spices")}))
            self.assertTrue(any("use that category" in e for e in wrong["errors"]))
            invalid = payload(await session.call_tool("check_product_draft", {"product": {"name": "x"}}))
            self.assertFalse(invalid["ready"])
            self.assertTrue(invalid["ask_user"])

            refused = await session.call_tool("create_product", {"product": self.draft(status="published")})
            self.assertTrue(refused.is_error)
            self.assertIn("Not saved", error_text(refused))
            duplicate = await session.call_tool("create_product", {"product": self.draft(variety_name="Wildflower")})
            self.assertTrue(duplicate.is_error)
            self.assertIn("Duplicate", error_text(duplicate))

            made = await session.call_tool("create_product", {"product": self.draft(flavour_level=3, variety_group="Infused")})
            self.assertFalse(made.is_error, error_text(made))
            product = payload(made)
            self.assertEqual(product["status"], "draft")
            self.assertTrue(product["sku"].startswith("DF-GRC-"))
            self.assertTrue(any("variety_group 'Infused' is new" in w for w in product["review_warnings"]), product["review_warnings"])

            # Edits are reviewed too, excluding the product itself from the duplicate check.
            current = payload(await session.call_tool("get_catalog_product", {"product_id": product["id"]}))
            edit = {k: current[k] for k in [*self.draft(), "sku"] if k in current} | {"flavour_level": 4, "variety_group": "Infused", "version": current["version"]}
            edited = await session.call_tool("update_product", {"product_id": product["id"], "product": edit})
            self.assertFalse(edited.is_error, error_text(edited))

        reader, read_key = await self.new_client([])
        async with self.connect(read_key["key"]) as session:
            denied = await session.call_tool("catalog_guide", {})
            self.assertTrue(denied.is_error)


if __name__ == "__main__":
    unittest.main()
