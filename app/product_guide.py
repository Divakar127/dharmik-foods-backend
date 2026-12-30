"""Catalog knowledge for AI agents adding or editing products through the partner MCP.

Agents get the catalog's structure (departments, categories, aisles, collections,
families and their display lenses), a profile of each family's varieties and
vocabulary, ranked placement suggestions for a new product, and a review of a
product draft: blocking errors, quality warnings, and the facts they must ask a
person for instead of inventing. create_product and update_product run the same
review, so a partner's agent cannot skip it.
"""
import re
from collections import Counter

from fastapi import HTTPException
from pydantic import ValidationError

from app import duplicates
from app import families as family_store
from app import mongo_repository as db
from app.schemas import ProductWrite
from app.taxonomy import CODES, DEPARTMENTS, FIBRE_SHELF, LEGACY_ALIASES, SHOPPING_DEPARTMENTS, canonical_category, department_for, fits_fibre_shelf

COLLECTIONS = {
    "Everyday nourishment": "Wholesome staples for daily meals: grains, flours, pulses, oils, spices. The default for most food.",
    "Balanced eating": "Foods chosen for a balanced diet: high-fibre, protein-rich or minimally processed options.",
    "Mindful sugar": "Sweeteners and sweet foods with less refined sugar (jaggery, honey, palm sugar, low-sugar treats).",
    "Hydration": "Drinks and infusions: teas, health drinks, juices, water-based beverages.",
    FIBRE_SHELF: "Only for foods whose label shows at least 6 g of fibre and at most 5 g of sugar in 100 g. Others are kept off the "
                 "public shelf. sugar_smart=true lists a food here and leaves its own collection unchanged. Never describe it as a food for a disease.",
    "General essentials": "Required for every non-food product (care, home, kitchen vessels, pooja, nursery). Not allowed for food.",
}

LENSES = {
    "spectrum": {"shows": "A bar from the scale's low end to its high end (e.g. Taste: Light → Bold), varieties placed by level.",
                 "needs": "The spectrum scale's level (flavour_level for primary, effort_level for secondary) on 2+ varieties; a swatch colour per variety looks best."},
    "map": {"shows": "A grid: rows and columns are two product fields (e.g. variety group × preparation).",
            "needs": "2+ distinct values in both grid fields (display.map_rows and display.map_columns)."},
    "table": {"shows": "A comparison table of every variety: levels, taste notes, uses and price.",
              "needs": "2+ varieties. Taste notes, best for and levels make it useful."},
    "plot": {"shows": "A 2-D chart: primary scale across, secondary scale up.",
             "needs": "Both flavour_level and effort_level on 3+ varieties."},
    "tiles": {"shows": "Colour tiles, one per variety, ordered by the spectrum scale.",
              "needs": "A swatch colour (#RRGGBB) on 2+ varieties."},
    "tabs": {"shows": "One tab per variety group (e.g. Whole / Split / Flour).",
             "needs": "variety_group with 2+ distinct values."},
    "use": {"shows": "Use-case chips (e.g. Breakfast, Baking) that filter varieties.",
            "needs": "best_for on varieties with 2+ distinct uses, written as a comma-separated list."},
    "auto": {"shows": "Spectrum if 3+ varieties have the primary level, else map if ready, else use chips.",
             "needs": "Set the primary level and the map fields so the best lens can be chosen."},
    "none": {"shows": "No comparison; just the variety list.", "needs": "Nothing."},
}

AXIS_FIELD = {"variety_group": "variety_group", "preparation": "preparation", "brand": "brand", "origin": "origin", "taste_notes": "taste_notes"}

