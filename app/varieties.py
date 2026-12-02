"""Product families are presentation groups; pricing, stock and carts retain SKU IDs."""
import re
from decimal import Decimal
from fastapi import HTTPException
from app.taxonomy import canonical_category


def representatives(items, prefer_available=False):
    result, seen = [], {}
    for item in items:
        key = ("family", item["variant_group"]) if item.get("variant_group") else ("sku", item.get("id", item.get("_id")))
        if key not in seen:
            seen[key] = len(result)
            result.append(item)
        elif prefer_available and not result[seen[key]].get("available") and item.get("available"):
            result[seen[key]] = item
    return result


def attach(items, siblings):
    groups = {}
    for option in siblings:
        if option.get("variant_group"):
            groups.setdefault(option["variant_group"], []).append(option)
    return [{**item, "variants": sorted(groups.get(item.get("variant_group"), []), key=lambda p: (Decimal(str(p["price"])), p["id"]))} for item in items]


def validate_family(item, siblings):
    if len(siblings) >= 24:
        raise HTTPException(422, "A product group supports up to 24 varieties")
    if any(canonical_category(p["category"]) != canonical_category(item["category"]) for p in siblings):
        raise HTTPException(422, "All varieties in a group must use the same category")
    label = pack_key(item["pack_size"]) if item.get("family_slug") else item["variant_label"].casefold()
    if any((pack_key(p["pack_size"]) if item.get("family_slug") else p.get("variant_label", "").casefold()) == label for p in siblings):
        raise HTTPException(409, "This group already has that option label. Use a distinct variety or pack label")


def pack_key(value):
    text=re.sub(r"\s+", "", value).casefold()
    match=re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)(kg|g|ml|l)",text)
    if match:
        amount=Decimal(match[1])*(1000 if match[2] in ("kg","l") else 1)
        return str(amount.normalize())+("g" if match[2] in ("kg","g") else "ml")
    return text
