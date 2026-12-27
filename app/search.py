"""Small-catalog multilingual relevance ranking. No external search service.

Unicode text, editable aliases, shared Tamil/Tanglish vocabulary and typo
matching are combined. The bounded scan is explicit: migrate candidate retrieval
to Atlas Search or Elasticsearch when the catalog exceeds 5,000 products.
"""
import re
import unicodedata
from difflib import SequenceMatcher
from app.taxonomy import FIBRE_SHELF, canonical_category, department_for, fits_fibre_shelf

GROUPS = [
    ("horse gram", "horsegram", "hoursegram", "kollu", "kulthi", "கொள்ளு"),
    ("honey", "thaen", "தேன்"),
    ("ragi", "finger millet", "kezhvaragu", "kelvaragu", "கேழ்வரகு", "ராகி"),
    ("little millet", "samai", "saamai", "சாமை"),
    ("almond", "almonds", "badam", "badaam", "பாதாம்"),
    ("chia", "சியா", "chia seeds"),
    ("oats", "ஓட்ஸ்"),
    ("coconut", "thengai", "தேங்காய்"),
    ("water", "thanneer", "thannir", "thanni", "தண்ணீர்", "குடிநீர்"),
    ("ginger", "inji", "இஞ்சி"),
    ("tulsi", "thulasi", "துளசி"),
    ("pottery", "clay", "manpaanai", "manpanai", "mannpaanai", "மண்பானை", "மண் பானை", "earthen", "vessel"),
    ("grains", "millets", "siruthaniyam", "சிறுதானியம்"),
]
FIBRE_TERMS = {"high fibre", "high fiber", "high in fibre", "high in fibre, low in sugar", "நார்ச்சத்து"}
SUGAR_TERMS = {"diabetic", "diabetes", "diabetes friendly", "diabetic friendly", "sugar smart", "low sugar", "சர்க்கரை", "sakkarai"}

def normalize(value):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", value).casefold().strip())

def forms(query):
    q = normalize(query)
    expanded = {q}
    for group in GROUPS:
        if q in group:
            expanded.update(group)
    return expanded

def rank(query, products):
    products = list(products)
    normalized = normalize(query)
    if not normalized:
        return []
    # Inventory identifiers are case-insensitive; allow pasted spaces or omitted
    # separators, but never fuzzy-correct a SKU into a different product.
    compact = re.sub(r"[\s_-]+", "", normalized)
    def sku_key(product):
        return re.sub(r"[\s_-]+", "", normalize(product.get("sku", "")))
    exact = [product for product in products if sku_key(product) and sku_key(product) == compact]
    if exact:
        return exact
    identifier_query = compact.startswith("df") or (compact.isdecimal() and len(compact) >= 4)
    queries = forms(query)
    scored = []
    for product in products:
        if identifier_query:
            if compact in sku_key(product):
                scored.append((1.0, product, False))
            continue  # Inventory identifiers must never be typo-corrected.
        # Where a word matches matters: a product named "rice" outranks one that
        # merely lists rice among its ingredients.
        primary = [normalize(str(product.get(k, ""))) for k in ("name", "variety_name", "sku", "variant_label")]
        if product.get("family_slug"):
            primary.append(normalize(product["family_slug"].replace("-", " ")))
        primary += [normalize(a) for a in product.get("search_aliases", [])]
        secondary = [normalize(str(product.get(k, ""))) for k in ("category", "brand", "preparation", "pack_size")]
        secondary += [normalize(canonical_category(product.get("category", ""))), normalize(department_for(product.get("category", "")))]
        tertiary = [normalize(str(product.get(k, ""))) for k in ("ingredients", "taste_notes", "best_for")]
        if product.get("sugar_smart") or product.get("collection") == FIBRE_SHELF:
            secondary += [*SUGAR_TERMS, *(FIBRE_TERMS if fits_fibre_shelf(product) else ())]
        if normalize(query) in {"low gi", "low glycemic", "low glycaemic"}:
            gi = product.get("glycemic_index")
            if gi is not None and gi <= 55 and product.get("glycemic_source", "").startswith("https://"):
                secondary.append(normalize(query))
        best, fuzzy_only = 0.0, True
        for weight, terms in ((1.0, primary), (.9, secondary), (.8, tertiary)):
            words = [w for term in terms for w in term.split()]
            for q in queries:
                if not q:
                    continue
                # Names and categories match as you type ("sam" finds "samba"); notes and ingredients
                # need the whole word, so "samba" does not find "sambar".
                whole = re.compile(r"(?<!\w)" + re.escape(q) + r"(?:s|es)?(?!\w)")
                start = re.compile(r"(?<!\w)" + re.escape(q))
                if q in terms:
                    score = 1.0
                elif any(whole.search(term) for term in terms):
                    score = .97
                elif weight >= .9 and any(start.search(term) for term in terms):
                    score = .96
                elif weight == 1.0 and any(q in term for term in terms):
                    score = .94
                else:
                    tokens = q.split()
                    matches = [max((SequenceMatcher(None, token, word).ratio() for word in words), default=0) for token in tokens]
                    score = sum(matches)/len(matches)*.85 if matches and min(matches) >= .72 and min(map(len, tokens)) >= 3 else 0
                    best = max(best, score * weight)
                    continue
                best, fuzzy_only = max(best, score * weight), False
        if best:
            scored.append((best, product, fuzzy_only))
    # Typo tolerance is a fallback, like "did you mean": when real matches exist,
    # near-spellings of other words ("samai", "sambar" for "samba") are left out.
    if any(not fuzzy for _, _, fuzzy in scored):
        scored = [entry for entry in scored if not entry[2]]
    scored = [(score, product) for score, product, _ in scored]
    return [p for _, p in sorted(scored, key=lambda pair: (-pair[0], pair[1].get("_id", pair[1].get("id", 0))))]

def suggestions(query, products):
    return list(dict.fromkeys(p["name"] for p in rank(query, products)))[:5]