FIELDS = {
    "name": "Shopper-facing name, e.g. 'Organic Kashmiri Saffron Honey'. For family products, the family and variety are shown separately, so keep it specific.",
    "description": "10-3000 characters of honest, specific copy: what it is, taste/texture, how to use it, what makes it different. Write it yourself from facts you have; never invent certifications, health claims or awards.",
    "good_points": "Up to 6 highlights shown with icons beside the price and in 'Good to know', e.g. {icon: 'protein', title: 'High protein', detail: '21 g in every 100 g.'}. "
        "title is 2-40 characters, detail is optional (200). Only facts from the label or the user; words about treating or preventing an illness are refused. "
        "Do not repeat what the store already adds by itself: protein, fibre and low sugar from the nutrition values, and words in the description such as sprouted, cold pressed or ready to eat.",
    "avoid_points": "Up to 6 warnings shown with icons in 'Be careful': who should avoid it and what not to do, e.g. {icon: 'baby', title: 'Not for newborns', detail: 'Do not give to babies below 12 months.'}. "
        "Ask the user or copy the pack; never guess. The store already adds declared allergens, traces, high sugar and 'babies below 12 months' from allergens, description and nutrition.",
    "auto_good_points": "true (default) lets the store add good points from the label. false shows only good_points. Warnings from the label always show.",
    "how_to_use": "How to prepare, serve or eat it, up to 1000 characters. Shown as its own row, so keep it out of the description. Empty: the store picks such sentences out of the description.",
    "price / compare_at_price": "Selling price in INR. compare_at_price (optional) must be higher; it shows a discount. Ask the user; never guess.",
    "category": "One category from catalog_guide. It decides the department, the shopper aisle and the SKU code. Family products must use the family's category.",
    "collection": "See collections. Non-food must use 'General essentials'.",
    "pack_size": "e.g. '500 g', '1 kg', '250 ml', '6 pcs'. Use g/kg/ml/l so price-per-kg comparison works.",
    "family_slug": "Set when the product is a variety of an existing family (see get_family_profile). Leave empty for standalone products.",
    "variety_name": "Required with a family: the variety, without brand or pack size (e.g. 'Kashmiri saffron', 'Kodo millet').",
    "brand": "The producer's brand. One family can hold the same variety from several brands.",
    "variety_group / preparation / taste_notes / best_for / swatch / flavour_level / effort_level":
        "Family-only fields that drive the family's lens. Reuse the family's existing vocabulary (get_family_profile) unless the product is genuinely new. "
        "Levels are 1-5 on the family's own scales (1-2 = low end, 3 = medium, 4-5 = high end); 0 means not set. best_for is a comma-separated list of uses.",
    "ingredients / allergens / storage / origin": "Required facts from the pack or supplier. Ask the user; never guess allergens. Use 'None' only when confirmed.",
    "nutrition (protein_g, fibre_g, sugar_g, carbohydrate_g, nutrition_basis)": "Food only, per the stated basis (default per 100 g). From the label; ask if unknown and leave at 0/null.",
    "sugar_smart / glycemic_index / glycemic_source": "sugar_smart=true also lists a food in 'High in fibre, low in sugar'; it needs label values of at least 6 g fibre and at most 5 g sugar per 100 g. A GI value needs a product-specific HTTPS source.",
    "stock / location / best_before": "Inventory. Ask the user for opening stock and best-before; location defaults to A-01.",
    "image_url / gallery_images / image_credit / image_source": "Upload the image first (upload_image in ChatGPT, otherwise create_image_upload, or import_image_from_url for a link) and use the url it returns: it never expires. Do not use chat or file links directly, they stop working. The picture must honestly show this product and pack, and you must have the right to use it. Without an image, keep the product a draft.",
    "search_aliases": "Up to 30 alternative names shoppers type: local-language names (e.g. 'kollu' for horse gram), spellings, common terms.",
    "status": "Create as 'draft' unless the user explicitly asks to publish. Published products appear on the live store at once.",
    "sku": "Leave empty; the server assigns DF-<category code>-<number>.",
}

MUST_ASK = ["price", "stock", "ingredients", "allergens", "origin", "pack_size", "best_before",
            "nutrition values (if the user has the label)", "any health or nutrition claim", "who should avoid it (avoid_points)"]


def _uses(value):
    return [part.strip() for part in re.split(r"[,/;]", value or "") if part.strip()]


