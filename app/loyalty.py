"""Loyalty points and referrals.

Points are earned when an order is delivered, spent as a checkout discount, and
given back if that order is cancelled. Every change is a ledger entry with a
deterministic ID, so replaying an event never credits or debits twice.
"""
import secrets
from decimal import Decimal, ROUND_FLOOR

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app import mongo_repository as db

DEFAULTS = {"enabled": False, "earn_per_100": 2, "point_value": "1.00", "max_redeem_percent": 20, "min_redeem_points": 50,
    "referrals_enabled": False, "referrer_points": 100, "referee_points": 50}
ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


class LoyaltySettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = False
    earn_per_100: int = Field(default=2, ge=0, le=50, description="Points earned for every ₹100 paid")
    point_value: Decimal = Field(default=Decimal("1"), gt=0, le=100, decimal_places=2)
    max_redeem_percent: int = Field(default=20, ge=1, le=90)
    min_redeem_points: int = Field(default=50, ge=1, le=100000)
    referrals_enabled: bool = False
    referrer_points: int = Field(default=100, ge=0, le=100000)
    referee_points: int = Field(default=50, ge=0, le=100000)


class ReferralCode(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=4, max_length=16, pattern=r"^[A-Za-z0-9]+$")


def initialize():
    db.collection("loyalty_ledger").create_index([("user_id", 1), ("at", -1)])
    db.collection("users").create_index("referral_code", unique=True, partialFilterExpression={"referral_code": {"$type": "string"}})


def get(session=None):
    doc = db.collection("pages").find_one({"_id": "loyalty"}, session=session) or {}
    return {key: doc.get(key, value) for key, value in DEFAULTS.items()}


@db.guarded
def read():
    return get()


@db.guarded
def save(body: LoyaltySettings):
    data = body.model_dump()
    data["point_value"] = str(Decimal(data["point_value"]).quantize(Decimal("0.01")))
    db.collection("pages").update_one({"_id": "loyalty"}, {"$set": data}, upsert=True)
    return get()


def money(value):
    return Decimal(value).quantize(Decimal("0.01"))


def change(user_id, delta, reason, key, session, order_id=None, note=""):
    """Apply one ledger entry. Returns False when this entry was already applied.

    A debit never takes the balance below zero; a reversal that finds fewer points
    than it wants takes what is there.
    """
    from app.commerce import now
    if delta == 0:
        return False
    entry_id = f"{reason}:{key}"
    if db.collection("loyalty_ledger").find_one({"_id": entry_id}, session=session):
        return False
    if delta < 0:
        user = db.collection("users").find_one({"_id": user_id}, {"points_balance": 1}, session=session) or {}
        delta = -min(-delta, int(user.get("points_balance", 0)))
        if delta == 0:
            return False
    user = db.collection("users").find_one_and_update({"_id": user_id}, {"$inc": {"points_balance": delta}},
        return_document=ReturnDocument.AFTER, session=session)
    if not user:
        return False
    db.collection("loyalty_ledger").insert_one({"_id": entry_id, "user_id": user_id, "delta": delta, "reason": reason, "order_id": order_id,
        "note": note, "balance": user["points_balance"], "at": now()}, session=session)
    return True


def redemption(user, subtotal, session=None):
    """What the customer's points can take off this bill: (points, discount, info)."""
    config = get(session)
    balance = int((user or {}).get("points_balance", 0))
    info = {"enabled": config["enabled"], "balance": balance, "point_value": config["point_value"],
        "min_redeem_points": config["min_redeem_points"], "max_redeem_percent": config["max_redeem_percent"]}
    if not config["enabled"] or not user or balance < config["min_redeem_points"] or subtotal <= 1:
        return 0, Decimal("0"), {**info, "usable_points": 0}
    value = Decimal(config["point_value"])
    cap = min(subtotal * config["max_redeem_percent"] / 100, subtotal - 1)
    points = min(balance, int((cap / value).to_integral_value(ROUND_FLOOR)))
    if points < config["min_redeem_points"]:
        return 0, Decimal("0"), {**info, "usable_points": 0}
    return points, money(points * value), {**info, "usable_points": points}


def spend(user_id, order_id, points, session):
    """Take the points for an order. Fails if another tab already spent them."""
    if points <= 0:
        return
    from app.commerce import now
    done = db.collection("users").update_one({"_id": user_id, "points_balance": {"$gte": points}}, {"$inc": {"points_balance": -points}}, session=session)
    if not done.modified_count:
        raise HTTPException(409, "Your points balance changed. Review the latest bill before continuing.")
    balance = db.collection("users").find_one({"_id": user_id}, {"points_balance": 1}, session=session)["points_balance"]
    db.collection("loyalty_ledger").insert_one({"_id": f"redeem:{order_id}", "user_id": user_id, "delta": -points, "reason": "redeem",
        "order_id": order_id, "note": "Used at checkout", "balance": balance, "at": now()}, session=session)


def earned_for(order, config):
    paid = Decimal(order["total"]) - sum((Decimal(r["amount"]) for r in order.get("refunds", []) if r.get("status") != "failed"), Decimal("0"))
    return max(0, int((paid / 100 * config["earn_per_100"]).to_integral_value(ROUND_FLOOR)))


