"""Product ratings and reviews from customers who received the product.

Only a customer with a delivered order containing the product can review it, so
every review is a verified purchase. Reviews are published after staff approval;
editing a review sends it back for moderation. Staff can reply publicly.
"""
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app import commerce, mongo_repository as db


class ReviewWrite(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    rating: int = Field(ge=1, le=5)
    title: str = Field(default="", max_length=100)
    body: str = Field(default="", max_length=2000)


class Moderation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    status: Literal["approved", "rejected"]
    reply: str = Field(default="", max_length=1000)


def initialize():
    db.collection("reviews").create_index([("user_id", 1), ("product_id", 1)], unique=True, name="one_review_per_product")
    db.collection("reviews").create_index([("product_id", 1), ("status", 1), ("created_at", -1)], name="product_reviews")
    db.collection("reviews").create_index([("status", 1), ("updated_at", -1)], name="moderation_queue")


def display_name(name):
    parts = (name or "Customer").split()
    return parts[0] + (f" {parts[-1][0]}." if len(parts) > 1 else "")


def present(doc, staff=False):
    view = {"id": doc["_id"], "product_id": doc["product_id"], "rating": doc["rating"], "title": doc.get("title", ""), "body": doc.get("body", ""),
        "author": doc["author"], "verified_purchase": True, "created_at": doc["created_at"].isoformat(),
        "updated_at": doc["updated_at"].isoformat(), "reply": doc.get("reply", ""), "status": doc["status"]}
    if staff:
        view.update(product_name=doc.get("product_name", ""), customer_id=doc["user_id"], order_number=doc.get("order_number", ""))
    return view


def stats(product_ids):
    """Average and count of approved reviews, by product id."""
    if not product_ids:
        return {}
    rows = db.collection("reviews").aggregate([{"$match": {"product_id": {"$in": list(product_ids)}, "status": "approved"}},
        {"$group": {"_id": "$product_id", "average": {"$avg": "$rating"}, "count": {"$sum": 1}}}])
    return {row["_id"]: {"rating_average": round(row["average"], 1), "rating_count": row["count"]} for row in rows}


def attach(items):
    """Add rating fields to catalog products (and their pack options)."""
    ids = {item["id"] for item in items} | {v["id"] for item in items for v in item.get("variants", [])}
    try:
        found = stats(ids)
    except Exception:
        return items  # Ratings are decoration; never fail a catalog read over them.
    for item in items:
        item.update(found.get(item["id"], {"rating_average": None, "rating_count": 0}))
        for variant in item.get("variants", []):
            variant.update(found.get(variant["id"], {"rating_average": None, "rating_count": 0}))
    return items


@db.guarded
def public(product_id, page=1, sort="recent"):
    query = {"product_id": product_id, "status": "approved"}
    order = {"recent": [("created_at", -1)], "highest": [("rating", -1), ("created_at", -1)], "lowest": [("rating", 1), ("created_at", -1)]}[sort]
    distribution = {str(n): 0 for n in range(1, 6)}
    for row in db.collection("reviews").aggregate([{"$match": query}, {"$group": {"_id": "$rating", "count": {"$sum": 1}}}]):
        distribution[str(row["_id"])] = row["count"]
    count = sum(distribution.values())
    average = round(sum(int(k) * v for k, v in distribution.items()) / count, 1) if count else None
    docs = db.collection("reviews").find(query).sort(order).skip((page - 1) * 10).limit(10)
    return {"summary": {"average": average, "count": count, "distribution": distribution},
        "items": [present(doc) for doc in docs], "page": page, "page_size": 10, "total": count}


def delivered_order(user, product_id):
    return db.collection("orders").find_one({"user_id": user["_id"], "fulfillment_status": "delivered", "items.product_id": product_id},
        sort=[("delivered_at", -1)])


@db.guarded
def mine(user, product_id):
    doc = db.collection("reviews").find_one({"user_id": user["_id"], "product_id": product_id})
    return {"eligible": bool(delivered_order(user, product_id)), "review": present(doc) if doc else None}


@db.guarded
def write(user, product_id, body: ReviewWrite):
    order = delivered_order(user, product_id)
    if not order:
        raise HTTPException(403, "You can review a product after it has been delivered to you")
    product = db.collection("products").find_one({"_id": product_id}, {"name": 1})
    now = commerce.now()
    doc = db.collection("reviews").find_one_and_update({"user_id": user["_id"], "product_id": product_id},
        {"$set": {"rating": body.rating, "title": body.title, "body": body.body, "status": "pending", "updated_at": now,
            "author": display_name(user.get("name")), "order_number": order["number"], "product_name": (product or {}).get("name", "")},
         "$setOnInsert": {"_id": uuid4().hex, "created_at": now}}, upsert=True, return_document=True)
    return present(doc)


@db.guarded
def queue(status="pending", page=1):
    query = {"status": status} if status else {}
    counts = {s: db.collection("reviews").count_documents({"status": s}) for s in ("pending", "approved", "rejected")}
    docs = db.collection("reviews").find(query).sort("updated_at", -1).skip((page - 1) * 50).limit(50)
    return {"items": [present(doc, staff=True) for doc in docs], "total": db.collection("reviews").count_documents(query), "counts": counts}


@db.guarded
def moderate(review_id, body: Moderation):
    doc = db.collection("reviews").find_one_and_update({"_id": review_id}, {"$set": {"status": body.status, "reply": body.reply,
        "moderated_at": commerce.now()}}, return_document=True)
    if not doc:
        raise HTTPException(404, "Review not found")
    return present(doc, staff=True)
