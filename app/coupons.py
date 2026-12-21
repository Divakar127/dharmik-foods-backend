"""Promo codes: percentage or fixed discounts with dates, limits and per-customer rules.

A cart remembers one code. Every quote re-checks it, so a bill never shows an
expired discount. Uses are counted when an order is created, inside the same
transaction, and given back if that order is cancelled.
"""
from datetime import date, datetime, timezone
from decimal import ROUND_DOWN, Decimal
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app import mongo_repository as db

CODE = r"^[A-Z0-9][A-Z0-9_-]{2,23}$"
# Online payments need at least ₹1, so a discount never takes the bill below it.
MINIMUM_TOTAL = Decimal("1.00")


def now():
    return datetime.now(timezone.utc)


class CouponWrite(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    description: str = Field(default="", max_length=200)
    kind: Literal["percent", "fixed"]
    value: Decimal = Field(gt=0, le=100000, decimal_places=2)
    max_discount: Decimal | None = Field(default=None, gt=0, le=100000, decimal_places=2)
    min_subtotal: Decimal = Field(default=Decimal("0"), ge=0, le=1000000, decimal_places=2)
    starts_on: date | None = None
    ends_on: date | None = None
    usage_limit: int | None = Field(default=None, ge=1, le=1000000)
    per_customer_limit: int = Field(default=1, ge=1, le=100)
    first_order_only: bool = False
    active: bool = True

    @model_validator(mode="after")
    def sensible(self):
        if self.kind == "percent" and self.value > 90:
            raise ValueError("A percentage discount can be at most 90%")
        if self.kind == "fixed" and self.max_discount is not None:
            raise ValueError("A maximum discount only applies to percentage coupons")
        if self.starts_on and self.ends_on and self.ends_on < self.starts_on:
            raise ValueError("The end date must be on or after the start date")
        return self


class CouponCreate(CouponWrite):
    code: str = Field(min_length=3, max_length=24)

    @field_validator("code", mode="before")
    @classmethod
    def upper(cls, value):
        return value.strip().upper() if isinstance(value, str) else value

    @field_validator("code")
    @classmethod
    def pattern(cls, value):
        import re
        if not re.fullmatch(CODE, value):
            raise ValueError("Use 3–24 letters, digits, hyphens or underscores")
        return value


def initialize():
    db.collection("coupon_redemptions").create_index([("code", 1), ("user_id", 1)])
    db.collection("coupon_redemptions").create_index("order_id", unique=True)


def money(value):
    return str(Decimal(value).quantize(Decimal("0.01")))


def present(doc):
    return {"code": doc["_id"], "description": doc.get("description", ""), "kind": doc["kind"], "value": money(doc["value"]),
        "max_discount": money(doc["max_discount"]) if doc.get("max_discount") else None, "min_subtotal": money(doc.get("min_subtotal", "0")),
        "starts_on": doc.get("starts_on"), "ends_on": doc.get("ends_on"), "usage_limit": doc.get("usage_limit"),
        "per_customer_limit": doc.get("per_customer_limit", 1), "first_order_only": doc.get("first_order_only", False),
        "active": doc.get("active", True), "used_count": doc.get("used_count", 0),
        "created_at": doc["created_at"].isoformat() if doc.get("created_at") else None}


def stored(body: CouponWrite):
    data = body.model_dump(mode="json")
    for key in ("value", "max_discount", "min_subtotal"):
        if data.get(key) is not None:
            data[key] = money(data[key])
    return data


def label(coupon):
    if coupon["kind"] == "percent":
        cap = f" up to ₹{Decimal(coupon['max_discount']):,.0f}" if coupon.get("max_discount") else ""
        return f"{Decimal(coupon['value']).normalize():f}% off{cap}"
    return f"₹{Decimal(coupon['value']):,.2f} off".replace(".00 off", " off")


def evaluate(code, subtotal, user=None, session=None, order_id=None):
    """Return (discount, coupon, problem). A problem means no discount applies."""
    coupon = db.collection("coupons").find_one({"_id": code}, session=session)
    if not coupon or not coupon.get("active", True):
        return Decimal("0"), None, "This code isn't valid."
    today = date.today().isoformat()
    if coupon.get("starts_on") and today < coupon["starts_on"]:
        return Decimal("0"), coupon, f"This code starts on {coupon['starts_on']}."
    if coupon.get("ends_on") and today > coupon["ends_on"]:
        return Decimal("0"), coupon, "This code has expired."
    if coupon.get("usage_limit") is not None and coupon.get("used_count", 0) >= coupon["usage_limit"]:
        return Decimal("0"), coupon, "This code has been fully used."
    minimum = Decimal(coupon.get("min_subtotal", "0"))
    if subtotal < minimum:
        return Decimal("0"), coupon, f"Add ₹{minimum - subtotal:,.2f} more to use this code (minimum ₹{minimum:,.2f})."
    if user:
        used = list(db.collection("coupon_redemptions").find({"code": code, "user_id": user["_id"], "released": {"$ne": True}}, session=session))
        if len(used) >= coupon.get("per_customer_limit", 1):
            numbers = [o["number"] for o in db.collection("orders").find({"_id": {"$in": [u["order_id"] for u in used]}, "payment_status": "unpaid"}, {"number": 1}, session=session)]
            hint = f" Cancel unpaid order {numbers[0]} to use it again." if numbers else ""
            return Decimal("0"), coupon, "You've already used this code." + hint
        if coupon.get("first_order_only") and db.collection("orders").find_one({"user_id": user["_id"], "_id": {"$ne": order_id},
                "fulfillment_status": {"$ne": "cancelled"}}, {"_id": 1}, session=session):
            return Decimal("0"), coupon, "This code is for your first order only."
    value = Decimal(coupon["value"])
    discount = subtotal * value / 100 if coupon["kind"] == "percent" else value
    if coupon.get("max_discount"):
        discount = min(discount, Decimal(coupon["max_discount"]))
    discount = min(discount, max(Decimal("0"), subtotal - MINIMUM_TOTAL)).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
    if discount <= 0:
        return Decimal("0"), coupon, "This code doesn't reduce this bill."
    return discount, coupon, ""


def redeem(code, user, order_id, session):
    """Count a use, atomically respecting the total limit. Called inside the order transaction."""
    limit = {"$or": [{"usage_limit": None}, {"usage_limit": {"$exists": False}}, {"$expr": {"$lt": [{"$ifNull": ["$used_count", 0]}, "$usage_limit"]}}]}
    if not db.collection("coupons").update_one({"_id": code, **limit}, {"$inc": {"used_count": 1}}, session=session).modified_count:
        raise HTTPException(409, "This code has just been fully used. Remove it from your cart and try again.")
    db.collection("coupon_redemptions").insert_one({"_id": uuid4().hex, "code": code, "user_id": user["_id"], "order_id": order_id,
        "at": now(), "released": False}, session=session)


def release(order_id, session):
    redemption = db.collection("coupon_redemptions").find_one_and_update({"order_id": order_id, "released": {"$ne": True}},
        {"$set": {"released": True, "released_at": now()}}, session=session)
    if redemption:
        db.collection("coupons").update_one({"_id": redemption["code"], "used_count": {"$gt": 0}}, {"$inc": {"used_count": -1}}, session=session)


@db.guarded
def staff_list():
    return [present(doc) for doc in db.collection("coupons").find().sort("created_at", -1).limit(500)]


@db.guarded
def create(body: CouponCreate):
    if db.collection("coupons").find_one({"_id": body.code}, {"_id": 1}):
        raise HTTPException(409, "A coupon with this code already exists")
    doc = {"_id": body.code, **stored(CouponWrite.model_validate(body.model_dump(exclude={"code"}))), "used_count": 0, "created_at": now()}
    db.collection("coupons").insert_one(doc)
    return present(doc)


@db.guarded
def update(code, body: CouponWrite):
    doc = db.collection("coupons").find_one_and_update({"_id": code}, {"$set": {**stored(body), "updated_at": now()}}, return_document=True)
    if not doc:
        raise HTTPException(404, "Coupon not found")
    return present(doc)
