"""Buy again, regular-order reminders and abandoned-cart reminders.

Nothing here charges a customer. A regular order is a reminder the customer asked
for; the abandoned-cart reminder goes only to customers who opted in to WhatsApp
updates, at most once per cart change and once per few days.
"""
from datetime import timedelta
from uuid import uuid4

from fastapi import HTTPException
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from pymongo import ReturnDocument

from app import mongo_repository as db
from app.core.config import settings

DEFAULTS = {"cart_enabled": False, "cart_delay_hours": 3, "cart_quiet_days": 3}
EVERY = (7, 14, 30, 45, 60)
ACTIVE_ORDER = {"fulfillment_status": {"$nin": ["cancelled", "on_hold", "returned_to_origin"]}}


class ReminderSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cart_enabled: bool = False
    cart_delay_hours: int = Field(default=3, ge=1, le=72)
    cart_quiet_days: int = Field(default=3, ge=1, le=30)


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid")
    whatsapp_updates: bool


class RepeatPlanCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    every_days: Literal[7, 14, 30, 45, 60]


class Reorder(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=0)


def initialize():
    db.collection("repeat_plans").create_index([("active", 1), ("next_at", 1)])
    db.collection("repeat_plans").create_index("user_id")
    db.collection("message_log").create_index([("kind", 1), ("at", -1)])
    db.collection("carts").create_index([("updated_at", 1)])


def get(session=None):
    doc = db.collection("pages").find_one({"_id": "reminders"}, session=session) or {}
    return {key: doc.get(key, value) for key, value in DEFAULTS.items()}


@db.guarded
def read():
    from app import messaging, commerce
    since = commerce.now() - timedelta(days=30)
    sent = db.collection("message_log").count_documents({"kind": "cart", "status": "sent", "at": {"$gte": since}})
    recovered = db.collection("orders").count_documents({"recovered_from_reminder": True, "created_at": {"$gte": since}})
    return {**get(), "cart_template_ready": messaging.configured(settings.whatsapp_cart_template),
        "repeat_template_ready": messaging.configured(settings.whatsapp_repeat_template),
        "opted_in_customers": db.collection("users").count_documents({"whatsapp_updates": True}),
        "active_repeat_plans": db.collection("repeat_plans").count_documents({"active": True}),
        "last_30_days": {"cart_reminders_sent": sent, "orders_recovered": recovered,
            "repeat_reminders_sent": db.collection("message_log").count_documents({"kind": "repeat", "status": "sent", "at": {"$gte": since}})}}


@db.guarded
def save(body: ReminderSettings):
    db.collection("pages").update_one({"_id": "reminders"}, {"$set": body.model_dump()}, upsert=True)
    return read()


# Customer preferences ---------------------------------------------------------

@db.guarded
def preferences(user):
    return {"whatsapp_updates": bool(user.get("whatsapp_updates")), "phone": user.get("phone", "")}


@db.guarded
def set_preferences(user, body: Preferences):
    from app import commerce
    if body.whatsapp_updates and not user.get("phone"):
        raise HTTPException(422, "Add a phone number to your account to get WhatsApp updates")
    db.collection("users").update_one({"_id": user["_id"]}, {"$set": {"whatsapp_updates": body.whatsapp_updates,
        "whatsapp_updates_changed_at": commerce.now()}})
    return {"whatsapp_updates": body.whatsapp_updates, "phone": user.get("phone", "")}


# Buy again --------------------------------------------------------------------

@db.guarded
def reorder(user, order_id, body: Reorder):
    """Put a past order's items that are still on sale back in the cart."""
    from app import commerce
    order = db.collection("orders").find_one({"_id": order_id, "user_id": user["_id"]})
    if not order:
        raise HTTPException(404, "Order not found")
    def commit(session):
        cart = commerce.load_cart(commerce.cart_key(user, ""), session)
        if cart["version"] != body.version:
            raise HTTPException(409, "Your cart changed in another tab. Refresh it and try again.")
        quantities = {i["product_id"]: i["quantity"] for i in cart["items"]}
        added, skipped = [], []
        for line in order["items"]:
            doc = db.collection("products").find_one({"_id": line["product_id"], "status": "published"}, session=session)
            product = db.decode(doc) if doc else None
            if not product or not product["available"]:
                skipped.append(line["name"])
                continue
            want = min(99, quantities.get(line["product_id"], 0) + line["quantity"])
            have = min(want, product["stock"])
            if have <= quantities.get(line["product_id"], 0):
                skipped.append(line["name"])
                continue
            quantities[line["product_id"]] = have
            added.append(line["name"] if have == want else f"{line['name']} (only {have - (want - line['quantity'])} available)")
        if len(quantities) > 50:
            raise HTTPException(422, "Your cart can contain at most 50 different products")
        if added:
            cart["items"] = [{"product_id": k, "quantity": v} for k, v in quantities.items()]
            commerce.save_cart(cart, session)
        return {"cart": commerce.quote(cart, session, user), "added": added, "skipped": skipped}
    return db.transaction(commit)


