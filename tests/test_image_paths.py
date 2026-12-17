import unittest

from app.schemas import ProductWrite


class VarietyArtworkPathTests(unittest.TestCase):
    def test_bundled_variety_artwork_is_accepted(self):
        for value in ("/varieties/honey/tulsi-honey.webp", "/varieties/cold-pressed-oils/gingelly-sesame-oil.webp"):
            self.assertEqual(ProductWrite.safe_image(value), value)

    def test_other_variety_paths_are_rejected(self):
        for value in ("/varieties/../secret.webp", "/varieties/Honey/x.webp", "/varieties/honey/x.png", "/varieties/x.webp"):
            with self.assertRaises(ValueError):
                ProductWrite.safe_image(value)


if __name__ == "__main__":
    unittest.main()
