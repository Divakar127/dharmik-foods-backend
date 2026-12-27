"""Customer returns and replacements for delivered orders.

A customer asks within the return window, choosing items, a reason and whether
they want a refund or a replacement. Staff approve or reject, optionally mark
the goods received (and restock them), then refund — through Razorpay, or by
recording a manual transfer for cash-on-delivery — or send a free replacement
order that draws stock like any other order.
"""
from decimal import Decimal
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app import commerce, mongo_repository as db
from app.core.actor import current_actor, for_customers

Reason = Literal["damaged", "wrong_item", "expired", "quality", "missing_item", "other"]
REASONS = {"damaged": "Arrived damaged", "wrong_item": "Wrong item sent", "expired": "Expired or near expiry",
    "quality": "Quality not as expected", "missing_item": "Item missing from parcel", "other": "Other"}
NEXT = {"requested": {"approve", "reject"}, "approved": {"receive", "refund", "replace", "reject"},
    "received": {"refund", "replace"}, "rejected": set(), "refunded": set(), "replaced": set()}


class ReturnLine(BaseModel):
    model_config = ConfigDict(extra="forbid")
    product_id: int = Field(gt=0)
    quantity: int = Field(gt=0, le=99)


class ReturnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    items: list[ReturnLine] = Field(min_length=1, max_length=50)
    reason: Reason
    details: str = Field(min_length=5, max_length=1000)
    resolution: Literal["refund", "replacement"]


