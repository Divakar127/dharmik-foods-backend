"""Sales analytics for the warehouse: revenue, conversion, products, coupons, returns and stock.

A "confirmed" order is one the store is committed to: paid online, or placed as
cash on delivery. Gross sales count confirmed orders that were not cancelled;
net sales subtract refunds already processed. Days are Indian Standard Time.
"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from app import mongo_repository as db

IST = ZoneInfo("Asia/Kolkata")
CONFIRMED = {"payment_status": {"$in": ["paid", "cod_pending", "refunded"]}}
DEC = lambda field: {"$convert": {"input": field, "to": "decimal", "onError": 0, "onNull": 0}}


def money(value):
    value = value.to_decimal() if hasattr(value, "to_decimal") else Decimal(str(value or 0))
    return str(value.quantize(Decimal("0.01")))


@db.guarded
def report(days=30):
    end = datetime.now(IST)
    start = (end - timedelta(days=days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    window = {"created_at": {"$gte": start.astimezone(timezone.utc)}}
    orders = db.collection("orders")
    live = {**window, **CONFIRMED, "fulfillment_status": {"$ne": "cancelled"}, "payment_method": {"$ne": "replacement"}}

    created = orders.count_documents({**window, "payment_method": {"$ne": "replacement"}})
    totals = next(orders.aggregate([{"$match": live}, {"$group": {"_id": None, "count": {"$sum": 1}, "gross": {"$sum": DEC("$total")},
        "discount": {"$sum": DEC("$discount")}, "customers": {"$addToSet": "$user_id"}}}]), {"count": 0, "gross": 0, "discount": 0, "customers": []})
    refunded = next(orders.aggregate([{"$match": window}, {"$unwind": "$refunds"}, {"$match": {"refunds.status": "processed"}},
        {"$group": {"_id": None, "amount": {"$sum": DEC("$refunds.amount")}}}]), {"amount": 0})
    gross = Decimal(money(totals["gross"]))
    net = gross - Decimal(money(refunded["amount"]))
    count = totals["count"]

    daily_rows = {row["_id"]: row for row in orders.aggregate([{"$match": live}, {"$group": {
        "_id": {"$dateToString": {"format": "%Y-%m-%d", "date": "$created_at", "timezone": "Asia/Kolkata"}},
        "orders": {"$sum": 1}, "sales": {"$sum": DEC("$total")}}}])}
    daily = []
    for offset in range(days):
        day = (start + timedelta(days=offset)).date().isoformat()
        row = daily_rows.get(day, {})
        daily.append({"date": day, "orders": row.get("orders", 0), "sales": money(row.get("sales", 0))})

    top = [{"product_id": row["_id"], "name": row["name"], "sku": row["sku"], "units": row["units"], "sales": money(row["sales"])}
        for row in orders.aggregate([{"$match": live}, {"$unwind": "$items"}, {"$group": {"_id": "$items.product_id",
            "name": {"$first": "$items.name"}, "sku": {"$first": "$items.sku"}, "units": {"$sum": "$items.quantity"},
            "sales": {"$sum": DEC("$items.line_total")}}}, {"$sort": {"sales": -1}}, {"$limit": 10}])]

    methods = {row["_id"] or "online": row["count"] for row in orders.aggregate([{"$match": live}, {"$group": {"_id": "$payment_method", "count": {"$sum": 1}}}])}
    coupons = [{"code": row["_id"], "orders": row["orders"], "discount": money(row["discount"])}
        for row in orders.aggregate([{"$match": {**live, "coupon.code": {"$exists": True}}}, {"$group": {"_id": "$coupon.code",
            "orders": {"$sum": 1}, "discount": {"$sum": {"$subtract": [DEC("$discount"), DEC("$combo_discount")]}}}}, {"$sort": {"orders": -1}}, {"$limit": 10}])]

    customers = totals["customers"]
    repeat = 0
    if customers:
        repeat = sum(1 for row in orders.aggregate([{"$match": {"user_id": {"$in": customers}, **CONFIRMED, "fulfillment_status": {"$ne": "cancelled"}}},
            {"$group": {"_id": "$user_id", "n": {"$sum": 1}}}, {"$match": {"n": {"$gte": 2}}}]))

    delivered = orders.count_documents({**window, "fulfillment_status": "delivered"})
    returns = db.collection("returns").count_documents({"created_at": window["created_at"]})
    # Confirmed → delivered: online orders are confirmed at payment, COD orders when placed.
    times = []
    for o in orders.find({**window, "fulfillment_status": "delivered", "delivered_at": {"$exists": True}}, {"paid_at": 1, "delivered_at": 1, "created_at": 1, "payment_method": 1}):
        confirmed = o["created_at"] if o.get("payment_method") in ("cod", "replacement") or not o.get("paid_at") else o["paid_at"]
        if o["delivered_at"] >= confirmed:
            times.append((o["delivered_at"] - confirmed).total_seconds() / 3600)

    from app import lots
    stock = lots.alerts()
    ratings = next(db.collection("reviews").aggregate([{"$match": {"status": "approved"}}, {"$group": {"_id": None, "avg": {"$avg": "$rating"}, "n": {"$sum": 1}}}]), None)
    return {
        "days": days, "timezone": "Asia/Kolkata", "start": start.date().isoformat(), "end": end.date().isoformat(),
        "sales": {"gross": money(gross), "net": money(net), "refunded": money(refunded["amount"]), "discounts": money(totals["discount"]),
            "orders": count, "average_order_value": money(gross / count) if count else "0.00"},
        "conversion": {"orders_created": created, "orders_confirmed": count,
            "checkout_completion_rate": round(count / created * 100, 1) if created else None,
            "active_carts": db.collection("carts").count_documents({"expires_at": {"$gt": datetime.now(timezone.utc)}, "items.0": {"$exists": True}})},
        "customers": {"ordering": len(customers), "repeat": repeat,
            "new_accounts": db.collection("users").count_documents({"created_at": window["created_at"]})},
        "daily": daily, "top_products": top, "payment_methods": methods, "coupons": coupons,
        "fulfillment": {"awaiting_dispatch": orders.count_documents({"fulfillment_status": {"$in": ["processing", "packed"]}}),
            "needs_review": orders.count_documents({"fulfillment_status": "review_required"}),
            "in_transit": orders.count_documents({"fulfillment_status": {"$in": ["shipped", "out_for_delivery"]}}),
            "delivered": delivered, "cancelled": orders.count_documents({**window, "fulfillment_status": "cancelled"}),
            "returned_to_origin": orders.count_documents({**window, "fulfillment_status": "returned_to_origin"}),
            "average_hours_to_deliver": round(sum(times) / len(times), 1) if times else None},
        "returns": {"requested": returns, "rate": round(returns / delivered * 100, 1) if delivered else None,
            "open": db.collection("returns").count_documents({"status": {"$in": ["requested", "approved", "received"]}})},
        "reviews": {"pending": db.collection("reviews").count_documents({"status": "pending"}),
            "average": round(ratings["avg"], 2) if ratings else None, "count": ratings["n"] if ratings else 0},
        "stock": {key: stock[key] for key in ("low_stock", "out_of_stock", "expiring", "expired")},
    }


@db.guarded
def attention():
    """Counts for the warehouse navigation badges."""
    from app import lots, product_guides
    return {"guides_review": product_guides.waiting(),
        "orders_to_ship": db.collection("orders").count_documents({"fulfillment_status": {"$in": ["processing", "packed", "review_required"]}}),
        "returns_open": db.collection("returns").count_documents({"status": {"$in": ["requested", "approved", "received"]}}),
        "reviews_pending": db.collection("reviews").count_documents({"status": "pending"}),
        "stock_alerts": lots.alerts()["count"]}