def guide(include_drafts=True):
    """The catalog's structure and rules, for an agent to understand before placing products."""
    configs = family_store.configs()
    counts = Counter(p.get("family_slug") for p in db.collection("products").find({"family_slug": {"$nin": ["", None]}}, {"family_slug": 1}))
    by_category: dict[str, list] = {}
    for config in configs:
        if config["status"] != "published" and not include_drafts:
            continue
        by_category.setdefault(canonical_category(config["category"]), []).append(
            {"slug": config["slug"], "name": config["name"], "lens": config.get("lens", "auto"), "status": config["status"],
             "skus": counts.get(config["slug"], 0)})
    aisles = {category: group["name"] for group in SHOPPING_DEPARTMENTS for category in group["categories"]}
    return {
        "how_the_catalog_works": [
            "Department (Food or Non-food) → Category (decides SKU code and shopper aisle) → Product.",
            "Shopper aisles group categories on the storefront menu; they are derived from the category.",
            "A product family is a range of varieties of one thing (e.g. Honey: Wildflower, Kashmiri saffron...). "
            "Each variety can come from several brands, each in several pack sizes; every pack is its own product (SKU).",
            "Each family has a lens: how the storefront compares its varieties. The lens reads specific product fields, "
            "so a family product must fill the fields its family's lens uses (see get_family_profile).",
            "Collections are cross-cutting shelves (food only, except General essentials for non-food).",
        ],
        "workflow": [
            "1. catalog_guide (this) once per session.",
            "2. suggest_placement with the new product's name and what you know; if already_in_catalogue lists anything, ask your user what to do before going on; then review the candidate categories and families.",
            "3. If a family fits, get_family_profile for it and match its vocabulary and scales.",
            "4. Ask the user for facts you must not invent (see must_ask_user); draft the descriptive fields yourself.",
            "5. check_product_draft; fix errors, resolve warnings, ask the listed questions.",
            "6. Show the user the final product and its placement; create_product as a draft unless they ask to publish.",
            "Later changes: edit_products with only the changed fields.",
        ],
        "departments": [{"name": group["name"], "description": group.get("description", ""),
                         "categories": [{"name": c["name"], "sku_code": c["code"], "aisle": aisles.get(c["name"], ""),
                                         "families": by_category.get(c["name"], [])} for c in group["categories"]]}
                        for group in DEPARTMENTS],
        "legacy_category_names": LEGACY_ALIASES,
        "collections": COLLECTIONS,
        "lenses": LENSES,
        "fields": FIELDS,
        "must_ask_user": MUST_ASK,
    }


def family_profile(slug):
    """One family: its lens and scales in product-field terms, its varieties and the vocabulary already in use."""
    config = family_store.get_config(slug)
    display = family_store.FamilyDisplay(**(config.get("display") or {})).model_dump()
    items = list(db.collection("products").find({"family_slug": slug}, {
        "_id": 1, "name": 1, "variety_name": 1, "brand": 1, "pack_size": 1, "price": 1, "status": 1, "stock": 1, "variety_group": 1,
        "preparation": 1, "taste_notes": 1, "best_for": 1, "origin": 1, "swatch": 1, "flavour_level": 1, "effort_level": 1}))
    varieties: dict[str, dict] = {}
    for p in items:
        entry = varieties.setdefault((p.get("variety_name") or "").casefold(), {
            "variety_name": p.get("variety_name", ""), "variety_group": p.get("variety_group", ""), "swatch": p.get("swatch", ""),
            "flavour_level": p.get("flavour_level", 0), "effort_level": p.get("effort_level", 0), "preparation": p.get("preparation", ""),
            "taste_notes": p.get("taste_notes", ""), "best_for": p.get("best_for", ""), "packs": []})
        entry["packs"].append({"product_id": p["_id"], "brand": p.get("brand", ""), "pack_size": p.get("pack_size", ""),
                               "price": str(p.get("price", "")), "status": p.get("status"), "stock": p.get("stock", 0)})
    def vocabulary(field):
        return sorted({p[field] for p in items if p.get(field)}, key=str.casefold)
    lens = config.get("lens", "auto")
    primary, secondary = display["primary"], display["secondary"]
    scale = lambda s: f"{s['label']}: 1-2 = {s['low']}, 3 = Medium, 4-5 = {s['high']}"
    needs = lens_needs(lens, display, config.get("facets", []))
    return {
        "family": {key: config.get(key) for key in ("slug", "name", "local_name", "introduction", "category", "status", "version", "facets")},
        "department": department_for(config["category"]),
        "lens": {"mode": lens, **LENSES.get(lens, {}), "resolved_now": _resolved(lens, display, items)},
        "scales": {"flavour_level": scale(primary), "effort_level": scale(secondary),
                   "spectrum_uses": "flavour_level" if display["spectrum_scale"] == "primary" else "effort_level"},
        "grid": {"rows": display["map_rows"], "columns": display["map_columns"]},
        "a_new_variety_should_set": needs,
        "vocabulary_in_use": {"variety_group": vocabulary("variety_group"), "preparation": vocabulary("preparation"),
                              "brand": vocabulary("brand"), "origin": vocabulary("origin"), "pack_size": vocabulary("pack_size"),
                              "best_for": sorted({u.casefold(): u[0].upper() + u[1:] for p in items for u in _uses(p.get("best_for"))}.values(), key=str.casefold)},
        "varieties": list(varieties.values())[:80],
        "rules": ["category must be the family's category: " + canonical_category(config["category"]),
                  "variety_name is required and must not contain the brand or pack size",
                  "same variety + brand in another pack size = another product with the same variety_name and brand",
                  "reuse an existing variety's group, swatch and levels when adding a new brand or pack of that variety"],
    }


