"""Order lifecycle after checkout: packing, shipping, delivery, cancellation and RTO.

processing → packed → shipped → out_for_delivery → delivered
Before shipping an order can be cancelled (stock goes back, a paid order is
refunded). After shipping a courier may return it to origin (RTO). Every change
is checked against the status the actor last saw and recorded in the order's
timeline, which customers see on their order page.
"""
from datetime import timedelta
from decimal import Decimal
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app import commerce, mongo_repository as db
from app.core.actor import current_actor

TRANSITIONS = {
    "on_hold": {"cancelled"},
    "review_required": {"processing", "cancelled"},
    "processing": {"packed", "cancelled"},
    "packed": {"processing", "shipped", "cancelled"},
    "shipped": {"out_for_delivery", "delivered", "returned_to_origin"},
    "out_for_delivery": {"shipped", "delivered", "returned_to_origin"},
    "delivered": set(), "cancelled": set(), "returned_to_origin": set(),
}
LABELS = {"on_hold": "Awaiting payment", "review_required": "Being reviewed", "processing": "Preparing your order", "packed": "Packed",
    "shipped": "Shipped", "out_for_delivery": "Out for delivery", "delivered": "Delivered", "cancelled": "Cancelled",
    "returned_to_origin": "Returned to store"}
CUSTOMER_CANCELLABLE = {"on_hold", "processing", "review_required"}
Status = Literal["processing", "packed", "shipped", "out_for_delivery", "delivered", "cancelled", "returned_to_origin"]


