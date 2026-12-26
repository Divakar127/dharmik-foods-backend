"""Agents must not create a product that is already sold under a similar name. Uses disposable QA Mongo collections."""
import asyncio
import unittest

from tests import test_remote_mcp as remote
from tests.test_remote_mcp import error_text, live, payload


def item(ident, name, pack="500 ml", brand="Dharmik", **more):
    return {"id": ident, "name": name, "family_slug": "", "variety_name": "", "brand": brand, "pack_size": pack, "price": "210", "stock": 4,
            "status": "published", "variant_group": "", "ingredients": "Oil", "allergens": "None", "origin": "India", **more}


class MatchTests(unittest.TestCase):
    """No database needed."""
    def hits(self, new, *existing):
        from app import duplicates
        return [(m["product_id"], m["same_pack"], m["certain"]) for m in duplicates.find(new, items=list(existing))]

    def test_same_item_under_other_names(self):
        coconut = item(1, "Coconut Oil")
        for name in ("Cold Pressed Coconut Oil", "coconut oils", "Dharmik Wood-Pressed Coconut Oil 500ml", "Cocunut oil", "Premium coconut oil"):
            with self.subTest(name):
                self.assertEqual(self.hits(item(0, name), coconut), [(1, True, False)])
        self.assertEqual(self.hits(item(0, "coconut OIL", "0.5 Litre"), coconut), [(1, True, True)])
        self.assertEqual(self.hits(item(0, "Coconut Oil", "250 ml", brand=""), coconut), [(1, False, False)])
        self.assertEqual(self.hits(item(0, "Til oil"), item(2, "Gingelly (Sesame) Oil")), [(2, True, False)])
        self.assertEqual(self.hits(item(0, "Wholegrain ragi", "500 g", ""), item(3, "Finger Millet (Ragi)", "0.5 kg")), [(3, True, False)])

    def test_different_items_are_left_alone(self):
        coconut = item(1, "Coconut Oil")
        for other in (item(0, "Virgin Coconut Oil"), item(0, "Refined Coconut Oil"), item(0, "Coconut Oil", brand="Parachute"), item(0, "Coconut chips"), item(0, "Mustard Oil")):
            with self.subTest(other["name"]):
                self.assertEqual(self.hits(other, coconut), [])
        self.assertEqual(self.hits(item(0, "Black Sesame Oil"), item(2, "Gingelly (Sesame) Oil")), [])
        self.assertEqual(self.hits(item(0, "Ragi Flour"), item(3, "Finger Millet (Ragi)")), [])
        self.assertEqual(self.hits(item(0, "Brown Eggs"), item(4, "White Eggs")), [])


