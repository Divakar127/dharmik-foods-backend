"""Combo packs and gift boxes: a set of products that costs less when bought together.

A combo is not a product of its own. Adding one puts its products in the cart, and
every quote works out how many complete sets the cart holds. Stock, lots, best-before
dates and returns therefore stay with the real products, and removing one of them
simply removes the saving.
"""
from datetime import datetime, timezone
from decimal import ROUND_DOWN, Decimal
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from pymongo import ReturnDocument

from app import mongo_repository as db

MAX_COMBOS = 100


class ComboItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    product_id: int = Field(gt=0)
    quantity: int = Field(default=1, ge=1, le=20)


class ComboWrite(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=3, max_length=80)
    description: str = Field(default="", max_length=400)
    kind: Literal["combo", "gift"] = "combo"
    occasion: str = Field(default="", max_length=60)
    items: list[ComboItem] = Field(min_length=1, max_length=12)
    saving_percent: int = Field(ge=1, le=50)
    active: bool = False

    @model_validator(mode="after")
    def a_real_set(self):
        ids = [item.product_id for item in self.items]
        if len(ids) != len(set(ids)):
            raise ValueError("Each product can appear once. Change its quantity instead.")
        if sum(item.quantity for item in self.items) < 2:
            raise ValueError("A combo needs at least two items")
        return self


class ComboUpdate(ComboWrite):
    version: int = Field(ge=1)


class ComboAdd(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=0)


def now():
    return datetime.now(timezone.utc)


def initialize():
    db.collection("combos").create_index([("active", 1), ("created_at", -1)])


def money(value):
    return str(Decimal(value).quantize(Decimal("0.01")))


def set_value(combo, prices):
    """(regular price, saving) of one complete set, at today's prices."""
    regular = sum((Decimal(str(prices[i["product_id"]])) * i["quantity"] for i in combo["items"]), Decimal("0"))
    return regular, (regular * combo["saving_percent"] / 100).quantize(Decimal("0.01"), rounding=ROUND_DOWN)


