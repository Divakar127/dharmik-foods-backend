"""Staff-only customer records and successful sign-in/order insights."""
import re
from decimal import Decimal
from fastapi import HTTPException
from app import commerce, mongo_repository as db


def stamp(value):
    return value.isoformat() if value else None


def money(value):
    return format(value.to_decimal() if hasattr(value, "to_decimal") else Decimal(str(value or 0)), ".2f")


def customer(item):
    return {"id": item["_id"], "name": item.get("name", "Customer"), "email": item.get("email", ""),
        "email_verified": bool(item.get("email_verified")), "phone": item.get("phone", ""),
        "phone_verified": bool(item.get("phone_verified")), "needs_name": commerce.needs_name(item),
        "identity_provider": item.get("identity_provider", "google" if item.get("google_sub") else "whatsapp"),
        "created_at": stamp(item.get("created_at")), "last_login_at": stamp(item.get("last_login_at")),
        "login_count": item.get("login_count", 0)}


def order_totals(ids):
    amount = {"$convert": {"input": "$total", "to": "decimal", "onError": 0, "onNull": 0}}
    return {row["_id"]: row for row in db.collection("orders").aggregate([
        {"$match": {"user_id": {"$in": ids}}}, {"$group": {"_id": "$user_id", "order_count": {"$sum": 1},
            "paid_order_count": {"$sum": {"$cond": [{"$eq": ["$payment_status", "paid"]}, 1, 0]}},
            "paid_total": {"$sum": {"$cond": [{"$eq": ["$payment_status", "paid"]}, amount, 0]}},
            "prepared_total": {"$sum": amount}, "last_order_at": {"$max": "$created_at"}}}])} if ids else {}


@db.guarded
def customers(q="", page=1):
    query = {"$or": [{key: {"$regex": re.escape(q), "$options": "i"}} for key in ("name", "email", "phone", "_id")]} if q else {}
    docs = list(db.collection("users").find(query).sort([("created_at", -1), ("_id", -1)]).skip((page-1)*20).limit(20))
    totals = order_totals([item["_id"] for item in docs])
    items = []
    for doc in docs:
        total = totals.get(doc["_id"], {})
        items.append({**customer(doc), "order_count": total.get("order_count", 0),
            "paid_order_count": total.get("paid_order_count", 0), "paid_total": money(total.get("paid_total", 0))})
    return {"items": items, "total": db.collection("users").count_documents(query), "page": page, "page_size": 20}


@db.guarded
def detail(ident, orders_page=1, logins_page=1):
    doc = db.collection("users").find_one({"_id": ident})
    if not doc:
        raise HTTPException(404, "Customer not found")
    query = {"user_id": ident}
    totals = order_totals([ident]).get(ident, {})
    orders = []
    for item in db.collection("orders").find(query).sort([("created_at", -1), ("_id", -1)]).skip((orders_page-1)*10).limit(10):
        orders.append({"id": item["_id"], "number": item["number"], "created_at": stamp(item["created_at"]),
            "paid_at": stamp(item.get("paid_at")), "payment_status": item["payment_status"],
            "fulfillment_status": item.get("fulfillment_status", "on_hold"), "total": item["total"],
            "currency": item.get("currency", "INR"), "shipping_address": item.get("shipping_address", {}),
            "items": [{key: line.get(key, "") for key in ("name", "sku", "variant_label", "pack_size", "quantity", "unit_price", "line_total")} for line in item.get("items", [])]})
    logins = [{"id": item["_id"], "provider": item["provider"], "at": stamp(item["at"])} for item in
        db.collection("customer_logins").find(query).sort([("at", -1), ("_id", -1)]).skip((logins_page-1)*10).limit(10)]
    login_count = db.collection("customer_logins").count_documents(query)
    cart = db.collection("carts").find_one({"_id": "user:"+ident, "expires_at": {"$gt": commerce.now()}}) or {}
    return {"customer": customer(doc), "metrics": {"order_count": totals.get("order_count", 0),
        "paid_order_count": totals.get("paid_order_count", 0), "unpaid_order_count": totals.get("order_count", 0)-totals.get("paid_order_count", 0),
        "paid_total": money(totals.get("paid_total", 0)), "prepared_total": money(totals.get("prepared_total", 0)),
        "last_order_at": stamp(totals.get("last_order_at")), "recorded_logins": login_count,
        "active_sessions": db.collection("customer_sessions").count_documents({**query, "expires_at": {"$gt": commerce.now()}}),
        "cart_item_count": sum(line["quantity"] for line in cart.get("items", []))},
        "orders": {"items": orders, "total": totals.get("order_count", 0), "page": orders_page, "page_size": 10},
        "logins": {"items": logins, "total": login_count, "page": logins_page, "page_size": 10}}