class AgentTests(unittest.IsolatedAsyncioTestCase):
    setUpClass, cleanup = remote.RemoteMCPTests.__dict__["setUpClass"], remote.RemoteMCPTests.__dict__["cleanup"]
    staff, new_client, connect = remote.RemoteMCPTests.staff, remote.RemoteMCPTests.new_client, remote.RemoteMCPTests.connect

    def oil(self, name="Coconut Oil", pack="500 ml", **more):
        return {"name": name, "description": "Coconut oil for the duplicate product regression test.", "price": "210", "category": "Oils & ghee",
                "collection": "Everyday nourishment", "pack_size": pack, "ingredients": "Coconut", "allergens": "None", "storage": "Cool and dry",
                "origin": "Tamil Nadu", "brand": "Dharmik", "variety_name": "Coconut Oil", "family_slug": "qa-oils", "stock": 5, **more}

    @live
    async def test_agent_has_to_ask_first(self):
        status, family = await self.staff("POST", "families", {"slug": "qa-oils", "name": "QA oils", "introduction": "Oils for the duplicate regression test.",
                                                               "category": "Oils & ghee", "lens": "none", "status": "published", "version": 0})
        self.assertIn(status, (200, 201), family)
        status, first = await self.staff("POST", "products", self.oil(status="published"))
        self.assertEqual(status, 201, first)
        count = lambda: self.db.collection("products").count_documents({})
        _, key = await self.new_client(["catalog:read", "products:write", "pricing:write"])
        async with self.connect(key["key"]) as session:
            create = lambda body, choice=None: session.call_tool("create_product", {"product": body, **({"existing_product_decision": choice} if choice else {})})
            choice = lambda decision, *ids: {"decision": decision, "existing_product_ids": list(ids), "user_answer": "Yes, add it like that"}

            placed = payload(await session.call_tool("suggest_placement", {"name": "Cold pressed coconut oil"}))
            self.assertEqual([m["product_id"] for m in placed["already_in_catalogue"]], [first["id"]])

            # The real case: another name and size. Refused until the user has been asked.
            new = self.oil("Cold Pressed Coconut Oil", "250 ml")
            draft = payload(await session.call_tool("check_product_draft", {"product": new}))
            self.assertFalse(draft["ready"])
            refused = error_text(await create(new))
            self.assertIn(f"#{first['id']} Coconut Oil, Dharmik, 500 ml", refused)
            self.assertIn("ask which they want", refused)
            self.assertIn("not been shown", error_text(await create(new, choice("new_pack", 999))))
            self.assertIn("use the same name 'Coconut Oil'", error_text(await create(new, choice("new_pack", first["id"]))))
            self.assertEqual(count(), 1)

            # As a new pack it joins the existing product, and differing facts are pointed out.
            made = await create(self.oil(pack="250 ml", ingredients="Coconut copra"), choice("new_pack", first["id"]))
            self.assertFalse(made.is_error, error_text(made))
            small = payload(made)
            self.assertEqual(small["variant_group"], first["variant_group"])
            self.assertTrue(any("ingredients differs" in w for w in small["review_warnings"]), small["review_warnings"])

            # The same product and size can never be saved twice, whatever the agent claims.
            for decision in (None, choice("separate_product", first["id"], small["id"]), choice("new_pack", first["id"], small["id"])):
                self.assertIn("Duplicate", error_text(await create(self.oil(pack="0.5 L"), decision)))

            # A deliberately separate product stays a draft until a person publishes it in the warehouse.
            apart = await create(self.oil("Wood pressed coconut oil", brand="", variety_name="", family_slug="", status="published", image_url="https://a.example/x.png"),
                                 choice("separate_product", first["id"], small["id"]))
            self.assertFalse(apart.is_error, error_text(apart))
            apart = payload(apart)
            self.assertEqual(apart["status"], "draft")
            edit = {**self.oil("Wood pressed coconut oil", brand="", variety_name="", family_slug="", image_url="https://a.example/x.png"), "sku": apart["sku"], "version": 1}
            self.assertIn("Duplicate", error_text(await session.call_tool("update_product", {"product_id": apart["id"], "product": {**edit, "status": "published"}})))
            fine = await session.call_tool("update_product", {"product_id": apart["id"], "product": {**edit, "price": "215"}})
            self.assertFalse(fine.is_error, error_text(fine))
            fine = await session.call_tool("update_price", {"product_id": first["id"], "version": 1, "price": "220"})
            self.assertFalse(fine.is_error, error_text(fine))

            # Two agents saving the same new product at the same moment: only one gets through.
            before = count()
            results = await asyncio.gather(*(create(self.oil("Mustard Oil", variety_name="Mustard Oil")) for _ in range(4)))
            self.assertEqual(sorted(r.is_error for r in results), [False, True, True, True], [error_text(r)[:200] for r in results])
            self.assertEqual(count(), before + 1)
        log = self.db.collection("api_activity").find_one({"tool": "create_product", "ok": True, "target": {"$regex": "new_pack beside"}})
        self.assertIn("Yes, add it like that", log["target"])

        # The warehouse is told about it too, but not about sizes that already belong together.
        status, found = await self.staff("POST", "product-matches", self.oil("Pure coconut oil", brand="", variety_name="", family_slug=""))
        self.assertEqual((status, {m["product_id"] for m in found["items"]}), (200, {first["id"], small["id"], apart["id"]}))
        status, found = await self.staff("POST", "product-matches", self.oil(pack="1 l"))
        self.assertEqual({m["product_id"] for m in found["items"]}, {apart["id"]})


if __name__ == "__main__":
    unittest.main()