def savings(lines, session=None):
    """Combo savings for cart lines {product_id: (quantity, price)}: (total, applied sets).

    Each unit counts towards one set only. The set that saves most is matched first.
    """
    if not lines:
        return Decimal("0"), []
    prices = {ident: price for ident, (_, price) in lines.items()}
    left = {ident: quantity for ident, (quantity, _) in lines.items()}
    found = [c for c in db.collection("combos").find({"active": True}, session=session) if all(i["product_id"] in prices for i in c["items"])]
    ranked = sorted(((set_value(c, prices)[1], c) for c in found), key=lambda pair: (-pair[0], pair[1]["_id"]))
    total, applied = Decimal("0"), []
    for saving, combo in ranked:
        sets = min(left[i["product_id"]] // i["quantity"] for i in combo["items"])
        if not sets or saving <= 0:
            continue
        for item in combo["items"]:
            left[item["product_id"]] -= sets * item["quantity"]
        total += saving * sets
        applied.append({"id": combo["_id"], "name": combo["name"], "sets": sets, "discount": money(saving * sets)})
    return total, applied


def view(combos, staff=False):
    """Combos with live product details. Shoppers never see one with an unpublished product."""
    ids = {i["product_id"] for c in combos for i in c["items"]}
    products = {doc["_id"]: db.decode(doc) for doc in db.collection("products").find({"_id": {"$in": list(ids)}})} if ids else {}
    result = []
    for combo in combos:
        rows = []
        for item in combo["items"]:
            product = products.get(item["product_id"])
            on_sale = bool(product and product["status"] == "published")
            rows.append({"product_id": item["product_id"], "quantity": item["quantity"], "name": product["name"] if product else "Deleted product",
                "pack_size": product["pack_size"] if product else "", "image_url": product["image_url"] if product else "",
                "price": money(product["price"]) if product else "0.00", "published": on_sale,
                "available": bool(on_sale and product["available"] and product["stock"] >= item["quantity"])})
        published = all(row["published"] for row in rows)
        if not published and not staff:
            continue
        regular, saving = set_value(combo, {row["product_id"]: row["price"] for row in rows})
        entry = {"id": combo["_id"], "name": combo["name"], "description": combo.get("description", ""), "kind": combo["kind"],
            "occasion": combo.get("occasion", ""), "saving_percent": combo["saving_percent"], "items": rows,
            "regular_price": money(regular), "saving": money(saving), "price": money(regular - saving),
            "available": all(row["available"] for row in rows)}
        if staff:
            entry |= {"active": combo["active"], "version": combo["version"], "visible": bool(combo["active"] and published)}
        result.append(entry)
    return result


@db.guarded
def public():
    return {"items": view(list(db.collection("combos").find({"active": True}).sort("created_at", -1).limit(MAX_COMBOS)))}


@db.guarded
def add_to_cart(user, token, ident, body: ComboAdd):
    """Put one complete set in the cart, or nothing at all."""
    from app import commerce
    key = commerce.cart_key(user, token)

    def commit(session):
        combo = db.collection("combos").find_one({"_id": ident, "active": True}, session=session)
        if not combo:
            raise HTTPException(404, "This combo is no longer available")
        cart = commerce.load_cart(key, session)
        if cart["version"] != body.version:
            raise HTTPException(409, "Your cart changed in another tab. Refresh it and try again.")
        quantities = {i["product_id"]: i["quantity"] for i in cart["items"]}
        for item in combo["items"]:
            doc = db.collection("products").find_one({"_id": item["product_id"], "status": "published"}, session=session)
            product = db.decode(doc) if doc else None
            want = quantities.get(item["product_id"], 0) + item["quantity"]
            if not product or not product["available"] or product["stock"] < want:
                raise HTTPException(409, f"There isn't enough {product['name'] if product else 'stock'} left for this combo.")
            if want > 99:
                raise HTTPException(422, "Your cart can hold at most 99 of one product")
            quantities[item["product_id"]] = want
        if len(quantities) > 50:
            raise HTTPException(422, "Your cart can contain at most 50 different products")
        cart["items"] = [{"product_id": k, "quantity": v} for k, v in quantities.items()]
        commerce.save_cart(cart, session)
        return commerce.quote(cart, session, user)
    return db.transaction(commit)


# Staff ------------------------------------------------------------------------

def check_products(body):
    ids = [item.product_id for item in body.items]
    known = {doc["_id"] for doc in db.collection("products").find({"_id": {"$in": ids}}, {"_id": 1})}
    if missing := [str(i) for i in ids if i not in known]:
        raise HTTPException(422, f"Product #{', #'.join(missing)} doesn't exist")


@db.guarded
def staff_list():
    return view(list(db.collection("combos").find().sort("created_at", -1).limit(MAX_COMBOS)), staff=True)


@db.guarded
def create(body: ComboWrite):
    check_products(body)
    if db.collection("combos").count_documents({}) >= MAX_COMBOS:
        raise HTTPException(409, f"You can keep up to {MAX_COMBOS} combos. Delete one first.")
    doc = {"_id": uuid4().hex, **body.model_dump(), "version": 1, "created_at": now(), "updated_at": now()}
    db.collection("combos").insert_one(doc)
    return view([doc], staff=True)[0]


@db.guarded
def update(ident, body: ComboUpdate):
    check_products(body)
    doc = db.collection("combos").find_one_and_update({"_id": ident, "version": body.version},
        {"$set": {**body.model_dump(exclude={"version"}), "updated_at": now()}, "$inc": {"version": 1}}, return_document=ReturnDocument.AFTER)
    if not doc:
        if db.collection("combos").find_one({"_id": ident}, {"_id": 1}):
            raise HTTPException(409, "Someone else changed this combo. Reload it before saving.")
        raise HTTPException(404, "Combo not found")
    return view([doc], staff=True)[0]


@db.guarded
def delete(ident):
    if not db.collection("combos").delete_one({"_id": ident}).deleted_count:
        raise HTTPException(404, "Combo not found")
