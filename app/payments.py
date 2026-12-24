"""Razorpay orders, authenticated callbacks and replay-safe settlement.

Only captured INR payments matching the stored order amount can settle an order.
Inventory allocation and the paid transition commit atomically. If inventory or
delivery changed during payment, record the receipt but hold fulfillment for staff.
"""
import hashlib
import hmac
import json
import re
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import requests
from fastapi import HTTPException
from app import commerce, mongo_repository as db
from app.core.config import settings


def configured():
    return bool(settings.razorpay_key_id and settings.razorpay_key_secret.get_secret_value()
                and settings.razorpay_webhook_secret.get_secret_value())


def config():
    return {"enabled": configured(), "provider": "razorpay",
            "test_mode": settings.razorpay_key_id.startswith("rzp_test_")}


def require_config():
    if not configured():
        raise HTTPException(503, "Online payment is being set up. Please try again later.")


def paise(order):
    return int(Decimal(order["total"]) * 100)


def gateway(method, path, **kwargs):
    require_config()
    try:
        response = requests.request(method, "https://api.razorpay.com/v1/" + path,
            auth=(settings.razorpay_key_id, settings.razorpay_key_secret.get_secret_value()), timeout=12, **kwargs)
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError()
        return data
    except (requests.RequestException, ValueError):
        raise HTTPException(503, "Payment service is unavailable. Your order is saved; try again shortly.") from None


def owned(user, ident):
    order = db.collection("orders").find_one({"_id": ident, "user_id": user["_id"]})
    if not order:
        raise HTTPException(404, "Order not found")
    return order


def coverage(order, session=None):
    doc = db.collection("pages").find_one({"_id": "delivery"}, session=session)
    return bool(doc and doc.get("enabled") and any(a.get("enabled") and
        a["pincode"] == order["shipping_address"]["postal_code"] for a in doc.get("areas", [])))


def available(order, session=None):
    from app import lots
    return all(lots.allocatable(line["product_id"], line["quantity"], session) for line in order["items"])


@db.guarded
def start(user, ident):
    require_config()
    order = owned(user, ident)
    if order["payment_status"] != "unpaid":
        raise HTTPException(409, "This order is already paid or no longer payable. Refresh its status.")
    if not coverage(order) or not available(order):
        raise HTTPException(409, "Delivery or stock changed. Please review your order before paying.")
    gateway_id = order.get("gateway_order_id")
    if not gateway_id:
        # Network requests stay outside retried MongoDB transactions. A short lease
        # prevents parallel browser requests creating competing checkout sessions.
        nonce = uuid4().hex
        lock = db.collection("orders").update_one({"_id": ident, "payment_status": "unpaid",
            "gateway_order_id": {"$exists": False}, "$or": [{"payment_lock_until": {"$exists": False}},
            {"payment_lock_until": {"$lt": commerce.now()}}]}, {"$set": {
            "payment_lock": nonce, "payment_lock_until": commerce.now() + timedelta(seconds=90)}})
        if not lock.modified_count:
            raise HTTPException(409, "Payment is being prepared. Please wait a moment and try again.")
        try:
            data = gateway("POST", "orders", json={"amount": paise(order), "currency": "INR",
                "receipt": ident, "partial_payment": False, "notes": {"dharmik_order_id": ident}})
            gateway_id = data.get("id", "")
            if not re.fullmatch(r"order_[A-Za-z0-9]+", gateway_id) or data.get("amount") != paise(order) or data.get("currency") != "INR":
                raise HTTPException(503, "Payment service returned an invalid order. Please try again.")
            updated = db.collection("orders").update_one({"_id": ident, "payment_lock": nonce},
                {"$set": {"gateway_order_id": gateway_id, "payment_provider": "razorpay"},
                 "$unset": {"payment_lock": "", "payment_lock_until": ""}})
            if not updated.modified_count:
                raise HTTPException(409, "Payment preparation expired. Please try again.")
        except Exception:
            db.collection("orders").update_one({"_id": ident, "payment_lock": nonce},
                {"$unset": {"payment_lock": "", "payment_lock_until": ""}})
            raise
    return {"key_id": settings.razorpay_key_id, "gateway_order_id": gateway_id,
            "amount": paise(order), "currency": "INR", "order_id": ident,
            "name": "Dharmik Foods", "description": order["number"], "customer": order["customer"],
            "test_mode": config()["test_mode"]}