def lens_needs(lens, display, facets):
    """Product fields a new variety must (required) or should (recommended) set for this family to show it well."""
    level = "flavour_level" if display["spectrum_scale"] == "primary" else "effort_level"
    required = {
        "spectrum": [level], "plot": ["flavour_level", "effort_level"], "tiles": ["swatch"], "tabs": ["variety_group"], "use": ["best_for"],
        "map": [AXIS_FIELD[display["map_rows"]], AXIS_FIELD[display["map_columns"]]],
        "auto": ["flavour_level"], "table": [], "none": [],
    }.get(lens, [])
    recommended = ["taste_notes"] + [f for f in facets if f not in required]
    if display.get("show_uses") and "best_for" not in required:
        recommended.append("best_for")
    if lens in ("spectrum", "tiles", "auto") and "swatch" not in required:
        recommended.append("swatch")
    return {"required": required, "recommended": list(dict.fromkeys(f for f in recommended if f not in required))}


def _resolved(lens, display, items):
    level = lambda p, which: p.get("flavour_level" if which == "primary" else "effort_level") or 0
    distinct = lambda field: len({p.get(AXIS_FIELD[field]) for p in items if p.get(AXIS_FIELD[field])})
    support = {"spectrum": sum(1 for p in items if level(p, display["spectrum_scale"])) >= 2,
               "map": distinct(display["map_rows"]) >= 2 and distinct(display["map_columns"]) >= 2,
               "table": len(items) >= 2, "plot": sum(1 for p in items if level(p, "primary") and level(p, "secondary")) >= 3,
               "tiles": sum(1 for p in items if p.get("swatch")) >= 2, "tabs": len({p.get("variety_group") for p in items if p.get("variety_group")}) >= 2,
               "use": len({u for p in items for u in _uses(p.get("best_for"))}) >= 2, "none": True}
    if lens != "auto":
        return lens if support.get(lens) else ("table" if support["table"] else "use")
    return "spectrum" if sum(1 for p in items if level(p, display["spectrum_scale"])) >= 3 else "map" if support["map"] else "use"


STOP = {"the", "and", "with", "for", "of", "a", "an", "in", "pure", "organic", "natural", "premium", "fresh", "pack", "g", "kg", "ml", "l"}


def _words(text):
    return [w for w in re.findall(r"[a-z0-9]+", (text or "").casefold()) if len(w) > 2 and w not in STOP and not w.isdigit()]