class ReturnAction(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    action: Literal["approve", "reject", "receive", "refund", "replace"]
    from_status: str = Field(max_length=20)
    note: str = Field(default="", max_length=500)
    restock: bool = False
    refund_amount: Decimal | None = Field(default=None, gt=0, le=1000000, decimal_places=2)
    reference: str = Field(default="", max_length=120)


def initialize():
    db.collection("returns").create_index([("order_id", 1), ("created_at", -1)])
    db.collection("returns").create_index([("status", 1), ("created_at", -1)])
    db.collection("returns").create_index("number", unique=True)


def iso(value):
    return value.isoformat() if hasattr(value, "isoformat") else value


def present(doc, staff=False):
    view = {"id": doc["_id"], "number": doc["number"], "order_id": doc["order_id"], "order_number": doc["order_number"],
        "status": doc["status"], "reason": doc["reason"], "reason_label": REASONS[doc["reason"]], "details": doc["details"],
        "resolution": doc["resolution"], "items": doc["items"], "refund_amount": doc["refund_amount"],
        "created_at": iso(doc["created_at"]), "replacement_order_number": doc.get("replacement_order_number", ""),
        "events": [{**(e if staff else for_customers(e)), "at": iso(e["at"])} for e in doc.get("events", [])]}
    if staff:
        view.update(customer=doc.get("customer", {}), payment_method=doc.get("payment_method", "online"),
            next_actions=sorted(NEXT[doc["status"]]), restocked=doc.get("restocked", False))
    return view


def already_requested(order_id, session):
    counts = {}
    for doc in db.collection("returns").find({"order_id": order_id, "status": {"$ne": "rejected"}}, session=session):
        for line in doc["items"]:
            counts[line["product_id"]] = counts.get(line["product_id"], 0) + line["quantity"]
    return counts


def value_of(order, lines):
    """Refund value of returned lines, sharing any order discount proportionally."""
    subtotal = Decimal(order["subtotal"])
    paid_ratio = Decimal(order["total"]) / subtotal if subtotal else Decimal("1")
    gross = sum((Decimal(line["unit_price"]) * line["quantity"] for line in lines), Decimal("0"))
    return (gross * paid_ratio).quantize(Decimal("0.01"))


@db.guarded
def request(user, order_id, body: ReturnRequest):
    def commit(session):
        order = db.collection("orders").find_one({"_id": order_id, "user_id": user["_id"]}, session=session)
        if not order:
            raise HTTPException(404, "Order not found")
        from app import fulfillment
        if not fulfillment.customer_actions(order)["can_return"]:
            raise HTTPException(409, "Returns for this order are closed. Contact us if something is wrong.")
        ordered = {line["product_id"]: line for line in order["items"]}
        done = already_requested(order_id, session)
        lines, seen = [], set()
        for item in body.items:
            line = ordered.get(item.product_id)
            if not line or item.product_id in seen:
                raise HTTPException(422, "Choose items from this order, once each")
            seen.add(item.product_id)
            left = line["quantity"] - done.get(item.product_id, 0)
            if item.quantity > left:
                raise HTTPException(422, f"You can return at most {left} of {line['name']}")
            lines.append({"product_id": item.product_id, "name": line["name"], "sku": line["sku"], "unit_price": line["unit_price"], "quantity": item.quantity})
        number = f"RT-{commerce.now().year}-{db.next_id('return', session):05d}"
        doc = {"_id": uuid4().hex, "number": number, "order_id": order_id, "order_number": order["number"], "user_id": user["_id"],
            "customer": order["customer"], "payment_method": order.get("payment_method", "online"), "items": lines,
            "reason": body.reason, "details": body.details, "resolution": body.resolution, "status": "requested",
            "refund_amount": str(value_of(order, lines)), "created_at": commerce.now(),
            "events": [{"at": commerce.now(), "status": "requested", "note": f"{REASONS[body.reason]} · {body.resolution} requested", "actor": "customer"}]}
        db.collection("returns").insert_one(doc, session=session)
        db.collection("orders").update_one({"_id": order_id}, {"$push": {"events": {"at": commerce.now(), "status": "return_requested",
            "note": f"Return {number} requested", "actor": "customer"}}}, session=session)
        return present(doc)
    return db.transaction(commit)


@db.guarded
def for_order(user, order_id):
    if not db.collection("orders").find_one({"_id": order_id, "user_id": user["_id"]}, {"_id": 1}):
        raise HTTPException(404, "Order not found")
    return [present(doc) for doc in db.collection("returns").find({"order_id": order_id}).sort("created_at", -1)]


@db.guarded
def staff_list(status="", page=1):
    query = {"status": status} if status else {}
    counts = {s: db.collection("returns").count_documents({"status": s}) for s in NEXT}
    docs = db.collection("returns").find(query).sort("created_at", -1).skip((page - 1) * 50).limit(50)
    return {"items": [present(doc, staff=True) for doc in docs], "total": db.collection("returns").count_documents(query), "counts": counts}


def replacement_order(order, ret, session):
    """A zero-value order carrying the replacement items, fulfilled like any other."""
    from app import lots
    items = []
    for line in ret["items"]:
        original = next(i for i in order["items"] if i["product_id"] == line["product_id"])
        if not lots.allocatable(line["product_id"], line["quantity"], session):
            raise HTTPException(409, f"Not enough stock of {line['name']} for a replacement. Restock it or refund instead.")
        items.append({**{k: v for k, v in original.items() if k != "lots"}, "quantity": line["quantity"], "unit_price": "0.00", "line_total": "0.00",
            "lots": lots.allocate(line["product_id"], line["quantity"], session, "replacement_allocation")})
    ident = uuid4().hex
    number = f"DF-{commerce.now().year}-{db.next_id('order', session):06d}"
    db.collection("orders").insert_one({"_id": ident, "number": number, "user_id": order["user_id"], "idempotency_key": "replacement-" + ret["_id"],
        "created_at": commerce.now(), "status": "confirmed", "payment_status": "not_required", "payment_method": "replacement",
        "fulfillment_status": "processing", "inventory_reserved": True, "currency": "INR", "customer": order["customer"],
        "shipping_address": order["shipping_address"], "items": items, "subtotal": "0.00", "discount": "0.00", "shipping": "0.00", "total": "0.00",
        **({"gift": order["gift"]} if order.get("gift") else {}),
        "document_type": "replacement_order", "replacement_for": {"order_id": order["_id"], "order_number": order["number"], "return_number": ret["number"]},
        "billing_note": f"Free replacement for {order['number']} (return {ret['number']}).",
        "events": [{"at": commerce.now(), "status": "processing", "note": f"Replacement for return {ret['number']}", "actor": current_actor.get()}]}, session=session)
    return ident, number


@db.guarded
def act(return_id, body: ReturnAction):
    from app import lots, refunds
    pending_refund = []
    def commit(session):
        ret = db.collection("returns").find_one({"_id": return_id}, session=session)
        if not ret:
            raise HTTPException(404, "Return not found")
        if ret["status"] != body.from_status:
            raise HTTPException(409, f"This return is now {ret['status']}. Reload it first.")
        if body.action not in NEXT[ret["status"]]:
            raise HTTPException(409, f"A {ret['status']} return can't be {body.action}d")
        order = db.collection("orders").find_one({"_id": ret["order_id"]}, session=session)
        note = body.note
        if body.action == "reject":
            if not note:
                raise HTTPException(422, "Tell the customer why the return was rejected")
            status = "rejected"
        elif body.action == "approve":
            status = "approved"
        elif body.action == "receive":
            status = "received"
            if body.restock:
                for line in ret["items"]:
                    original = next((i for i in order["items"] if i["product_id"] == line["product_id"]), {})
                    lots.release(line["product_id"], line["quantity"], original.get("lots", []), session, "return_restock")
                ret["restocked"] = True
            note = note or ("Goods received and restocked" if body.restock else "Goods received, not restocked")
        elif body.action == "refund":
            amount = body.refund_amount or Decimal(ret["refund_amount"])
            refund = refunds.record(order["_id"], amount, f"Return {ret['number']}", current_actor.get(), session, return_id=return_id, reference=body.reference)
            if refund and refund["method"] == "razorpay":
                pending_refund.append(refund["id"])
            ret["refund_amount"] = refunds.money(amount)
            status = "refunded"
            note = note or f"Refund of ₹{amount:,.2f} issued"
        else:
            ident, number = replacement_order(order, ret, session)
            ret.update(replacement_order_id=ident, replacement_order_number=number)
            status = "replaced"
            note = note or f"Replacement order {number} created"
        ret["status"] = status
        ret.setdefault("events", []).append({"at": commerce.now(), "status": status, "note": note, "actor": current_actor.get()})
        db.collection("returns").replace_one({"_id": return_id}, ret, session=session)
        db.collection("orders").update_one({"_id": order["_id"]}, {"$push": {"events": {"at": commerce.now(), "status": "return_" + status,
            "note": f"Return {ret['number']}: {note or status}", "actor": current_actor.get()}}}, session=session)
        return ret
    ret = db.transaction(commit)
    for refund_id in pending_refund:
        refunds.submit(ret["order_id"], refund_id)
    return present(db.collection("returns").find_one({"_id": return_id}), staff=True)
