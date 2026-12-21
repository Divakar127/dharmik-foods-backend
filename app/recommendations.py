"""'Frequently bought together' from real orders, topped up with same-category products."""
from datetime import timedelta

from app import mongo_repository as db

COUNTED = {"$or": [{"inventory_reserved": True}, {"payment_status": {"$in": ["paid", "cod_pending", "refunded"]}}],
    "payment_method": {"$ne": "replacement"}}


def co_purchased(product_ids, limit):
    from app.commerce import now
    pipeline = [
        {"$match": {**COUNTED, "created_at": {"$gte": now() - timedelta(days=365)}, "items.product_id": {"$in": product_ids}}},
        {"$sort": {"created_at": -1}}, {"$limit": 2000},
        {"$unwind": "$items"},
        {"$match": {"items.product_id": {"$nin": product_ids}}},
        {"$group": {"_id": "$items.product_id", "orders": {"$addToSet": "$_id"}}},
        {"$project": {"count": {"$size": "$orders"}}},
        {"$sort": {"count": -1, "_id": 1}}, {"$limit": limit * 3}]
    return [(row["_id"], row["count"]) for row in db.collection("orders").aggregate(pipeline)]


def sellable(ids, exclude_groups):
    found = {}
    for doc in db.collection("products").find({"_id": {"$in": ids}, "status": "published"}):
        item = db.decode(doc)
        if item["available"] and (not item.get("variant_group") or item["variant_group"] not in exclude_groups):
            found[item["id"]] = item
    return found


def pick(seeds, limit):
    seeds = [int(s) for s in seeds][:50]
    if not seeds:
        return []
    base = [db.decode(doc) for doc in db.collection("products").find({"_id": {"$in": seeds}})]
    # Other pack sizes of something already chosen are not a recommendation.
    groups = {p["variant_group"] for p in base if p.get("variant_group")}
    chosen, seen_groups = [], set(groups)
    pairs = co_purchased(seeds, limit)
    candidates = sellable([pid for pid, _ in pairs], groups)
    for pid, count in pairs:
        item = candidates.get(pid)
        if item and (not item.get("variant_group") or item["variant_group"] not in seen_groups):
            chosen.append({**item, "reason": "bought_together", "together_count": count})
            if item.get("variant_group"):
                seen_groups.add(item["variant_group"])
        if len(chosen) >= limit:
            break
    if len(chosen) < limit and base:
        taken = set(seeds) | {c["id"] for c in chosen}
        categories = list({p["category"] for p in base if p.get("category")})
        for doc in db.collection("products").find({"category": {"$in": categories}, "status": "published", "_id": {"$nin": list(taken)},
                "stock": {"$gt": 0}}).sort("_id", 1).limit(limit * 4):
            item = db.decode(doc)
            if not item["available"] or (item.get("variant_group") and item["variant_group"] in seen_groups):
                continue
            chosen.append({**item, "reason": "similar", "together_count": 0})
            if item.get("variant_group"):
                seen_groups.add(item["variant_group"])
            if len(chosen) >= limit:
                break
    from app import reviews
    try:
        reviews.attach(chosen)
    except Exception:
        pass
    return chosen


@db.guarded
def for_product(product_id, limit=6):
    return {"items": pick([product_id], limit)}


@db.guarded
def for_cart(user, token, limit=6):
    from app import commerce
    cart = commerce.load_cart(commerce.cart_key(user, token))
    return {"items": pick([i["product_id"] for i in cart["items"]], limit)}