def suggest_placement(name, details=""):
    """Rank categories and families for a new product from the live catalog, and flag likely duplicates."""
    from app import repository
    from app.routers.products import filters
    words = list(dict.fromkeys(_words(name) + _words(details)[:12]))
    if not words:
        raise HTTPException(422, "Give a product name with at least one descriptive word")
    defaults = dict(family="", brand="", origin="", preparation="", taste_notes="", best_for="", aisle="", category="", collection="",
                    in_stock=False, department="", min_price=None, max_price=None, sort="featured", page=1)
    hits: dict[int, dict] = {}
    for query in [name] + words[:6]:
        for rank, p in enumerate(repository.list_products(**filters(**defaults, q=query[:120], page_size=15), staff=True)["items"]):
            # Fuzzy search returns something for almost any word; only count products that share a real word.
            own = set(_words(" ".join([p["name"], p.get("variety_name", ""), p.get("family_slug", "").replace("-", " "), *p.get("search_aliases", [])])))
            shared = len(own & set(words))
            if not shared:
                continue
            entry = hits.setdefault(p["id"], {"product": p, "score": 0.0})
            entry["score"] += shared * (3.0 if query == name else 1.0) / (1 + rank * 0.3)
    category_score: Counter = Counter()
    family_score: Counter = Counter()
    for entry in hits.values():
        p = entry["product"]
        category_score[canonical_category(p["category"])] += entry["score"]
        if p.get("family_slug"):
            family_score[p["family_slug"]] += entry["score"]
    configs = {c["slug"]: c for c in family_store.configs()}
    for slug, config in configs.items():
        text = " ".join([config["name"], config.get("local_name", ""), slug.replace("-", " ")])
        overlap = len(set(words) & set(_words(text)))
        if overlap:
            family_score[slug] += 4.0 * overlap
            category_score[canonical_category(config["category"])] += 2.0 * overlap
    for group in DEPARTMENTS:
        for c in group["categories"]:
            overlap = len(set(words) & set(_words(c["name"])))
            if overlap:
                category_score[c["name"]] += 3.0 * overlap
    top = sorted(hits.values(), key=lambda e: -e["score"])
    existing = duplicates.find({"name": name})[:12]
    def strength(score):
        return "strong" if score >= 6 else "moderate" if score >= 3 else "weak"
    strongest = max(category_score.values(), default=0)
    return {
        "match": "none" if not category_score else strength(strongest),
        "categories": [{"category": c, "department": department_for(c), "sku_code": CODES.get(c, ""), "evidence": strength(s), "score": round(s, 1)}
                       for c, s in category_score.most_common(4)],
        "families": [{"slug": slug, "name": configs[slug]["name"], "category": canonical_category(configs[slug]["category"]),
                      "lens": configs[slug].get("lens", "auto"), "evidence": strength(s), "score": round(s, 1)}
                     for slug, s in family_score.most_common(3) if slug in configs],
        "similar_products": [{"product_id": e["product"]["id"], "name": e["product"]["name"], "category": canonical_category(e["product"]["category"]),
                              "family_slug": e["product"].get("family_slug", ""), "variety_name": e["product"].get("variety_name", ""),
                              "brand": e["product"].get("brand", ""), "pack_size": e["product"]["pack_size"]} for e in top[:8]],
        "already_in_catalogue": existing,
        "how_to_decide": ("These are signals from the live catalog, not a decision. If match is 'none' or 'weak', nothing similar "
                          "is sold yet: choose the category from catalog_guide by what the product is (e.g. a comb is Personal care). Pick the category that a shopper would browse for this item. "
                          "Use a family only if the product is a variety of what that family sells (check get_family_profile). "
                          "If already_in_catalogue is not empty, stop and show it to your user: ask whether to update that product, add a new pack size of it, or keep a separate product. Never decide this for them. "
                          "If nothing fits, leave family_slug empty; suggest a new family to the user only when 2+ varieties are expected."),
    }


