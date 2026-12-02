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
