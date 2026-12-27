"""Food/non-food taxonomy and non-destructive compatibility for the original catalog."""
import json
from pathlib import Path

DATA = json.loads(Path(__file__).with_name("catalog_taxonomy.json").read_text(encoding="utf-8"))
DEPARTMENTS = DATA["departments"]
CATEGORIES = tuple(category["name"] for group in DEPARTMENTS for category in group["categories"])
LEGACY_ALIASES = DATA["legacy_aliases"]
CODES = {category["name"]: category["code"] for group in DEPARTMENTS for category in group["categories"]}
CODES.update({"Grains & millets": "GRM", "Nuts & seeds": "NTS", "Pantry essentials": "PNY", "Drinks & infusions": "DRK", "Pottery": "POT"})
SKU_PATTERN = rf"^(?:DF-(?:{'|'.join(sorted(set(CODES.values())))})-[0-9]{{6,}})?$"


def canonical_category(value):
    return LEGACY_ALIASES.get(value, value)


def department_for(category):
    category = canonical_category(category)
    return next((group["name"] for group in DEPARTMENTS if any(c["name"] == category for c in group["categories"])), "")


def category_values(category):
    name = canonical_category(category)
    return [name, *(old for old, new in LEGACY_ALIASES.items() if new == name)]


def department_values(department):
    return [name for name in (*CATEGORIES, *LEGACY_ALIASES) if department_for(name) == department]


def public_category_fields(item):
    result = {**item, "category": canonical_category(item["category"])}
    if department_for(item["category"]) == "Non-food":
        result["collection"] = "General essentials"
    return result


# Shopper-facing groups are independent of internal food/non-food validation.
SHOPPING_DEPARTMENTS = DATA["shopping_departments"]

def aisle_values(aisle):
    categories = next((group["categories"] for group in SHOPPING_DEPARTMENTS if group["id"] == aisle), [])
    return [value for category in categories for value in category_values(category)]


# The shelf that compares fibre and sugar. Its earlier names still work in links and connected apps.
FIBRE_SHELF = "High in fibre, low in sugar"
FIBRE_SHELF_WAS = ("Sugar Smart Pantry", "Diabetes-Friendly Picks")
# The name is a nutrition claim. FSSAI allows it from 6 g of fibre and up to 5 g of sugar in 100 g.
MIN_FIBRE_G, MAX_SUGAR_G = 6, 5

def collection_name(value):
    return FIBRE_SHELF if value in FIBRE_SHELF_WAS else value

def fits_fibre_shelf(product):
    return float(product.get("fibre_g") or 0) >= MIN_FIBRE_G and float(product.get("sugar_g") or 0) <= MAX_SUGAR_G