class Transition(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    to: Status
    from_status: str = Field(max_length=40)
    note: str = Field(default="", max_length=500)
    restock: bool = True


class ShipmentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    mode: Literal["manual", "shiprocket"]
    from_status: str = Field(max_length=40)
    courier: str = Field(default="", max_length=80)
    tracking_number: str = Field(default="", max_length=60, pattern=r"^[A-Za-z0-9-]*$")
    tracking_url: str = Field(default="", max_length=500)
    weight_kg: float = Field(default=0.5, gt=0, le=50)
    length_cm: int = Field(default=20, ge=1, le=200)
    breadth_cm: int = Field(default=15, ge=1, le=200)
    height_cm: int = Field(default=10, ge=1, le=200)

    @field_validator("tracking_url")
    @classmethod
    def https(cls, value):
        if value and not value.startswith("https://"):
            raise ValueError("Use an https:// tracking link")
        return value


class RefundCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    amount: Decimal = Field(gt=0, le=1000000, decimal_places=2)
    reason: str = Field(min_length=3, max_length=300)
    reference: str = Field(default="", max_length=120)


class CustomerCancel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    reason: str = Field(default="", max_length=300)


def customer_actions(order):
    status = order.get("fulfillment_status")
    return_by = order.get("return_by")
    open_window = bool(status == "delivered" and return_by and return_by > commerce.now())
    return {"status_label": LABELS.get(status, status), "can_cancel": status in CUSTOMER_CANCELLABLE,
        "can_return": open_window, "can_review": status == "delivered",
        "return_by": return_by.isoformat() if hasattr(return_by, "isoformat") else return_by}


def event(order, status, note, actor):
    order.setdefault("events", []).append({"at": commerce.now(), "status": status, "note": note, "actor": actor})


def apply(order, to, note, actor, session, restock=True):
    """Move an order to a new status inside the caller's transaction. Returns refunds to submit."""
    from app import coupons, lots, refunds, store_settings
    current = order["fulfillment_status"]
    if to == current:
        return []
    if to not in TRANSITIONS.get(current, set()):
        raise HTTPException(409, f"An order that is {LABELS.get(current, current).lower()} can't be marked {LABELS.get(to, to).lower()}")
    pending = []
    if current == "review_required" and to == "processing":
        if not order.get("inventory_reserved"):
            for line in order["items"]:
                if not lots.allocatable(line["product_id"], line["quantity"], session):
                    raise HTTPException(409, f"Not enough stock of {line['name']} to fulfil this order. Restock it or cancel and refund.")
            for line in order["items"]:
                line["lots"] = lots.allocate(line["product_id"], line["quantity"], session, "reviewed_order_allocation")
            order["inventory_reserved"] = True
        order["status"] = "confirmed"
    if to == "cancelled" or (to == "returned_to_origin" and restock):
        if order.get("inventory_reserved"):
            for line in order["items"]:
                lots.release(line["product_id"], line["quantity"], line.get("lots", []), session,
                    "cancelled_order_restock" if to == "cancelled" else "rto_restock")
            order["inventory_reserved"] = False
    if to in ("cancelled", "returned_to_origin"):
        from app import loyalty, slots
        coupons.release(order["_id"], session)
        slots.release(order, session)
        loyalty.on_cancel(order, session)
        if order["payment_status"] == "cod_pending":
            order["payment_status"] = "not_collected"
    if to == "cancelled":
        order.update(status="cancelled", cancelled_at=commerce.now())
        if order["payment_status"] == "unpaid":
            order["payment_status"] = "cancelled"
            order["billing_note"] = "This order was cancelled before payment."
        elif order["payment_status"] == "paid" and order.get("payment_method", "online") == "online":
            db.collection("orders").replace_one({"_id": order["_id"]}, order, session=session)
            amount = refunds.refundable(order)
            if amount > 0:
                refund = refunds.record(order["_id"], amount, "Order cancelled", actor, session)
                if refund:
                    pending.append(refund["id"])
            order.update(db.collection("orders").find_one({"_id": order["_id"]}, session=session))
            order["billing_note"] = "This order was cancelled. Your payment is being refunded to the original payment method."
    if to == "shipped" and not order.get("shipped_at"):
        order["shipped_at"] = commerce.now()
    if to == "delivered":
        window = store_settings.get(session)["return_window_days"]
        order.update(delivered_at=commerce.now(), return_by=commerce.now() + timedelta(days=window), status="completed")
        if order["payment_status"] == "cod_pending":
            order.update(payment_status="paid", paid_at=commerce.now(), cod_collected=True,
                billing_note="Paid in cash on delivery. Thank you.")
        from app import loyalty
        loyalty.on_delivered(order, session)
    if to == "returned_to_origin":
        order["status"] = "returned_to_origin"
    order["fulfillment_status"] = to
    event(order, to, note or LABELS[to], actor)
    db.collection("orders").replace_one({"_id": order["_id"]}, order, session=session)
    return pending


def submit_refunds(order_id, refund_ids):
    from app import refunds
    for refund_id in refund_ids:
        refunds.submit(order_id, refund_id)


@db.guarded
def transition(order_id, body: Transition):
    def commit(session):
        order = db.collection("orders").find_one({"_id": order_id}, session=session)
        if not order:
            raise HTTPException(404, "Order not found")
        if order["fulfillment_status"] != body.from_status:
            raise HTTPException(409, f"This order is now {LABELS.get(order['fulfillment_status'], order['fulfillment_status']).lower()}. Reload it before changing it.")
        return apply(order, body.to, body.note, current_actor.get(), session, body.restock)
    submit_refunds(order_id, db.transaction(commit))
    return staff_order(order_id)


@db.guarded
def customer_cancel(user, order_id, reason):
    def commit(session):
        order = db.collection("orders").find_one({"_id": order_id, "user_id": user["_id"]}, session=session)
        if not order:
            raise HTTPException(404, "Order not found")
        if order["fulfillment_status"] not in CUSTOMER_CANCELLABLE:
            raise HTTPException(409, "This order is already packed or on its way, so it can't be cancelled here. Contact us for help.")
        return apply(order, "cancelled", "Cancelled by customer" + (f": {reason}" if reason else ""), "customer", session)
    submit_refunds(order_id, db.transaction(commit))
    return commerce.present_order(db.collection("orders").find_one({"_id": order_id}))


@db.guarded
def staff_order(order_id):
    order = db.collection("orders").find_one({"_id": order_id})
    if not order:
        raise HTTPException(404, "Order not found")
    from app import refunds
    view = commerce.present_order(order, staff=True)
    view["next_statuses"] = sorted(TRANSITIONS.get(order["fulfillment_status"], set()))
    view["refundable"] = refunds.money(refunds.refundable(order))
    view["returns"] = [{"id": r["_id"], "number": r["number"], "status": r["status"], "resolution": r["resolution"]}
        for r in db.collection("returns").find({"order_id": order_id}).sort("created_at", -1)]
    return view


@db.guarded
def create_shipment(order_id, body: ShipmentCreate):
    from app import shipping
    order = db.collection("orders").find_one({"_id": order_id})
    if not order:
        raise HTTPException(404, "Order not found")
    if order["fulfillment_status"] != body.from_status or body.from_status not in ("processing", "packed"):
        raise HTTPException(409, "Only an order that is being prepared or packed can be shipped. Reload it first.")
    if body.mode == "manual":
        if not body.courier or not body.tracking_number:
            raise HTTPException(422, "Enter the courier name and tracking (AWB) number")
        shipment = {"provider": "manual", "courier": body.courier, "tracking_number": body.tracking_number, "tracking_url": body.tracking_url}
    else:
        lock = uuid4().hex
        if not db.collection("orders").update_one({"_id": order_id, "shipment": {"$exists": False}, "$or": [{"shipment_lock_until": {"$exists": False}},
                {"shipment_lock_until": {"$lt": commerce.now()}}]}, {"$set": {"shipment_lock": lock, "shipment_lock_until": commerce.now() + timedelta(minutes=2)}}).modified_count:
            raise HTTPException(409, "A shipment is already being booked for this order")
        try:
            shipment = shipping.book(order, body.weight_kg, body.length_cm, body.breadth_cm, body.height_cm)
        finally:
            db.collection("orders").update_one({"_id": order_id, "shipment_lock": lock}, {"$unset": {"shipment_lock": "", "shipment_lock_until": ""}})
    shipment.update(created_at=commerce.now(), activities=[], weight_kg=body.weight_kg)
    def commit(session):
        current = db.collection("orders").find_one({"_id": order_id}, session=session)
        if current["fulfillment_status"] not in ("processing", "packed"):
            raise HTTPException(409, "This order changed while the shipment was being created. Check it in the courier panel.")
        current["shipment"] = shipment
        if current["fulfillment_status"] == "processing":
            apply(current, "packed", "Packed", current_actor.get(), session)
        return apply(current, "shipped", f"Handed to {shipment['courier']} · AWB {shipment['tracking_number']}", current_actor.get(), session)
    db.transaction(commit)
    return staff_order(order_id)


def apply_tracking(order_id, status_text, activities, actor="courier"):
    from app import shipping
    target = shipping.map_status(status_text)
    def commit(session):
        order = db.collection("orders").find_one({"_id": order_id}, session=session)
        if not order or not order.get("shipment"):
            return
        order["shipment"]["activities"] = activities[-50:] if activities else order["shipment"].get("activities", [])
        order["shipment"]["status_text"] = status_text
        order["shipment"]["updated_at"] = commerce.now()
        current = order["fulfillment_status"]
        if target and target != current and target in TRANSITIONS.get(current, set()):
            # A courier return is restocked only after staff inspect it.
            apply(order, target, f"Courier update: {status_text.title()}", actor, session, restock=False)
        else:
            db.collection("orders").replace_one({"_id": order_id}, order, session=session)
    db.transaction(commit)


@db.guarded
def refresh_tracking(order_id):
    from app import shipping
    order = db.collection("orders").find_one({"_id": order_id})
    if not order or not (order.get("shipment") or {}).get("tracking_number"):
        raise HTTPException(404, "This order has no shipment to track")
    if order["shipment"]["provider"] != "shiprocket":
        raise HTTPException(409, "Tracking for hand-entered shipments is updated by staff")
    result = shipping.track(order["shipment"]["tracking_number"])
    apply_tracking(order_id, result["status_text"], result["activities"], "courier")
    return staff_order(order_id)


@db.guarded
def courier_webhook(payload):
    awb = str(payload.get("awb") or payload.get("awb_code") or "").strip()
    if not awb:
        raise HTTPException(400, "Missing AWB")
    order = db.collection("orders").find_one({"shipment.tracking_number": awb}, {"_id": 1})
    if not order:
        return {"received": True, "matched": False}
    scans = [{"at": s.get("date", ""), "status": s.get("activity", "") or s.get("sr-status-label", ""), "location": s.get("location", "")}
        for s in payload.get("scans") or [] if isinstance(s, dict)]
    apply_tracking(order["_id"], str(payload.get("current_status") or payload.get("shipment_status") or ""), scans)
    return {"received": True, "matched": True}


@db.guarded
def staff_refund(order_id, body: RefundCreate):
    from app import refunds
    refund = db.transaction(lambda session: refunds.record(order_id, body.amount, body.reason, current_actor.get(), session, reference=body.reference))
    if refund and refund["method"] == "razorpay":
        refunds.submit(order_id, refund["id"])
    return staff_order(order_id)
