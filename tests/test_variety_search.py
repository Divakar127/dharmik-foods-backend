"""Discovery links find the same ingredient across names used by local shoppers."""
import unittest
from app.search import rank

class VarietySearchTests(unittest.TestCase):
    def test_horse_gram_discovery_accepts_local_names_and_common_spelling(self):
        products=[dict(id=1,name="Native Kollu",sku="DF-GRC-111111",ingredients="கொள்ளு",variant_label="Whole"),dict(id=2,name="Honey",sku="DF-GRC-222222",ingredients="Honey")]
        for query in ("horse gram","horsegram","hoursegram","kollu","கொள்ளு"):
            self.assertEqual(rank(query,products)[0]["id"],1)

    def test_honey_discovery_finds_tamil_labels(self):
        products=[dict(id=1,name="தேன்",sku="DF-GRC-111111",ingredients="தேன்")]
        self.assertEqual(rank("honey",products)[0]["id"],1)
        self.assertEqual(rank("thaen",products)[0]["id"],1)

    def test_sku_matching_stays_exact_and_separate_from_variety_synonyms(self):
        products=[dict(id=1,name="Honey",sku="DF-GRC-111111",ingredients="Honey"),dict(id=2,name="Kollu",sku="DF-GRC-222222",ingredients="Horse gram")]
        self.assertEqual([p["id"] for p in rank("df grc 222222",products)],[2])
        self.assertEqual(rank("DF-GRC-999999",products),[])

class RelevanceTests(unittest.TestCase):
    def test_name_matches_rank_above_ingredient_mentions(self):
        products=[dict(id=1,name="Kollu Podi",sku="DF-GRC-000001",ingredients="Horse gram, rice, chilli"),dict(id=2,name="Seeraga Samba Rice",sku="DF-GRC-000002",ingredients="Rice")]
        self.assertEqual([p["id"] for p in rank("rice",products)],[2,1])

    def test_typo_tolerance_only_when_nothing_matches(self):
        products=[dict(id=1,name="Seeraga Samba Rice",sku="DF-GRC-000001"),dict(id=2,name="Split Kollu Dal",sku="DF-GRC-000002",best_for="sambar, rasam"),dict(id=3,name="Little Millet",sku="DF-GRC-000003",search_aliases=["samai"])]
        self.assertEqual([p["id"] for p in rank("samba",products)],[1])
        self.assertEqual([p["id"] for p in rank("sambar",products)],[2])
        self.assertEqual(rank("seeraga sambha",products)[0]["id"],1)  # Misspelt: the fallback still finds it.