@db.guarded
def buy_again(user, limit=12):
    """Products from the customer's past orders that are on sale now, most recent first."""
    seen, ids = set(), []
    for order in db.collection("orders").find({"user_id": user["_id"], **ACTIVE_ORDER}, {"items.product_id": 1}).sort("created_at", -1).limit(30):
        for line in order["items"]:
            if line["product_id"] not in seen:
                seen.add(line["product_id"])
                ids.append(line["product_id"])
    found = {doc["_id"]: db.decode(doc) for doc in db.collection("products").find({"_id": {"$in": ids}, "status": "published"})}
    items = [found[i] for i in ids if i in found and found[i]["available"]][:limit]
    from app import reviews
    reviews.attach(items)
    return {"items": items}


# Regular-order reminders ------------------------------------------------------

def present_plan(plan):
    return {"id": plan["_id"], "order_id": plan["order_id"], "order_number": plan["order_number"], "every_days": plan["every_days"],
        "next_at": plan["next_at"].isoformat(), "active": plan["active"], "item_count": plan["item_count"], "summary": plan["summary"],
        "last_sent_at": plan["last_sent_at"].isoformat() if plan.get("last_sent_at") else None}


@db.guarded
def plans(user):
    from app import commerce
    items = [present_plan(p) for p in db.collection("repeat_plans").find({"user_id": user["_id"], "active": True}).sort("next_at", 1)]
    current = commerce.now().isoformat()
    return {"items": items, "due": [p for p in items if p["next_at"] <= current], "every": list(EVERY)}


