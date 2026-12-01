"""Product families are presentation groups; pricing, stock and carts retain SKU IDs."""
from decimal import Decimal
from fastapi import HTTPException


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
    if any(p["category"] != item["category"] for p in siblings):
        raise HTTPException(422, "All varieties in a group must use the same food category")
    label = item["variant_label"].casefold()
    if any(p.get("variant_label", "").casefold() == label for p in siblings):
        raise HTTPException(409, "This group already has that option label. Use a distinct variety or pack label")
