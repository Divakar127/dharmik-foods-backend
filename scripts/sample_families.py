"""Add or remove SAMPLE product families (Horse gram x12, Honey x7) through the running API.

Usage, from backend/ with the API running on port 8000:
    .venv/Scripts/python.exe scripts/sample_families.py seed
    .venv/Scripts/python.exe scripts/sample_families.py remove
    .venv/Scripts/python.exe scripts/sample_families.py restyle   # re-apply the display settings below

Every created product ID is recorded in storage/sample-families.json, and `remove` deletes only those
records and sets the two sample families back to draft. Prices and descriptions are placeholders: review
before treating any of it as real catalogue data. The warehouse key is read from backend/.env, never printed.
"""
import json, sys, urllib.error, urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.core.config import settings  # noqa: E402

BASE = "http://127.0.0.1:8000"
RECORD = Path(__file__).resolve().parents[1] / "storage" / "sample-families.json"


def call(method, path, body=None):
    request = urllib.request.Request(BASE + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json", "X-Warehouse-Key": settings.warehouse_api_key})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read() or b"null")
    except urllib.error.HTTPError as error:
        raise SystemExit(f"{method} {path} failed: {error.code} {error.read().decode()[:300]}") from None


FAMILIES = [
    dict(slug="horse-gram", name="Horse gram", local_name="Kollu · கொள்ளு", lens="map", image_url="/varieties/horse-gram-960.webp", image_alt="Horse gram grains",
         introduction="A hardy dryland pulse that Tamil kitchens have cooked for generations. Three grains, four forms and four ready-to-cook mixes, so you can pick the one that fits the dish and the time you have.",
         category="Groceries", featured=True, sort_order=1, status="published", facets=["brand", "preparation", "best_for"],
         display=dict(title="The range at a glance", subtitle="Three grains, four forms and four ready-to-cook mixes.", map_rows="variety_group", map_columns="preparation", uses_title="What are you cooking?",
                      primary=dict(label="Flavour", low="Mild", high="Robust"), secondary=dict(label="Cooking effort", low="Quick", high="Plan ahead"))),
    dict(slug="honey", name="Honey", local_name="Then · தேன்", lens="spectrum", image_url="/varieties/honey-960.webp", image_alt="Honey in a glass jar",
         introduction="Single-flower and wild honeys, from light and floral to dark and bold. Taste changes with the flowers the bees visit, so each jar has its own character.",
         category="Groceries", featured=True, sort_order=2, status="published", facets=["brand", "origin", "preparation"],
         display=dict(title="From light & floral to dark & bold", spectrum_scale="primary", uses_title="How will you enjoy it?",
                      primary=dict(label="Taste", low="Light & floral", high="Dark & bold"), secondary=dict(label="Thickness", low="Runny", high="Thick"))),
]

# name, group, preparation, swatch, flavour 1-5, effort 1-5, taste notes, best for, packs
KOLLU = [
    ("Native Black Kollu", "Whole grains", "Whole", "#2f2a26", 5, 5, "Deepest, earthiest flavour. The traditional rasam grain.", "Rasam, sundal", ["250 g", "500 g", "1 kg"]),
    ("Brown Kollu", "Whole grains", "Whole", "#7a5236", 3, 4, "The everyday horse gram. Nutty and balanced.", "Rasam, sundal, breakfast", ["500 g", "1 kg"]),
    ("Hill Red Kollu", "Whole grains", "Whole", "#9a4a32", 3, 4, "Smaller grain with a sweeter finish.", "Sundal, salads", ["250 g", "500 g"]),
    ("Organic Brown Kollu", "Whole grains", "Whole", "#86603f", 3, 4, "Certified organic brown horse gram.", "Rasam, breakfast", ["500 g"]),
    ("Sprouted Brown Kollu", "Prepared forms", "Sprouted", "#a8865a", 2, 2, "Sprouted, then dried. Softer, and cooks in about half the time.", "Salads, light meals, kids", ["250 g", "500 g", "1 kg"]),
    ("Sprouted Red Kollu", "Prepared forms", "Sprouted", "#b0705a", 2, 2, "Sweeter sprouts for salads and sundal.", "Salads, kids", ["250 g"]),
    ("Split Kollu Dal", "Prepared forms", "Split", "#b98b55", 3, 2, "No soaking. Use like any dal in sambar or kootu.", "Dal & sambar, light meals", ["500 g", "1 kg"]),
    ("Kollu Flour", "Prepared forms", "Flour", "#c9ad86", 2, 1, "Stone-ground. For adai, roti and kanji.", "Breakfast, kids", ["500 g"]),
    ("Kollu Rasam Mix", "Ready to cook", "Mix", "#a3532f", 4, 1, "Roasted and spiced. Boil with tamarind water.", "Rasam", ["100 g", "200 g"]),
    ("Kollu Podi", "Ready to cook", "Powder", "#8a5a35", 4, 1, "Roasted with chilli and garlic. Mix with rice or idli.", "Breakfast", ["100 g", "200 g"]),
    ("Kollu Kanji Mix", "Ready to cook", "Mix", "#bfa27a", 2, 1, "Morning porridge, blended with millets.", "Breakfast, light meals, kids", ["250 g", "500 g"]),
    ("Kollu Soup Mix", "Ready to cook", "Mix", "#9b6a3e", 4, 1, "Peppery soup for cold evenings.", "Rasam, light meals", ["100 g"]),
]
KOLLU_PRICES = {"100 g": 60, "200 g": 110, "250 g": 90, "500 g": 170, "1 kg": 320}

# name, swatch, flavour 1-5, taste notes, best for
HONEY = [
    ("Litchi Honey", "#f3d27a", 1, "Light, fruity and delicate.", "Tea, lemon water"),
    ("Tulsi Honey", "#e9b955", 2, "Gently herbal with a clean finish.", "Tea, kids"),
    ("Multiflora Honey", "#dba140", 3, "The everyday honey. Rounded and sweet.", "Breakfast, baking"),
    ("Moringa Honey", "#c9862e", 3, "Warm and slightly malty.", "Breakfast, tea"),
    ("Coffee Blossom Honey", "#a9661f", 4, "Caramel notes with a hint of coffee.", "Baking, desserts"),
    ("Jamun Honey", "#7a3e16", 4, "Dark, tangy and slightly astringent.", "Tea, lemon water"),
    ("Wild Forest Honey", "#5a2c10", 5, "Bold, smoky and complex.", "Desserts, baking"),
]


def product(name, price, pack, **extra):
    return dict(name=name, description=f"Sample product for the {extra['family_slug'].replace('-', ' ')} range. {extra['taste_notes']}", price=str(price),
                category="Groceries", collection="Everyday nourishment", pack_size=pack, ingredients=name, allergens="None declared",
                storage="Store in a cool, dry place away from sunlight.", origin="Tamil Nadu", stock=40, status="published", brand="Dharmik", **extra)


def seed():
    if RECORD.exists():
        raise SystemExit(f"Sample data already recorded in {RECORD}. Run `remove` first.")
    existing = {family["slug"] for family in call("GET", "/api/v1/warehouse/families")["items"]}
    for family in FAMILIES:
        if family["slug"] in existing:
            raise SystemExit(f"Family '{family['slug']}' already exists; not overwriting it.")
    created = {"families": [], "products": []}
    RECORD.parent.mkdir(parents=True, exist_ok=True)
    try:
        for family in FAMILIES:
            call("POST", "/api/v1/warehouse/families", {**family, "version": 0})
            created["families"].append(family["slug"])
        for index, (name, group, prep, swatch, flavour, effort, notes, best, packs) in enumerate(KOLLU):
            for pack in packs:
                item = product(name, KOLLU_PRICES[pack] + index * 5, pack, family_slug="horse-gram", variety_name=name, preparation=prep, taste_notes=notes,
                               best_for=best, variety_group=group, swatch=swatch, flavour_level=flavour, effort_level=effort)
                if "Organic" in name:
                    item["brand"] = "Partner farm"
                created["products"].append(call("POST", "/api/v1/warehouse/products", item)["id"])
        for index, (name, swatch, flavour, notes, best) in enumerate(HONEY):
            for pack, price in (("250 g", 180 + index * 20), ("500 g", 340 + index * 35)):
                item = product(name, price, pack, family_slug="honey", variety_name=name, preparation="Raw" if flavour > 2 else "Filtered", taste_notes=notes,
                               best_for=best, swatch=swatch, flavour_level=flavour)
                item["origin"] = "Nilgiris" if flavour > 3 else "Tamil Nadu"
                created["products"].append(call("POST", "/api/v1/warehouse/products", item)["id"])
    finally:
        RECORD.write_text(json.dumps(created, indent=2))
    print(f"Seeded {len(created['families'])} families and {len(created['products'])} pack SKUs. IDs recorded in {RECORD}.")


def remove():
    if not RECORD.exists():
        raise SystemExit("No sample record found; nothing to remove.")
    created = json.loads(RECORD.read_text())
    removed = 0
    for product_id in created["products"]:
        try:
            current = call("GET", f"/api/v1/warehouse/products/{product_id}")
        except SystemExit:
            continue
        call("DELETE", f"/api/v1/warehouse/products/{product_id}?version={current['version']}")
        removed += 1
    families = {family["slug"]: family for family in call("GET", "/api/v1/warehouse/families")["items"]}
    for slug in created["families"]:
        family = families.get(slug)
        if family:
            body = {key: family.get(key) for key in ("slug", "name", "introduction", "image_url", "image_alt", "category", "featured", "sort_order", "local_name", "lens", "display", "facets", "version")}
            call("PUT", f"/api/v1/warehouse/families/{slug}", {**body, "status": "draft"})
    RECORD.unlink()
    print(f"Removed {removed} sample SKUs and set {len(created['families'])} families to draft.")


COMMANDS = {"seed": lambda: seed(), "remove": lambda: remove(), "restyle": lambda: restyle()}


def restyle():
    """Apply this script's display settings to the existing sample families (keeps everything else)."""
    current = {family["slug"]: family for family in call("GET", "/api/v1/warehouse/families")["items"]}
    for family in FAMILIES:
        live = current.get(family["slug"])
        if not live:
            continue
        body = {key: live.get(key) for key in ("slug", "name", "introduction", "image_url", "image_alt", "category", "featured", "sort_order", "status", "local_name", "facets", "version")}
        call("PUT", f"/api/v1/warehouse/families/{family['slug']}", {**body, "lens": family["lens"], "display": family["display"]})
        print("restyled", family["slug"])


if __name__ == "__main__":
    COMMANDS.get(sys.argv[1] if len(sys.argv) > 1 else "", lambda: sys.exit(__doc__))()