def on_cancel(order, session):
    """Give back points spent on an order that will not be fulfilled."""
    if order.get("points_redeemed"):
        change(order["user_id"], order["points_redeemed"], "restore", order["_id"], session, order["_id"], f"Order {order['number']} cancelled")


def on_delivered(order, session):
    if order.get("payment_method") == "replacement":
        return
    config = get(session)
    if config["enabled"]:
        points = earned_for(order, config)
        if change(order["user_id"], points, "earn", order["_id"], session, order["_id"], f"Order {order['number']}"):
            order["points_earned"] = points
    if config["referrals_enabled"]:
        reward_referral(order, config, session)


def on_refund(order_id, session):
    """After a refund on a delivered order, take back the points that part of the order earned."""
    order = db.collection("orders").find_one({"_id": order_id}, session=session)
    earned = int(order.get("points_earned", 0))
    if not earned:
        return
    config = get(session)
    keep = min(earned, earned_for(order, config))
    if keep < earned:
        count = len(order.get("refunds", []))
        if change(order["user_id"], keep - earned, "reverse", f"{order_id}:{count}", session, order_id, f"Refund on order {order['number']}"):
            db.collection("orders").update_one({"_id": order_id}, {"$set": {"points_earned": keep}}, session=session)


def reward_referral(order, config, session):
    user = db.collection("users").find_one({"_id": order["user_id"]}, session=session)
    referrer = (user or {}).get("referred_by")
    if not referrer or user.get("referral_rewarded"):
        return
    claimed = db.collection("users").update_one({"_id": user["_id"], "referral_rewarded": {"$ne": True}}, {"$set": {"referral_rewarded": True}}, session=session)
    if not claimed.modified_count:
        return
    change(user["_id"], config["referee_points"], "referral_welcome", user["_id"], session, order["_id"], "Welcome bonus for joining with a referral")
    change(referrer, config["referrer_points"], "referral", user["_id"], session, order["_id"], f"{user['name'].split()[0]} placed their first order")


def code_for(user):
    """The customer's own referral code, created the first time it is needed."""
    if user.get("referral_code"):
        return user["referral_code"]
    prefix = "".join(ch for ch in user.get("name", "").upper() if ch in ALPHABET)[:4] or "DF"
    for _ in range(8):
        code = prefix + "".join(secrets.choice(ALPHABET) for _ in range(4))
        try:
            done = db.collection("users").update_one({"_id": user["_id"], "referral_code": {"$exists": False}}, {"$set": {"referral_code": code}})
        except DuplicateKeyError:
            continue
        if done.modified_count:
            return code
        return db.collection("users").find_one({"_id": user["_id"]})["referral_code"]
    raise HTTPException(503, "Could not create a referral code. Please try again.")


def can_be_referred(user, session=None):
    if user.get("referred_by"):
        return False
    return not db.collection("orders").find_one({"user_id": user["_id"], "fulfillment_status": {"$nin": ["cancelled"]},
        "payment_status": {"$nin": ["unpaid", "cancelled"]}}, session=session)


@db.guarded
def summary(user):
    config = get()
    user = db.collection("users").find_one({"_id": user["_id"]})
    ledger = [{"delta": e["delta"], "reason": e["reason"], "note": e.get("note", ""), "balance": e["balance"], "at": e["at"].isoformat()}
        for e in db.collection("loyalty_ledger").find({"user_id": user["_id"]}).sort("at", -1).limit(25)]
    referrals = db.collection("users").count_documents({"referred_by": user["_id"]})
    return {"enabled": config["enabled"], "balance": int(user.get("points_balance", 0)), "point_value": config["point_value"],
        "earn_per_100": config["earn_per_100"], "min_redeem_points": config["min_redeem_points"], "max_redeem_percent": config["max_redeem_percent"],
        "ledger": ledger, "referrals": {"enabled": config["referrals_enabled"], "code": code_for(user) if config["referrals_enabled"] else "",
            "referrer_points": config["referrer_points"], "referee_points": config["referee_points"], "joined": referrals,
            "can_enter_code": config["referrals_enabled"] and can_be_referred(user), "referred": bool(user.get("referred_by"))}}


@db.guarded
def apply_referral(user, code):
    config = get()
    if not config["referrals_enabled"]:
        raise HTTPException(409, "Referrals aren't running right now.")
    code = code.strip().upper()
    referrer = db.collection("users").find_one({"referral_code": code})
    if not referrer:
        raise HTTPException(404, "We couldn't find that referral code. Check it with your friend.")
    if referrer["_id"] == user["_id"]:
        raise HTTPException(422, "You can't use your own referral code.")
    if not can_be_referred(user):
        raise HTTPException(409, "Referral codes can only be added before your first order.")
    done = db.collection("users").update_one({"_id": user["_id"], "referred_by": {"$exists": False}}, {"$set": {"referred_by": referrer["_id"]}})
    if not done.modified_count:
        raise HTTPException(409, "A referral code is already on your account.")
    return summary(user)

