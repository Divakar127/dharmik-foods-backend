"""Add or remove SAMPLE product families (Horse gram x12, Honey x7) through the running API.

Usage, from backend/ with the API running on port 8000:
    .venv/Scripts/python.exe scripts/sample_families.py seed
    .venv/Scripts/python.exe scripts/sample_families.py remove
    .venv/Scripts/python.exe scripts/sample_families.py more      # add honey-soaked, eggs, heritage rice, millets, oils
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


# ---------------------------------------------------------------------------
# Five more sample families, each showing a different storefront display mode.
# Variety tuple: (name, group, preparation, swatch, level 1, level 2, taste notes, best for, {pack: price})
MORE = [
    dict(family=dict(slug="honey-soaked", name="Honey-soaked delights", local_name="Thenil ooriya · தேனில் ஊறிய", lens="tiles", image_url="/families/honey-soaked.webp", image_alt="A jar of honey beside almonds",
                     introduction="Fruits, nuts and spices slowly steeped in raw honey. Each jar balances the honey’s sweetness with the character of what is soaked in it.",
                     category="Groceries", featured=True, sort_order=3, status="published", facets=["brand", "preparation", "best_for"],
                     display=dict(title="Every jar, side by side", uses_title="How will you enjoy it?", spectrum_scale="primary",
                                  primary=dict(label="Sweetness", low="Less sweet", high="Very sweet"), secondary=dict(label="Tang", low="Mellow", high="Sharp"))),
         varieties=[
             ("Olives in Honey", "Fruits", "Whole", "#6b7a3a", 3, 4, "Briny green olives mellowed in raw honey.", "Cheese boards, salads", {"200 g": 260, "400 g": 480}),
             ("Amla in Honey", "Fruits", "Whole", "#9fae5a", 3, 5, "Tart gooseberries softened in honey.", "Morning spoonful, chutneys", {"200 g": 220, "400 g": 400}),
             ("Figs in Honey", "Fruits", "Whole", "#7a4b3a", 5, 1, "Soft dried figs, rich and jammy.", "Desserts, breakfast", {"200 g": 320, "400 g": 590}),
             ("Dates in Honey", "Fruits", "Seedless", "#5a3420", 5, 1, "Seedless dates steeped in honey.", "Snacking, desserts", {"200 g": 240, "400 g": 440}),
             ("Dry Fruit Mix in Honey", "Nuts", "Mixed", "#a8743a", 4, 2, "Almonds, cashews and raisins in honey.", "Breakfast, gifting", {"200 g": 340, "400 g": 640}),
             ("Garlic in Honey", "Spices", "Whole cloves", "#e8dcc0", 2, 3, "Peeled garlic cloves, slowly steeped in honey.", "Cooking, dressings", {"200 g": 210, "400 g": 390}),
             ("Ginger in Honey", "Spices", "Sliced", "#d9b25c", 3, 3, "Sliced ginger with a warm bite.", "Tea, lemon water", {"200 g": 200, "400 g": 370}),
         ]),
    dict(family=dict(slug="eggs", name="Eggs", local_name="Muttai · முட்டை", lens="table", image_url="/families/eggs.webp", image_alt="Chicken and quail eggs in a wicker basket",
                     introduction="From tiny speckled quail eggs to large duck eggs. Compare size and yolk richness, then choose the eggs that suit your kitchen.",
                     category="Eggs & dried fish", featured=True, sort_order=4, status="published", facets=["brand", "preparation", "best_for"],
                     display=dict(title="Compare every egg", uses_title="What are you cooking?",
                                  primary=dict(label="Egg size", low="Small", high="Large"), secondary=dict(label="Yolk richness", low="Light", high="Rich"))),
         varieties=[
             ("Quail Eggs", "Other birds", "Fresh", "#c9b99a", 1, 4, "Tiny speckled eggs with a rich yolk for their size.", "Snacks, salads, kids", {"12 eggs": 90, "24 eggs": 170}),
             ("Country Chicken Eggs", "Chicken", "Fresh", "#d8b48a", 2, 5, "Smaller naattu kozhi eggs with deep-coloured yolks.", "Breakfast, kids", {"6 eggs": 84, "12 eggs": 160}),
             ("Kadaknath Eggs", "Chicken", "Fresh", "#b9a58c", 2, 4, "Light-brown eggs from the black-feathered Kadaknath breed.", "Breakfast", {"6 eggs": 150}),
             ("Free-range Eggs", "Chicken", "Fresh", "#e3c9a3", 3, 4, "Eggs from hens raised with outdoor access.", "Breakfast, baking", {"6 eggs": 72, "12 eggs": 138}),
             ("Brown Eggs", "Chicken", "Fresh", "#b07a52", 4, 3, "Everyday brown-shell eggs.", "Breakfast, baking", {"6 eggs": 48, "12 eggs": 92, "30 eggs": 220}),
             ("White Eggs", "Chicken", "Fresh", "#f2efe8", 4, 2, "Classic white-shell farm eggs.", "Baking, everyday cooking", {"12 eggs": 78, "30 eggs": 185}),
             ("Duck Eggs", "Other birds", "Fresh", "#cfd8cf", 5, 5, "Large eggs with a rich, creamy yolk.", "Baking, curries", {"6 eggs": 120}),
         ]),
    dict(family=dict(slug="heritage-rice", name="Heritage rice", local_name="Paarambariya arisi · பாரம்பரிய அரிசி", lens="spectrum", image_url="/campaigns/tradition.webp", image_alt="Traditional grains",
                     introduction="Traditional Tamil Nadu rice varieties, from fine white grains to deep red and black rice. Each has its own aroma, texture and place in the kitchen.",
                     category="Groceries", featured=True, sort_order=5, status="published", facets=["brand", "preparation", "best_for"],
                     display=dict(title="From white to black", uses_title="What are you cooking?", spectrum_scale="primary",
                                  primary=dict(label="Grain colour", low="White", high="Black"), secondary=dict(label="Cooking time", low="Quick", high="Long"))),
         varieties=[
             ("Thooyamalli Rice", "White rice", "Unpolished", "#f1ead8", 1, 2, "Fine white grains with a light, flowery aroma.", "Everyday meals, pongal", {"1 kg": 140, "5 kg": 650}),
             ("Seeraga Samba Rice", "White rice", "Unpolished", "#e9dfc4", 1, 2, "Tiny, fragrant grains for biryani.", "Biryani", {"1 kg": 170, "5 kg": 800}),
             ("Kichili Samba Rice", "White rice", "Unpolished", "#e0d2b0", 2, 3, "Soft everyday rice with a mild taste.", "Everyday meals, idli", {"1 kg": 120, "5 kg": 560}),
             ("Poongar Rice", "Red rice", "Unpolished", "#c99a7a", 3, 3, "Reddish grain, traditionally cooked as kanji.", "Kanji, everyday meals", {"1 kg": 150, "5 kg": 700}),
             ("Mappillai Samba Rice", "Red rice", "Unpolished", "#9a3d2e", 4, 5, "Robust red rice, best soaked before cooking.", "Kanji, porridge", {"1 kg": 160, "5 kg": 750}),
             ("Kattuyanam Rice", "Red rice", "Unpolished", "#7a2e2a", 4, 5, "Deep red grain with a nutty bite.", "Kanji, idli", {"1 kg": 175, "5 kg": 820}),
             ("Karuppu Kavuni Rice", "Black rice", "Unpolished", "#2b1d26", 5, 5, "Black rice that turns purple when cooked.", "Desserts, kheer", {"1 kg": 220, "5 kg": 1050}),
         ]),
    dict(family=dict(slug="millets", name="Millets", local_name="Siruthaniyam · சிறுதானியம்", lens="plot", image_url="/campaigns/millets.webp", image_alt="Millet grains",
                     introduction="Small and major millets for rice-style meals, upma, kanji and baking. Compare how long each takes to cook and how it feels on the plate.",
                     category="Groceries", featured=True, sort_order=6, status="published", facets=["brand", "preparation", "best_for"],
                     display=dict(title="Find your millet", uses_title="What are you cooking?",
                                  primary=dict(label="Cooking time", low="Quick", high="Long"), secondary=dict(label="Texture", low="Soft", high="Firm"))),
         varieties=[
             ("Little Millet (Samai)", "Small millets", "Unpolished", "#e8d9a8", 2, 2, "Closest to rice; cooks soft and fluffy.", "Rice substitute, pongal", {"500 g": 85, "1 kg": 160}),
             ("Foxtail Millet (Thinai)", "Small millets", "Unpolished", "#e5c76b", 2, 3, "Golden grains with a light, nutty taste.", "Upma, khichdi", {"500 g": 80, "1 kg": 150}),
             ("Kodo Millet (Varagu)", "Small millets", "Unpolished", "#b8955e", 3, 4, "Firmer grains that hold their shape.", "Rice substitute, biryani", {"500 g": 90, "1 kg": 170}),
             ("Barnyard Millet (Kuthiraivali)", "Small millets", "Unpolished", "#efe6cf", 1, 2, "The quickest to cook; soft and light.", "Breakfast, upma", {"500 g": 95, "1 kg": 180}),
             ("Browntop Millet", "Small millets", "Unpolished", "#c4a373", 4, 4, "Earthy grains; soak before cooking.", "Kanji, rice substitute", {"500 g": 120, "1 kg": 230}),
             ("Pearl Millet (Kambu)", "Major millets", "Whole", "#8e8a7a", 4, 5, "Bold grain for kanji and rotis.", "Kanji, roti", {"500 g": 55, "1 kg": 100}),
             ("Finger Millet (Ragi)", "Major millets", "Whole", "#8a4a3a", 3, 3, "Tiny red-brown grains, often ground for kali.", "Kali, porridge, baking", {"500 g": 60, "1 kg": 110}),
         ]),
    dict(family=dict(slug="cold-pressed-oils", name="Cold-pressed oils", local_name="Chekku ennai · செக்கு எண்ணெய்", lens="use", image_url="/food/photos/coconut.webp", image_alt="Coconut and cold-pressed oil",
                     introduction="Oils pressed slowly from seeds and nuts. Choose by what you are cooking, from everyday tempering to pickles and finishing.",
                     category="Oils & ghee", featured=True, sort_order=7, status="published", facets=["brand", "preparation", "best_for"],
                     display=dict(title="What are you cooking?", uses_title="What are you cooking?", show_uses=True,
                                  primary=dict(label="Aroma", low="Subtle", high="Intense"), secondary=dict(label="Flavour", low="Mild", high="Strong"))),
         varieties=[
             ("Groundnut Oil", "Seed oils", "Cold-pressed", "#d9b44a", 3, 3, "Nutty, for everyday frying and tempering.", "Frying, everyday cooking", {"500 ml": 180, "1 l": 340}),
             ("Gingelly (Sesame) Oil", "Seed oils", "Cold-pressed", "#b98a2c", 4, 4, "Warm sesame aroma for Tamil kitchens.", "Tempering, pickles", {"500 ml": 240, "1 l": 460}),
             ("Black Sesame Oil", "Seed oils", "Cold-pressed", "#5f4518", 5, 4, "Deeper, roasted sesame flavour.", "Dressings, finishing", {"500 ml": 290}),
             ("Mustard Oil", "Seed oils", "Cold-pressed", "#c8a12c", 5, 5, "Pungent and bold.", "Pickles, marinades", {"500 ml": 170, "1 l": 320}),
             ("Sunflower Oil", "Seed oils", "Cold-pressed", "#e9cf73", 1, 1, "Neutral and light.", "Baking, everyday cooking", {"500 ml": 160, "1 l": 300}),
             ("Coconut Oil", "Nut & fruit oils", "Cold-pressed", "#f4efe0", 2, 2, "Light and clean, for Kerala-style dishes.", "Frying, sweets", {"500 ml": 210, "1 l": 400}),
         ]),
]


def allergens_for(slug, name):
    """Declare the allergens these sample products would really carry; never claim none for nuts, sesame, mustard, peanuts or egg."""
    lower = name.lower()
    if slug == "eggs": return "Contains egg."
    if "dry fruit" in lower: return "Contains tree nuts (almonds, cashews)."
    if "sesame" in lower or "gingelly" in lower: return "Contains sesame."
    if "mustard" in lower: return "Contains mustard."
    if "groundnut" in lower: return "Contains peanuts (groundnut)."
    if "coconut" in lower: return "Contains coconut."
    return "None declared. Packed in a facility that may handle nuts and sesame."


def seed_more():
    """Create the five extra sample families (skipping any that already exist) and add their IDs to the record."""
    created = json.loads(RECORD.read_text()) if RECORD.exists() else {"families": [], "products": []}
    existing = {family["slug"] for family in call("GET", "/api/v1/warehouse/families")["items"]}
    added = 0
    try:
        for entry in MORE:
            family = entry["family"]
            if family["slug"] in existing:
                print("skip existing family", family["slug"]); continue
            call("POST", "/api/v1/warehouse/families", {**family, "version": 0})
            created["families"].append(family["slug"])
            for name, group, prep, swatch, level1, level2, notes, best, packs in entry["varieties"]:
                for pack, price in packs.items():
                    item = product(name, price, pack, family_slug=family["slug"], variety_name=name, preparation=prep, taste_notes=notes,
                                   best_for=best, variety_group=group, swatch=swatch, flavour_level=level1, effort_level=level2)
                    item["category"] = family["category"]
                    item["allergens"] = allergens_for(family["slug"], name)
                    if family["slug"] == "eggs":
                        item["storage"] = "Refrigerate and use by the date on the pack."
                    created["products"].append(call("POST", "/api/v1/warehouse/products", item)["id"]); added += 1
    finally:
        RECORD.parent.mkdir(parents=True, exist_ok=True)
        RECORD.write_text(json.dumps(created, indent=2))
    print(f"Added {added} sample SKUs. Record: {RECORD}")


def reimage():
    """Apply this script's family photos to the existing sample families (keeps everything else)."""
    wanted = {entry["family"]["slug"]: entry["family"] for entry in MORE}
    for live in call("GET", "/api/v1/warehouse/families")["items"]:
        family = wanted.get(live["slug"])
        if not family or (live.get("image_url") == family["image_url"] and live.get("image_alt") == family["image_alt"]):
            continue
        body = {key: live.get(key) for key in ("slug", "name", "introduction", "category", "featured", "sort_order", "status", "local_name", "lens", "display", "facets", "version")}
        call("PUT", f"/api/v1/warehouse/families/{live['slug']}", {**body, "image_url": family["image_url"], "image_alt": family["image_alt"]})
        print("new image for", live["slug"], "->", family["image_url"])


COMMANDS = {"seed": lambda: seed(), "more": lambda: seed_more(), "remove": lambda: remove(), "restyle": lambda: restyle(), "reimage": lambda: reimage()}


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