@db.guarded
def create_plan(user, order_id, body: RepeatPlanCreate):
    from app import commerce
    order = db.collection("orders").find_one({"_id": order_id, "user_id": user["_id"], **ACTIVE_ORDER})
    if not order:
        raise HTTPException(404, "Only confirmed orders can be set to repeat")
    if order.get("payment_method") == "replacement":
        raise HTTPException(422, "A replacement order can't be set to repeat")
    if db.collection("repeat_plans").count_documents({"user_id": user["_id"], "active": True}) >= 10:
        raise HTTPException(409, "You can keep up to 10 regular orders. Stop one first.")
    names = [line["name"] for line in order["items"]]
    plan = {"_id": uuid4().hex, "user_id": user["_id"], "order_id": order_id, "order_number": order["number"], "every_days": body.every_days,
        "next_at": commerce.now() + timedelta(days=body.every_days), "active": True, "created_at": commerce.now(),
        "item_count": sum(line["quantity"] for line in order["items"]),
        "summary": ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")}
    existing = db.collection("repeat_plans").find_one_and_update({"user_id": user["_id"], "order_id": order_id, "active": True},
        {"$set": {"every_days": body.every_days, "next_at": plan["next_at"]}}, return_document=ReturnDocument.AFTER)
    if existing:
        return present_plan(existing)
    db.collection("repeat_plans").insert_one(plan)
    return present_plan(plan)


@db.guarded
def stop_plan(user, plan_id):
    done = db.collection("repeat_plans").update_one({"_id": plan_id, "user_id": user["_id"], "active": True}, {"$set": {"active": False}})
    if not done.matched_count:
        raise HTTPException(404, "Regular order not found")
    return plans(user)


# Background sending -----------------------------------------------------------

def first_name(user):
    return (user.get("name") or "there").split()[0][:40]


def log(kind, user_id, status, ref, message_id="", error=""):
    from app import commerce
    db.collection("message_log").insert_one({"_id": uuid4().hex, "kind": kind, "user_id": user_id, "ref": ref, "status": status,
        "message_id": message_id, "error": error, "at": commerce.now()})


def send_due_plans(limit=200):
    from app import commerce, messaging
    current = commerce.now()
    for plan in db.collection("repeat_plans").find({"active": True, "next_at": {"$lte": current}}).limit(limit):
        # Claim the plan first so a slow send can't be repeated by another worker.
        claimed = db.collection("repeat_plans").update_one({"_id": plan["_id"], "next_at": plan["next_at"]},
            {"$set": {"next_at": current + timedelta(days=plan["every_days"]), "last_sent_at": current}})
        if not claimed.modified_count:
            continue
        user = db.collection("users").find_one({"_id": plan["user_id"]})
        if not user or not user.get("phone") or not messaging.configured(settings.whatsapp_repeat_template):
            continue  # The reminder still shows as due on the customer's account page.
        try:
            message_id = messaging.send_template(user["phone"], settings.whatsapp_repeat_template,
                [first_name(user), plan["summary"], plan["order_number"]], f"orders/{plan['order_id']}")
            log("repeat", user["_id"], "sent", plan["_id"], message_id)
        except messaging.NotSent as error:
            log("repeat", user["_id"], "failed", plan["_id"], error=str(error))


def send_cart_reminders(limit=200):
    from app import commerce, messaging
    config = get()
    if not config["cart_enabled"] or not messaging.configured(settings.whatsapp_cart_template):
        return
    current = commerce.now()
    quiet = current - timedelta(days=config["cart_quiet_days"])
    carts = db.collection("carts").find({"_id": {"$regex": "^user:"}, "items.0": {"$exists": True},
        "updated_at": {"$lte": current - timedelta(hours=config["cart_delay_hours"]), "$gte": current - timedelta(days=7)},
        "expires_at": {"$gt": current}}).limit(limit)
    for cart in carts:
        if cart.get("reminded_version") == cart["version"]:
            continue
        user = db.collection("users").find_one({"_id": cart["_id"][5:]})
        if not user or not user.get("whatsapp_updates") or not user.get("phone"):
            continue
        if user.get("last_cart_reminder_at") and user["last_cart_reminder_at"].replace(tzinfo=current.tzinfo) > quiet:
            continue
        # Mark first: if the request times out we would rather miss one reminder than send two.
        claimed = db.collection("carts").update_one({"_id": cart["_id"], "version": cart["version"], "reminded_version": {"$ne": cart["version"]}},
            {"$set": {"reminded_version": cart["version"], "reminded_at": current}})
        if not claimed.modified_count:
            continue
        db.collection("users").update_one({"_id": user["_id"]}, {"$set": {"last_cart_reminder_at": current}})
        summary = commerce.quote(cart, user=user)
        if not summary["can_checkout"]:
            continue
        try:
            message_id = messaging.send_template(user["phone"], settings.whatsapp_cart_template,
                [first_name(user), summary["item_count"], f"₹{summary['total']}"], "cart")
            log("cart", user["_id"], "sent", cart["_id"], message_id)
        except messaging.NotSent as error:
            log("cart", user["_id"], "failed", cart["_id"], error=str(error))


def run():
    send_due_plans()
    send_cart_reminders()


def recovered(cart):
    """True when an order comes from a cart we reminded the customer about in the last week."""
    from app import commerce
    at = cart.get("reminded_at")
    return bool(at and at.replace(tzinfo=commerce.now().tzinfo) > commerce.now() - timedelta(days=7))


def release_unpaid(hours=2, limit=100):
    """Cancel online orders left unpaid for hours that hold loyalty points or a delivery slot.

    A payment that still arrives later is accepted by app.payments and sent to staff review.
    """
    from app import commerce, fulfillment
    cutoff = commerce.now() - timedelta(hours=hours)
    stale = db.collection("orders").find({"payment_status": "unpaid", "fulfillment_status": "on_hold", "created_at": {"$lt": cutoff},
        "$or": [{"points_redeemed": {"$gt": 0}}, {"delivery_slot.released": {"$ne": True}, "delivery_slot": {"$exists": True}}]}, {"_id": 1}).limit(limit)
    for row in stale:
        def commit(session, order_id=row["_id"]):
            order = db.collection("orders").find_one({"_id": order_id, "payment_status": "unpaid", "fulfillment_status": "on_hold"}, session=session)
            if order:
                fulfillment.apply(order, "cancelled", "Payment was not completed in time", "system", session)
        db.transaction(commit)
