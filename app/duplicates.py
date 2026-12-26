"""Finds products that are already in the catalogue under the same or a slightly different name.

"Cold Pressed Coconut Oil", "Coconut Oil" and "coconut oils - Dharmik 500ML" are one item to a shopper, so
names are reduced to the words that tell items apart before they are compared. Brand and pack size are
compared separately: another brand is another product, another pack size is a new pack of the same product.
"""
import re
from difflib import SequenceMatcher
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.varieties import pack_key

# One item, several names. Longest phrases first; each maps to one word.
SAME = [(re.compile(rf"\b(?:{names})\b"), key) for names, key in (
    (r"finger millets?|ragi|nachni|kezhvaragu", "ragi"), (r"foxtail millets?|thinai|tinai|kangni", "thinai"),
    (r"little millets?|samai|saamai|kutki", "samai"), (r"kodo millets?|varagu", "varagu"),
    (r"barnyard millets?|kuthiraivali|sanwa", "kuthiraivali"), (r"pearl millets?|kambu|bajra", "kambu"),
    (r"horse ?grams?|kollu|kulthi", "kollu"), (r"gingelly|gingely|sesame|til|ellu|nallennai", "sesame"),
    (r"ground ?nuts?|peanuts?|kadalai", "groundnut"), (r"lychee|lichi|litchi", "litchi"),
    (r"moringa|drumstick|murungai", "moringa"), (r"turmeric|manjal|haldi", "turmeric"))]
# Words that describe an item without making it a different one. Kept out on purpose: refined, virgin, flour, split, sprouted...
FILLER = set("""the a an and of in with for from cold pressed press coldpressed wood woodpressed chekku ghani mara stone ground
    pure natural premium best quality finest fresh raw organic traditional authentic homemade whole wholegrain unpolished everyday
    dharmik foods food brand new pack packet pouch bottle jar tin box bag litre liter ltr kilo gram gm kg g ml l""".split())
UNITS = [(re.compile(r"\b(?:litres?|liters?|ltrs?|lt)\b"), "l"), (re.compile(r"\b(?:millilitres?|milliliters?|mls)\b"), "ml"),
         (re.compile(r"\b(?:kilograms?|kilos?|kgs)\b"), "kg"), (re.compile(r"\b(?:grams?|gms?|gs)\b"), "g"),
         (re.compile(r"\b(?:pieces?|pcs?|nos?)\b"), "pcs")]
FIELDS = ("name", "family_slug", "variety_name", "brand", "pack_size", "price", "stock", "status", "variant_group", "ingredients", "allergens", "origin")
NEAR = .9