def signature_valid(payload, signature, secret):
    return bool(secret and re.fullmatch(r"[a-fA-F0-9]{64}", signature or "") and
        hmac.compare_digest(hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest(), signature.lower()))


@db.guarded
def settle(ident, payment):
    def commit(session):
        order = db.collection("orders").find_one({"_id": ident}, session=session)
        if not order or payment.get("order_id") != order.get("gateway_order_id") or payment.get("amount") != paise(order) or payment.get("currency") != "INR":
            raise HTTPException(409, "Payment does not match this order. Please contact the store.")
        if payment.get("status") != "captured" or not payment.get("captured"):
            raise HTTPException(409, "Payment has not been captured yet. Check the order status shortly.")
        if order["payment_status"] == "paid":
            if order.get("gateway_payment_id") != payment["id"]:
                raise HTTPException(409, "An additional payment needs store review.")
            return commerce.present_order(order)
        cancelled = order.get("fulfillment_status") == "cancelled"
        if order["payment_status"] != "unpaid" and not (cancelled and order["payment_status"] == "cancelled"):
            raise HTTPException(409, "This payment needs store review.")
        allocate = not cancelled and coverage(order, session) and available(order, session)
        if allocate:
            from app import lots
            for line in order["items"]:
                line["lots"] = lots.allocate(line["product_id"], line["quantity"], session)
        order.update(payment_status="paid", status="confirmed" if allocate else "payment_review",
            fulfillment_status="processing" if allocate else "review_required", inventory_reserved=allocate,
            gateway_payment_id=payment["id"], paid_at=commerce.now(), payment_method="online", payment_instrument=payment.get("method", ""),
            billing_note="Payment received. Your order is being prepared." if allocate else
                "Payment received after this order was cancelled. The store will refund it." if cancelled else
                "Payment received, but stock or delivery changed. The store must review fulfillment or arrange a refund.")
        order.setdefault("events", []).append({"at": commerce.now(), "status": order["fulfillment_status"], "actor": "system",
            "note": "Payment received" if allocate else "Payment received; needs store review"})
        from app import order_emails
        order_emails.queue(order)
        db.collection("orders").replace_one({"_id": ident}, order, session=session)
        return commerce.present_order(order)
    return db.transaction(commit)


@db.guarded
def verify(user, ident, gateway_order_id, payment_id, signature):
    require_config()
    order = owned(user, ident)
    stored = order.get("gateway_order_id", "")
    if not stored or gateway_order_id != stored or not signature_valid(
            f"{stored}|{payment_id}".encode(), signature, settings.razorpay_key_secret.get_secret_value()):
        raise HTTPException(400, "Payment verification failed. Check the order status before retrying.")
    return settle(ident, gateway("GET", "payments/" + payment_id))


@db.guarded
def reconcile(user, ident):
    require_config()
    order = owned(user, ident)
    if order["payment_status"] == "unpaid" and order.get("gateway_order_id"):
        payments = gateway("GET", f"orders/{order['gateway_order_id']}/payments")
        for payment in payments.get("items", []):
            if payment.get("status") == "captured":
                return settle(ident, payment)
    return commerce.present_order(order)


@db.guarded
def webhook(raw, signature):
    require_config()
    if not signature_valid(raw, signature, settings.razorpay_webhook_secret.get_secret_value()):
        raise HTTPException(400, "Invalid webhook signature")
    try:
        event = json.loads(raw)
        kind = event["event"]
        if kind in ("refund.processed", "refund.failed"):
            from app import refunds
            refunds.gateway_update(event["payload"]["refund"]["entity"])
            return {"received": True}
        if kind not in ("payment.captured", "payment.failed", "order.paid"):
            return {"received": True}
        payment = event["payload"]["payment"]["entity"]
        order = db.collection("orders").find_one({"gateway_order_id": payment["order_id"]})
        if not order:
            # Binding may still be committing when a callback is delivered. Ask
            # Razorpay to retry instead of acknowledging and losing settlement.
            raise HTTPException(503, "Order binding not ready")
        if kind == "payment.failed":
            db.collection("orders").update_one({"_id": order["_id"], "payment_status": "unpaid"},
                {"$set": {"last_payment_failed_at": commerce.now()}})
        else:
            settle(order["_id"], payment)
        return {"received": True}
    except (KeyError, TypeError, ValueError):
        raise HTTPException(400, "Invalid webhook payload") from None
