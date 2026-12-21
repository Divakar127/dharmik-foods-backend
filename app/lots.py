"""Batch (lot) inventory with first-expiry-first-out allocation.

A product without lots keeps its single stock count, exactly as before. Once a lot
is received for a product, that product is lot-managed: its stock and best-before
date are derived from its unexpired lots, paid orders draw from the lot that
expires first, and each order line records the lots it drew from so a recalled
batch can be traced to the customers who received it.
"""
import re
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app import mongo_repository as db


def today():
    return date.today().isoformat()


def now():
    return datetime.now(timezone.utc)


class LotReceive(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    lot_code: str = Field(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")
    quantity: int = Field(gt=0, le=1000000)
    best_before: date | None = None
    location: str = Field(default="", max_length=60)
    supplier: str = Field(default="", max_length=120)
    note: str = Field(default="", max_length=300)


class LotAdjust(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    quantity: int = Field(ge=0, le=1000000)
    reason: str = Field(min_length=3, max_length=300)


def initialize():
    db.collection("lots").create_index([("product_id", 1), ("lot_code_key", 1)], unique=True, name="unique_lot_code")
    db.collection("lots").create_index([("product_id", 1), ("best_before", 1)], name="fefo")
    db.collection("lots").create_index([("quantity", 1), ("best_before", 1)], name="expiry_watch")


def tracked(product_id, session=None):
    return db.collection("lots").find_one({"product_id": product_id}, {"_id": 1}, session=session) is not None


def usable(lot):
    return lot["quantity"] > 0 and (not lot.get("best_before") or lot["best_before"] >= today())


def fefo(lots):
    # Earliest best-before first; undated lots (non-food) last; then oldest receipt.
    return sorted(lots, key=lambda lot: (lot.get("best_before") is None, lot.get("best_before") or "", lot["received_at"]))


def refresh(product_id, session, action="lot_stock_refreshed"):
    """Derive a lot-managed product's stock and best-before date from its unexpired lots."""
    lots = [lot for lot in db.collection("lots").find({"product_id": product_id, "quantity": {"$gt": 0}}, session=session) if usable(lot)]
    stock = sum(lot["quantity"] for lot in lots)
    dates = sorted(lot["best_before"] for lot in lots if lot.get("best_before"))
    best_before = dates[0] if dates else None
    product = db.collection("products").find_one({"_id": product_id}, {"stock": 1, "best_before": 1}, session=session)
    if product and (product.get("stock"), product.get("best_before")) != (stock, best_before):
        db.collection("products").update_one({"_id": product_id}, {"$set": {"stock": stock, "best_before": best_before, "updated_at": now()},
            "$inc": {"version": 1}}, session=session)
        db.event(product_id, action, session)


def allocatable(product_id, quantity, session=None):
    product = db.collection("products").find_one({"_id": product_id}, session=session)
    if not product or not db.decode(product)["available"]:
        return False
    if not tracked(product_id, session):
        return product["stock"] >= quantity
    return sum(lot["quantity"] for lot in db.collection("lots").find({"product_id": product_id, "quantity": {"$gt": 0}}, session=session) if usable(lot)) >= quantity


def allocate(product_id, quantity, session, action="paid_order_allocation"):
    """Take stock for an order line. Returns the lots drawn from ([] when not lot-managed)."""
    if not tracked(product_id, session):
        result = db.collection("products").update_one({"_id": product_id, "stock": {"$gte": quantity}},
            {"$inc": {"stock": -quantity, "version": 1}}, session=session)
        if not result.modified_count:
            raise HTTPException(409, "Not enough stock to allocate this order")
        db.event(product_id, action, session)
        return []
    remaining, taken = quantity, []
    for lot in fefo([lot for lot in db.collection("lots").find({"product_id": product_id, "quantity": {"$gt": 0}}, session=session) if usable(lot)]):
        if not remaining:
            break
        take = min(lot["quantity"], remaining)
        db.collection("lots").update_one({"_id": lot["_id"]}, {"$inc": {"quantity": -take}}, session=session)
        taken.append({"lot_id": lot["_id"], "lot_code": lot["lot_code"], "best_before": lot.get("best_before"), "quantity": take})
        remaining -= take
    if remaining:
        raise HTTPException(409, "Not enough unexpired stock to allocate this order")
    refresh(product_id, session, action)
    return taken


def release(product_id, quantity, allocations, session, action="order_stock_released"):
    """Return stock from a cancelled order or restocked return to where it came from."""
    if quantity <= 0:
        return
    remaining = quantity
    for part in allocations or []:
        if not remaining:
            break
        back = min(part["quantity"], remaining)
        if db.collection("lots").update_one({"_id": part["lot_id"]}, {"$inc": {"quantity": back}}, session=session).matched_count:
            remaining -= back
    if allocations or tracked(product_id, session):
        if remaining:
            # The original lot is gone; keep the units in a clearly labelled lot.
            receive_into(product_id, "RETURNED", remaining, None, session)
        refresh(product_id, session, action)
    else:
        db.collection("products").update_one({"_id": product_id}, {"$inc": {"stock": quantity, "version": 1}}, session=session)
        db.event(product_id, action, session)


def receive_into(product_id, lot_code, quantity, best_before, session, location="", supplier="", note=""):
    key = lot_code.casefold()
    existing = db.collection("lots").find_one({"product_id": product_id, "lot_code_key": key}, session=session)
    if existing:
        if existing.get("best_before") != best_before:
            raise HTTPException(409, f"Lot {lot_code} already exists with a different best-before date")
        db.collection("lots").update_one({"_id": existing["_id"]}, {"$inc": {"quantity": quantity, "received_quantity": quantity},
            "$push": {"movements": {"at": now(), "change": quantity, "reason": note or "Received"}}}, session=session)
        return existing["_id"]
    ident = uuid4().hex
    db.collection("lots").insert_one({"_id": ident, "product_id": product_id, "lot_code": lot_code, "lot_code_key": key,
        "quantity": quantity, "received_quantity": quantity, "best_before": best_before, "location": location, "supplier": supplier,
        "received_at": now(), "movements": [{"at": now(), "change": quantity, "reason": note or "Received"}]}, session=session)
    return ident


def present(lot):
    expired = bool(lot.get("best_before") and lot["best_before"] < today())
    return {"id": lot["_id"], "product_id": lot["product_id"], "lot_code": lot["lot_code"], "quantity": lot["quantity"],
        "received_quantity": lot.get("received_quantity", lot["quantity"]), "best_before": lot.get("best_before"),
        "location": lot.get("location", ""), "supplier": lot.get("supplier", ""), "received_at": lot["received_at"].isoformat(),
        "expired": expired, "written_off": lot.get("written_off", 0),
        "movements": [{**m, "at": m["at"].isoformat()} for m in lot.get("movements", [])][-20:]}


@db.guarded
def receive(product_id, body: LotReceive):
    def commit(session):
        product = db.collection("products").find_one({"_id": product_id}, session=session)
        if not product:
            raise HTTPException(404, "Product not found")
        if not tracked(product_id, session) and product.get("stock", 0) > 0:
            # Keep existing untracked stock as an opening lot so nothing is lost on conversion.
            receive_into(product_id, "OPENING", product["stock"], product.get("best_before"), session, product.get("location", ""), "",
                "Stock on hand when lot tracking started")
        best = body.best_before.isoformat() if body.best_before else None
        receive_into(product_id, body.lot_code, body.quantity, best, session, body.location or product.get("location", ""), body.supplier, body.note or "Received")
        refresh(product_id, session, "lot_received")
        return lots_for(product_id, session)
    return db.transaction(commit)


@db.guarded
def adjust(lot_id, body: LotAdjust):
    def commit(session):
        lot = db.collection("lots").find_one({"_id": lot_id}, session=session)
        if not lot:
            raise HTTPException(404, "Lot not found")
        change = body.quantity - lot["quantity"]
        if change:
            db.collection("lots").update_one({"_id": lot_id}, {"$set": {"quantity": body.quantity},
                "$push": {"movements": {"at": now(), "change": change, "reason": body.reason}}}, session=session)
            refresh(lot["product_id"], session, "lot_adjusted")
        return lots_for(lot["product_id"], session)
    return db.transaction(commit)


def lots_for(product_id, session=None):
    lots = list(db.collection("lots").find({"product_id": product_id}, session=session))
    return {"product_id": product_id, "tracked": bool(lots), "items": [present(lot) for lot in fefo(lots)]}


@db.guarded
def list_lots(product_id):
    return lots_for(product_id)


@db.guarded
def write_off_expired():
    """Zero every expired lot that still holds units, recording the write-off."""
    affected, units = set(), 0
    def commit(session):
        nonlocal units
        for lot in db.collection("lots").find({"quantity": {"$gt": 0}, "best_before": {"$lt": today(), "$ne": None}}, session=session):
            db.collection("lots").update_one({"_id": lot["_id"]}, {"$set": {"quantity": 0}, "$inc": {"written_off": lot["quantity"]},
                "$push": {"movements": {"at": now(), "change": -lot["quantity"], "reason": "Expired: written off"}}}, session=session)
            affected.add(lot["product_id"])
            units += lot["quantity"]
        for product_id in affected:
            refresh(product_id, session, "expired_lots_written_off")
    db.transaction(commit)
    return {"products": len(affected), "units": units}


@db.guarded
def sweep():
    """Re-derive stock for lot-managed products, so lots that expired overnight stop being sold."""
    for product_id in db.collection("lots").distinct("product_id"):
        db.transaction(lambda session, pid=product_id: refresh(pid, session, "lot_expired"))


@db.guarded
def alerts(expiring_days=30):
    soon = (date.today() + timedelta(days=expiring_days)).isoformat()
    products = {p["_id"]: p for p in db.collection("products").find({}, {"name": 1, "sku": 1, "stock": 1, "low_stock_threshold": 1,
        "status": 1, "force_sold_out": 1, "best_before": 1, "location": 1})}
    low, out = [], []
    for p in products.values():
        if p.get("status") != "published" or p.get("force_sold_out"):
            continue
        row = {"product_id": p["_id"], "name": p["name"], "sku": p["sku"], "stock": p["stock"], "threshold": p.get("low_stock_threshold", 10), "location": p.get("location", "")}
        if p["stock"] <= 0:
            out.append(row)
        elif p["stock"] <= row["threshold"]:
            low.append(row)
    expiring, expired = [], []
    for lot in db.collection("lots").find({"quantity": {"$gt": 0}, "best_before": {"$ne": None, "$lte": soon}}).sort("best_before", 1):
        product = products.get(lot["product_id"], {})
        row = {"lot_id": lot["_id"], "product_id": lot["product_id"], "name": product.get("name", f"Product #{lot['product_id']}"),
            "sku": product.get("sku", ""), "lot_code": lot["lot_code"], "quantity": lot["quantity"], "best_before": lot["best_before"]}
        (expired if lot["best_before"] < today() else expiring).append(row)
    # Products not on lots can still carry a best-before date that is close.
    lotted = set(db.collection("lots").distinct("product_id"))
    for p in products.values():
        if p["_id"] not in lotted and p.get("best_before") and p["best_before"] <= soon and p.get("stock", 0) > 0:
            row = {"lot_id": None, "product_id": p["_id"], "name": p["name"], "sku": p["sku"], "lot_code": "", "quantity": p["stock"], "best_before": p["best_before"]}
            (expired if p["best_before"] < today() else expiring).append(row)
    low.sort(key=lambda r: r["stock"])
    return {"low_stock": low, "out_of_stock": out, "expiring": sorted(expiring, key=lambda r: r["best_before"]),
        "expired": sorted(expired, key=lambda r: r["best_before"]), "expiring_days": expiring_days,
        "count": len(low) + len(out) + len(expiring) + len(expired)}


def trace(lot_id):
    """Customers who received units from a lot: for recalls."""
    lot = db.collection("lots").find_one({"_id": lot_id})
    if not lot:
        raise HTTPException(404, "Lot not found")
    orders = []
    for order in db.collection("orders").find({"items.lots.lot_id": lot_id}).sort("created_at", -1):
        units = sum(part["quantity"] for line in order["items"] for part in line.get("lots", []) if part["lot_id"] == lot_id)
        orders.append({"id": order["_id"], "number": order["number"], "customer": order["customer"]["name"],
            "phone": order["customer"].get("phone", ""), "units": units, "fulfillment_status": order.get("fulfillment_status")})
    return {"lot": present(lot), "orders": orders}


def valid_id(value):
    return bool(re.fullmatch(r"[a-f0-9]{32}", value or ""))
