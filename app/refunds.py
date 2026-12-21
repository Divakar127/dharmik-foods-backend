"""Refunds for cancelled orders and approved returns.

Online payments are refunded through Razorpay. The refund is recorded as pending
before the gateway call, and carries our refund id as Razorpay's receipt, so a
retry after a lost response finds the existing refund instead of paying twice.
Cash-on-delivery refunds are paid outside the system and recorded with a reference.
"""
from decimal import Decimal
from uuid import uuid4

from fastapi import HTTPException

from app import commerce, mongo_repository as db


def money(value):
    return str(Decimal(value).quantize(Decimal("0.01")))


def collected(order):
    """Amount the customer actually paid on this order."""
    if order.get("payment_status") in ("paid", "refunded"):
        return Decimal(order["total"])
    return Decimal("0")


def committed(order):
    return sum((Decimal(r["amount"]) for r in order.get("refunds", []) if r["status"] != "failed"), Decimal("0"))


def refundable(order):
    return max(Decimal("0"), collected(order) - committed(order))


def settle_status(order_id, session=None):
    order = db.collection("orders").find_one({"_id": order_id}, session=session)
    processed = sum((Decimal(r["amount"]) for r in order.get("refunds", []) if r["status"] == "processed"), Decimal("0"))
    update = {"refunded_total": money(processed)}
    if collected(order) and processed >= collected(order):
        update["payment_status"] = "refunded"
    db.collection("orders").update_one({"_id": order_id}, {"$set": update}, session=session)


def record(order_id, amount, reason, actor, session, return_id=None, reference=""):
    """Add a refund to the order inside the caller's transaction. Returns the refund record or None."""
    order = db.collection("orders").find_one({"_id": order_id}, session=session)
    amount = Decimal(amount).quantize(Decimal("0.01"))
    if amount <= 0:
        return None
    if amount > refundable(order):
        raise HTTPException(409, f"At most ₹{refundable(order):,.2f} can still be refunded on this order")
    online = order.get("payment_method", "online") == "online" and order.get("gateway_payment_id")
    if not online and not reference:
        raise HTTPException(422, "Cash on delivery refunds are paid outside the store. Enter the UPI or bank transfer reference.")
    refund = {"id": uuid4().hex, "amount": money(amount), "reason": reason, "return_id": return_id, "actor": actor,
        "method": "razorpay" if online else "manual", "reference": reference, "created_at": commerce.now(),
        "status": "pending" if online else "processed"}
    db.collection("orders").update_one({"_id": order_id}, {"$push": {"refunds": refund,
        "events": {"at": commerce.now(), "status": "refund", "actor": actor, "note": f"Refund of ₹{amount:,.2f} {'started' if online else 'recorded'}: {reason}"}}},
        session=session)
    if not online:
        settle_status(order_id, session)
    if order.get("fulfillment_status") == "delivered":
        from app import loyalty
        loyalty.on_refund(order_id, session)
    return refund


def submit(order_id, refund_id):
    """Send a pending refund to Razorpay. Safe to call again: it adopts an existing gateway refund."""
    from app import payments
    order = db.collection("orders").find_one({"_id": order_id})
    refund = next((r for r in order.get("refunds", []) if r["id"] == refund_id), None)
    if not refund or refund["method"] != "razorpay" or refund["status"] == "processed" or refund.get("gateway_refund_id"):
        return refund
    try:
        existing = payments.gateway("GET", f"payments/{order['gateway_payment_id']}/refunds")
        found = next((item for item in existing.get("items", []) if item.get("receipt") == refund_id), None)
        if not found:
            found = payments.gateway("POST", f"payments/{order['gateway_payment_id']}/refund", json={
                "amount": int(Decimal(refund["amount"]) * 100), "speed": "normal", "receipt": refund_id,
                "notes": {"dharmik_order_id": order_id, "reason": refund["reason"][:250]}})
        status = "processed" if found.get("status") == "processed" else "failed" if found.get("status") == "failed" else "pending"
        update = {"refunds.$.gateway_refund_id": found.get("id", ""), "refunds.$.status": status, "refunds.$.error": ""}
    except HTTPException as error:
        update = {"refunds.$.status": "failed", "refunds.$.error": error.detail}
    db.collection("orders").update_one({"_id": order_id, "refunds.id": refund_id}, {"$set": update})
    settle_status(order_id)
    return next(r for r in db.collection("orders").find_one({"_id": order_id})["refunds"] if r["id"] == refund_id)


@db.guarded
def retry(order_id, refund_id):
    order = db.collection("orders").find_one({"_id": order_id, "refunds.id": refund_id})
    if not order:
        raise HTTPException(404, "Refund not found")
    refund = next(r for r in order["refunds"] if r["id"] == refund_id)
    if refund["status"] != "failed":
        raise HTTPException(409, "Only a failed refund can be retried")
    db.collection("orders").update_one({"_id": order_id, "refunds.id": refund_id}, {"$set": {"refunds.$.status": "pending"}})
    submit(order_id, refund_id)
    return commerce.present_order(db.collection("orders").find_one({"_id": order_id}), staff=True)


@db.guarded
def gateway_update(entity):
    """Razorpay refund.processed / refund.failed webhook."""
    order = db.collection("orders").find_one({"$or": [{"refunds.gateway_refund_id": entity.get("id")}, {"refunds.id": entity.get("receipt") or "-"}]})
    if not order:
        return
    refund = next((r for r in order["refunds"] if r.get("gateway_refund_id") == entity.get("id") or r["id"] == entity.get("receipt")), None)
    status = {"processed": "processed", "failed": "failed"}.get(entity.get("status"), "pending")
    db.collection("orders").update_one({"_id": order["_id"], "refunds.id": refund["id"]},
        {"$set": {"refunds.$.status": status, "refunds.$.gateway_refund_id": entity.get("id", "")}})
    settle_status(order["_id"])