def review(product: dict, product_id: int | None = None, decision=None):
    """Check a product draft. Returns ready, errors (block saving), warnings, questions to ask the user, and the lens fields used."""
    errors, warnings, questions = [], [], []
    try:
        model = ProductWrite.model_validate(product)
    except ValidationError as error:
        for e in error.errors()[:15]:
            where = ".".join(str(x) for x in e["loc"]) or "product"
            errors.append(f"{where}: {e['msg']}")
        return {"ready": False, "errors": errors, "warnings": warnings, "ask_user": _ask(product), "family_needs": None}
    p = model.model_dump(mode="json")
    department = department_for(p["category"])
    family_needs = None
    if p["family_slug"]:
        try:
            config = family_store.get_config(p["family_slug"])
        except HTTPException:
            return {"ready": False, "errors": [f"family_slug: no family '{p['family_slug']}'. Use list_families or leave it empty."],
                    "warnings": [], "ask_user": _ask(p), "family_needs": None}
        if canonical_category(config["category"]) != canonical_category(p["category"]):
            errors.append(f"category: family '{config['name']}' is in '{canonical_category(config['category'])}'; use that category.")
        display = family_store.FamilyDisplay(**(config.get("display") or {})).model_dump()
        family_needs = lens_needs(config.get("lens", "auto"), display, config.get("facets", []))
        missing = [f for f in family_needs["required"] if not p.get(f)]
        if missing:
            message = (f"The family's '{config.get('lens', 'auto')}' lens needs {', '.join(missing)}. "
                       f"Scales: flavour_level = {display['primary']['label']} ({display['primary']['low']} → {display['primary']['high']}), "
                       f"effort_level = {display['secondary']['label']} ({display['secondary']['low']} → {display['secondary']['high']}).")
            (errors if p["status"] == "published" else warnings).append(message)
        for f in family_needs["recommended"]:
            if not p.get(f):
                warnings.append(f"Recommended for this family: {f}.")
        siblings = list(db.collection("products").find({"family_slug": p["family_slug"]}, {
            "variety_name": 1, "brand": 1, "pack_size": 1, "variety_group": 1, "swatch": 1, "flavour_level": 1, "effort_level": 1, "preparation": 1}))
        same_variety = [s for s in siblings if (s.get("variety_name") or "").casefold() == p["variety_name"].casefold() and s["_id"] != product_id]
        if same_variety:
            ref = same_variety[0]
            for f in ("variety_group", "swatch", "flavour_level", "effort_level", "preparation"):
                if ref.get(f) and p.get(f) and str(ref[f]).casefold() != str(p[f]).casefold():
                    warnings.append(f"{f} '{p[f]}' differs from the same variety in product {ref['_id']} ('{ref[f]}'); keep varieties consistent.")
        for f in ("variety_group", "preparation"):
            known = {s.get(f) for s in siblings if s.get(f)}
            if p.get(f) and known and p[f] not in known and p[f].casefold() not in {k.casefold() for k in known}:
                warnings.append(f"{f} '{p[f]}' is new to this family (existing: {', '.join(sorted(known))}). Reuse one if it means the same.")
    items = duplicates.catalogue()
    if product_id:
        problem, notes = duplicates.check_edit(p, product_id, items), []
    else:
        problem, notes = duplicates.check(p, items, decision)
        close = duplicates.related(p, duplicates.find(p, items=items), items)
        if close:
            notes = [*notes, "Similar products exist; make sure this is not one of them: " + "; ".join(f"#{c['id']} {c['name']}, {c['pack_size']}" for c in close[:5]) + "."]
    if problem:
        errors.append(problem)
    warnings.extend(notes)
    if department == "Food" and (p["sugar_smart"] or p["collection"] == FIBRE_SHELF) and not fits_fibre_shelf(p):
        warnings.append(f"{FIBRE_SHELF} needs at least 6 g of fibre and at most 5 g of sugar per 100 g on the label. This product will not show on that shelf.")
    if department == "Food" and not any((p["protein_g"], p["fibre_g"], p["sugar_g"], p["carbohydrate_g"])):
        warnings.append("No nutrition values. Ask the user for the label's values (per 100 g) if available.")
    if len(p["description"]) < 120:
        warnings.append("Description is short; describe taste or texture, how to use it, and what sets it apart (from facts you have).")
    if not p["image_url"]:
        (errors if p["status"] == "published" else warnings).append("No image: a product without an image should stay a draft.")
    if department == "Food" and "honey" in p["name"].casefold() and "12 months" not in " ".join([p["allergens"], p["description"], *(f"{x['title']} {x['detail']}" for x in p["avoid_points"])]):
        warnings.append("Honey is not safe for babies below 12 months. Check the pack with the user and add it to avoid_points.")
    if not p["avoid_points"] and not p["good_points"]:
        warnings.append("No good_points or avoid_points. Ask the user what is special about it and who should avoid it, unless the label facts already cover it.")
    if not p["search_aliases"]:
        warnings.append("Add search_aliases: local-language names and spellings shoppers might type.")
    if p["status"] == "published" and p["stock"] == 0:
        warnings.append("Published with 0 stock: it will show as sold out.")
    if not re.search(r"\d", p["pack_size"]):
        warnings.append("pack_size should include a quantity, e.g. '500 g'.")
    return {"ready": not errors, "errors": errors, "warnings": warnings, "ask_user": _ask(p), "family_needs": family_needs,
            "placement": {"department": department, "category": canonical_category(p["category"]), "sku_code": CODES.get(canonical_category(p["category"]), ""),
                          "aisle": next((g["name"] for g in SHOPPING_DEPARTMENTS if canonical_category(p["category"]) in g["categories"]), "")}}


def _ask(p):
    """Facts the agent must confirm with a person rather than invent."""
    asks = []
    if not str(p.get("price") or "").strip():
        asks.append("What is the selling price (INR)?")
    if not p.get("stock"):
        asks.append("How many units are in stock, and where are they stored?")
    for field, question in (("ingredients", "What are the ingredients, exactly as on the pack?"),
                            ("allergens", "Which allergens does the pack declare (or 'None')?"),
                            ("origin", "Where is it from (region/state/country)?")):
        if not str(p.get(field) or "").strip():
            asks.append(question)
    if department_for(p.get("category") or "") == "Food" and not p.get("best_before"):
        asks.append("What is the best-before date of the current stock?")
    asks.append("Confirm before saving: name, category, family and variety, pack size, price, and draft vs published.")
    return asks