class ExistingProductDecision(BaseModel):
    """What the user chose after being shown the products that already exist."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    decision: Literal["new_pack", "separate_product"] = Field(description="new_pack: another size of an existing product. separate_product: really a different item.")
    existing_product_ids: list[Annotated[int, Field(ge=1)]] = Field(min_length=1, max_length=30, description="Every existing product the user was shown.")
    user_answer: str = Field(min_length=5, max_length=300, description="What the user replied, in their own words. Never answer for them.")


def plain(text):
    text = re.sub(r"(?<=\d)(?=[a-z])", " ", (text or "").casefold().replace("&", " and "))
    return " ".join(re.findall(r"[^\W_]+", text))


def core(text, brand=""):
    """The set of words that identify an item: 'Cold-Pressed Coconut Oils 500 ml' -> {coconut, oil}."""
    text = plain(text)
    for pattern, key in SAME:
        text = pattern.sub(key, text)
    skip = FILLER | set(plain(brand).split())
    words = [w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w for w in text.split() if not w.isdigit()]
    return frozenset(w for w in words if w not in skip)


def names(text, brand=""):
    """A name in brackets is usually the same item in another language, so it counts on its own too."""
    parts = [text or "", re.sub(r"\(.*?\)", " ", text or ""), *re.findall(r"\((.*?)\)", text or "")]
    return {c for c in (core(p, brand) for p in parts) if c}


def pack(text):
    text = re.sub(r"(?<=\d)(?=[a-z])", " ", (text or "").casefold().replace(",", ""))
    for pattern, unit in UNITS:
        text = pattern.sub(unit, text)
    return pack_key(text)


def close(a, b):
    """Same words, or a spelling slip such as 'cocunut oil'."""
    if a == b:
        return True
    x, y = " ".join(sorted(a)), " ".join(sorted(b))
    return len(a) == len(b) and min(len(x), len(y)) >= 8 and SequenceMatcher(None, x, y).ratio() >= NEAR


def catalogue(session=None):
    from app import repository
    from app.core.config import settings
    if settings.database_backend == "mongodb":
        from app import mongo_repository as db
        return [{**{f: d.get(f) for f in FIELDS}, "id": d["_id"]} for d in db.collection("products").find({}, dict.fromkeys(FIELDS, 1), session=session)]
    return [{**{f: p.get(f) for f in FIELDS}, "id": p["id"]} for p in repository.list_products(staff=True, page_size=100000)["items"]]


def find(product, product_id=None, items=None):
    """Existing products that are the same item. same_pack ones come first."""
    brand, family, size = product.get("brand") or "", product.get("family_slug") or "", pack(product.get("pack_size"))
    own, own_variety = names(product.get("name"), brand), names(product.get("variety_name"), brand)
    found = []
    for p in catalogue() if items is None else items:
        their_brand = p.get("brand") or ""
        if p["id"] == product_id or (brand and their_brand and plain(brand) != plain(their_brand)):
            continue
        theirs = names(p["name"], their_brand)
        same = any(close(a, b) for a in own for b in theirs)
        if not same and own_variety and family and family == (p.get("family_slug") or ""):
            same = any(close(a, b) for a in own_variety for b in names(p.get("variety_name"), their_brand))
        if not same:
            continue
        same_pack = bool(size) and size == pack(p["pack_size"])
        titles = {plain(product.get("name")), plain(product.get("variety_name"))} - {""}
        certain = same_pack and (bool(titles & {plain(p["name"]), plain(p.get("variety_name"))}))
        found.append({"product_id": p["id"], "name": p["name"], "brand": their_brand, "pack_size": p["pack_size"], "price": str(p["price"]), "stock": p["stock"],
                      "status": p["status"], "family_slug": p.get("family_slug") or "", "variety_name": p.get("variety_name") or "", "same_pack": same_pack, "certain": certain,
                      # Already joined in the store as one product with a size picker, under one name.
                      "linked": not same_pack and bool(p.get("variant_group")) and p["variant_group"] == product.get("variant_group") and plain(p["name"]) == plain(product.get("name"))})
    return sorted(found, key=lambda m: (not m["certain"], not m["same_pack"], m["product_id"]))


def related(product, matches, items):
    """Loosely similar products, only worth a mention: every word of one name is in the other."""
    known = {m["product_id"] for m in matches}
    own = names(product.get("name"), product.get("brand") or "")
    return [p for p in items if p["id"] not in known and any(a < b or b < a for a in own for b in names(p["name"], p.get("brand") or ""))]


def line(m):
    return f"#{m['product_id']} {m['name']}, {m['brand'] or 'no brand'}, {m['pack_size']}, INR {m['price']}, {m['stock']} in stock, {'live' if m['status'] == 'published' else 'draft'}"


ASK = ("Show these to your user and ask which they want: (1) update the existing product's price, stock or details; "
       "(2) add this as a new pack size of it; or (3) keep it as a separate product. Do not choose for them. ")


def check(product, items, decision=None):
    """(error, notes) for creating this product, given everything already in the catalogue."""
    matches = find(product, items=items)
    if not matches:
        return "", []
    listed = "; ".join(line(m) for m in matches[:8])
    certain = [m for m in matches if m["certain"]]
    if certain:
        return (f"Duplicate: this product and pack already exist: {'; '.join(line(m) for m in certain[:3])}. Update it instead "
                "(update_stock, update_price or update_product) after confirming with your user."), []
    if decision is None:
        return (f"Already in the catalogue: {listed}. {ASK}For (1) use update_stock, update_price or update_product. For (2) or (3) call create_product again with "
                "existing_product_decision (decision, every existing_product_ids shown here, and the user's own answer)."), []
    unseen = [m for m in matches if m["product_id"] not in decision.existing_product_ids]
    if unseen:
        return f"Your user has not been shown every existing product: {'; '.join(line(m) for m in unseen[:8])}. {ASK}", []
    if decision.decision == "separate_product":
        return "", ["Saved as a draft: it looks like a product you already have, so a person has to publish it in the warehouse."]
    same = [m for m in matches if m["same_pack"]]
    if same:
        return f"Not a new pack: {'; '.join(line(m) for m in same[:3])} already has this size. Update that product instead.", []
    home = next((m for m in matches if m["family_slug"]), matches[0])
    wrong = [f"{field} '{home[field]}'" for field in ("name", "brand", "family_slug", "variety_name") if plain(product.get(field)) != plain(home[field])]
    if wrong:
        return f"To join product {home['product_id']} as a new pack, use the same {', '.join(wrong)}. Otherwise shoppers see two products instead of one with a size choice.", []
    other = next((p for p in items if p["id"] == home["product_id"]), {})
    return "", [f"{field} differs from product {home['product_id']} ('{other.get(field)}'). Packs of one product normally match: check with your user."
                for field in ("ingredients", "allergens", "origin") if plain(product.get(field)) != plain(other.get(field))]


def guard(product, decision=None):
    """The same check again inside the save, so two agents saving at once cannot both get through."""
    key = " ".join(sorted(core(product["name"], product.get("brand") or ""))) or plain(product["name"])

    def inside(session):
        from app import mongo_repository as db
        db.collection("product_names").update_one({"_id": key}, {"$inc": {"saves": 1}}, upsert=True, session=session)
        error, _ = check(product, catalogue(session), decision)
        if error:
            raise HTTPException(409, "Not saved. " + error)
    return inside


def check_edit(product, product_id, items):
    """An edit may not turn a product into a copy of another, or publish a copy. Other edits to old duplicates still work."""
    before = next((p for p in items if p["id"] == product_id), None)
    if not before:
        return ""
    changed = any(plain(product.get(f)) != plain(before.get(f)) for f in ("name", "variety_name", "brand", "family_slug")) or pack(product.get("pack_size")) != pack(before["pack_size"])
    if not changed and not (product.get("status") == "published" and before["status"] != "published"):
        return ""
    same = [m for m in find(product, product_id, items) if m["same_pack"]]
    return f"Duplicate: same product and pack as {'; '.join(line(m) for m in same[:3])}. If both are really needed, a person can save this in the warehouse." if same else ""
