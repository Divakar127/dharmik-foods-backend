"""Customer identity, durable carts and immutable order snapshots.

All collections use the same isolated DharmicFoods database as the catalog.
Payment capture and inventory allocation are handled by app.payments.
"""
import base64
import hashlib
import json
import re
import secrets
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from urllib.parse import urlencode
from uuid import uuid4

import requests
from fastapi import HTTPException
from google.auth.transport.requests import Request as GoogleRequest
from google.oauth2 import id_token
from google.auth.exceptions import GoogleAuthError
from pymongo import ReturnDocument
from pymongo.errors import OperationFailure
from app.core.config import settings
from app import mongo_repository as db

def now():
    return datetime.now(timezone.utc)

def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()

def initialize():
    # Phone-only accounts have no Google subject; retain uniqueness only for Google identities.
    indexes = db.collection("users").index_information()
    partial = {"google_sub": {"$type": "string"}}
    if not any(index.get("key") == [("google_sub", 1)] and index.get("unique")
               and index.get("partialFilterExpression") == partial for index in indexes.values()):
        # Keep the old constraint until the replacement exists; safe across startup workers.
        db.collection("users").create_index("google_sub", name="google_subject_unique", unique=True,
                                            partialFilterExpression=partial)
    for name, index in indexes.items():
        if index.get("key") == [("google_sub", 1)] and not index.get("partialFilterExpression"):
            try:
                db.collection("users").drop_index(name)
            except OperationFailure as error:
                if error.code != 27:  # Another worker may already have migrated this index.
                    raise
    db.collection("users").create_index("whatsapp_phone", unique=True, partialFilterExpression={"whatsapp_phone": {"$type": "string"}})
    db.collection("otp_challenges").create_index("expires_at", expireAfterSeconds=0)
    db.collection("users").create_index("email")
    db.collection("customer_sessions").create_index("expires_at", expireAfterSeconds=0)
    db.collection("customer_sessions").create_index("user_id")
    db.collection("customer_logins").create_index([("user_id", 1), ("at", -1)])
    db.collection("oauth_states").create_index("expires_at", expireAfterSeconds=0)
    db.collection("carts").create_index("expires_at", expireAfterSeconds=0)
    db.collection("orders").create_index([("user_id", 1), ("idempotency_key", 1)], unique=True)
    db.collection("orders").create_index("gateway_order_id", unique=True,
        partialFilterExpression={"gateway_order_id": {"$type": "string"}})
    db.collection("orders").create_index([("user_id", 1), ("created_at", -1)])
    db.collection("orders").create_index("number", unique=True)
    db.collection("auth_limits").create_index("expires_at", expireAfterSeconds=0)

@db.guarded
def limit_auth(client_address):
    # Fixed ten-minute window, shared by backend workers. Do not trust forwarded
    # IP headers unless a trusted reverse proxy is configured at deployment.
    window = int(now().timestamp()) // 600
    key = digest(f"{client_address}:{window}")
    record = db.collection("auth_limits").find_one_and_update({"_id": key}, {
        "$inc": {"count": 1}, "$setOnInsert": {"expires_at": now() + timedelta(minutes=20)}},
        upsert=True, return_document=ReturnDocument.AFTER)
    if record["count"] > 30:
        raise HTTPException(429, "Too many sign-in attempts. Please try again in ten minutes.")

def google_configured():
    return bool(settings.google_client_id and settings.google_client_secret.get_secret_value())

@db.guarded
def google_start(redirect_uri=None, extra=None):
    if not google_configured():
        raise HTTPException(503, "Google sign-in needs GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in backend/.env")
    state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    db.collection("oauth_states").insert_one({"_id": digest(state), "nonce": nonce, "verifier": verifier, "expires_at": now() + timedelta(minutes=10), **(extra or {})})
    query = urlencode({"client_id": settings.google_client_id, "redirect_uri": redirect_uri or settings.google_redirect_uri,
        "response_type": "code", "scope": "openid email profile", "state": state, "nonce": nonce,
        "code_challenge": challenge, "code_challenge_method": "S256", "prompt": "select_account"})
    return {"url": "https://accounts.google.com/o/oauth2/v2/auth?" + query, "state": state}

def verify_google(code, saved, redirect_uri=None):
    try:
        response = requests.post("https://oauth2.googleapis.com/token", data={"client_id": settings.google_client_id,
            "client_secret": settings.google_client_secret.get_secret_value(), "code": code,
            "code_verifier": saved["verifier"], "redirect_uri": redirect_uri or settings.google_redirect_uri,
            "grant_type": "authorization_code"}, timeout=10)
        response.raise_for_status()
        transport = GoogleRequest()
        def limited_request(*args, **kwargs):
            kwargs["timeout"] = 10
            return transport(*args, **kwargs)
        claims = id_token.verify_oauth2_token(response.json()["id_token"], limited_request, settings.google_client_id)
        if claims.get("nonce") != saved["nonce"] or claims.get("email_verified") is not True or not claims.get("sub") or not claims.get("email"):
            raise ValueError("Invalid identity claims")
        return claims
    except (requests.RequestException, GoogleAuthError, ValueError, KeyError):
        raise HTTPException(401, "Google sign-in could not be verified. Please try signing in again.") from None

def needs_name(user):
    name = str(user.get("name", "")).strip()
    return len(name) < 2 or name.casefold() == "customer"


def record_login(user_id, provider, at, session=None):
    # Successful authentications only; never record OTPs or session tokens.
    db.collection("customer_logins").insert_one({"_id": uuid4().hex, "user_id": user_id, "provider": provider, "at": at}, session=session)
    db.collection("users").update_one({"_id": user_id}, {"$inc": {"login_count": 1}, "$set": {"last_login_at": at}}, session=session)


def public_user(user):
    return {"id": user["_id"], "name": user["name"], "email": user.get("email", ""), "email_verified": user.get("email_verified", False),
        "phone": user.get("phone", ""), "phone_verified": user.get("phone_verified", False), "profile_complete": bool(user.get("phone")) and not needs_name(user), "needs_name": needs_name(user),
        "created_at": user["created_at"].isoformat()}

@db.guarded
def google_finish(state, code, guest_token=""):
    if not google_configured():
        raise HTTPException(503, "Google sign-in is not configured")
    saved = db.collection("oauth_states").find_one_and_delete({"_id": digest(state), "expires_at": {"$gt": now()}, "partner_request": {"$exists": False}})
    if not saved:
        raise HTTPException(401, "Sign-in expired or was already used. Please try again.")
    claims = verify_google(code, saved)
    token = secrets.token_urlsafe(32)
    def commit(session):
        at = now()
        current = db.collection("users").find_one_and_update({"google_sub": claims["sub"]}, {
            "$setOnInsert": {"_id": uuid4().hex, "created_at": at, "phone": "", "phone_verified": False},
            "$set": {"name": str(claims.get("name", "Customer"))[:120], "email": claims["email"].lower(), "email_verified": True,
                "updated_at": at, "identity_provider": "google"}}, upsert=True, return_document=ReturnDocument.AFTER, session=session)
        db.collection("customer_sessions").insert_one({"_id": digest(token), "user_id": current["_id"], "created_at": at, "expires_at": at + timedelta(days=7)}, session=session)
        if valid_token(guest_token):
            merge_guest(current, guest_token, session=session)
        record_login(current["_id"], "google", at, session)
        return current
    current = db.transaction(commit)
    return {"token": token, "user": public_user(current)}


def valid_token(value):
    return bool(re.fullmatch(r"[A-Za-z0-9_-]{43,128}", value or ""))

@db.guarded
def user_for(token, required=True):
    session = db.collection("customer_sessions").find_one({"_id": digest(token), "expires_at": {"$gt": now()}}) if valid_token(token) else None
    user = db.collection("users").find_one({"_id": session["user_id"]}) if session else None
    if required and not user:
        raise HTTPException(401, "Please sign in to continue")
    return user

@db.guarded
def logout(token):
    db.collection("customer_sessions").delete_one({"_id": digest(token)})

@db.guarded
def update_profile(user, body):
    changes = {"name": body.name, "phone": body.phone,
        "phone_verified": bool(user.get("phone_verified") and user.get("phone") == body.phone), "name_confirmed_at": now(), "updated_at": now()}
    email = getattr(body, "email", "")
    if email and email != user.get("email", ""):
        # A Google account's address is its verified identity; only an unverified contact address can be replaced.
        if user.get("email_verified"):
            raise HTTPException(422, "Your email comes from your Google sign-in and can't be changed here")
        changes.update(email=email, email_verified=False)
    doc = db.collection("users").find_one_and_update({"_id": user["_id"]}, {"$set": changes}, return_document=ReturnDocument.AFTER)
    return public_user(doc)

@db.guarded
def update_name(user, name):
    doc = db.collection("users").find_one_and_update({"_id": user["_id"]},
        {"$set": {"name": name, "name_confirmed_at": now(), "updated_at": now()}}, return_document=ReturnDocument.AFTER)
    if not doc:
        raise HTTPException(401, "Please sign in again")
    return public_user(doc)


def cart_key(user, guest_token):
    if user:
        return "user:" + user["_id"]
    if not valid_token(guest_token):
        raise HTTPException(400, "A valid cart token is required")
    return "guest:" + digest(guest_token)

def empty_cart(key):
    return {"_id": key, "items": [], "version": 0}

def load_cart(key, session=None):
    doc = db.collection("carts").find_one({"_id": key}, session=session)
    return doc if doc and (not doc.get("expires_at") or doc["expires_at"] > now()) else empty_cart(key)

def save_cart(cart, session):
    cart["version"] += 1
    cart["updated_at"] = now()
    cart["expires_at"] = now() + timedelta(days=30)
    db.collection("carts").replace_one({"_id": cart["_id"]}, cart, upsert=True, session=session)

def merge_guest(user, guest_token, session=None):
    def commit(session):
        guest_key = cart_key(None, guest_token)
        guest, target = load_cart(guest_key, session), load_cart(cart_key(user, ""), session)
        quantities = {i["product_id"]: i["quantity"] for i in target["items"]}
        for item in guest["items"]:
            quantities[item["product_id"]] = min(99, quantities.get(item["product_id"], 0) + item["quantity"])
        if len(quantities) > 50:
            raise HTTPException(409, "Your combined cart exceeds 50 different products. Remove some items and try again.")
        target["items"] = [{"product_id": k, "quantity": v} for k, v in quantities.items()]
        if guest.get("coupon_code") and not target.get("coupon_code"):
            target["coupon_code"] = guest["coupon_code"]
        save_cart(target, session)
        db.collection("carts").delete_one({"_id": guest_key}, session=session)
    if session is not None:
        commit(session)
    else:
        db.transaction(commit)

def amount(value):
    return str(Decimal(value).quantize(Decimal("0.01")))

def quote(cart, session=None, user=None):
    lines, issues, subtotal = [], [], Decimal("0")
    fingerprints, sellable = [], {}
    for item in cart["items"]:
        doc = db.collection("products").find_one({"_id": item["product_id"]}, session=session)
        if not doc or doc["status"] != "published":
            lines.append({**item, "name": "Product no longer available", "sku": "", "pack_size": "", "variant_label": "", "image_url": "",
                "unit_price": "0.00", "line_total": "0.00", "stock": 0, "available": False})
            issues.append(f"Remove unavailable product #{item['product_id']} from your cart.")
            fingerprints.append([item["product_id"], item["quantity"], None])
            continue
        product = db.decode(doc)
        total = Decimal(product["price"]) * item["quantity"]
        subtotal += total
        sellable[product["id"]] = (item["quantity"], product["price"])
        lines.append({**item, "name": product["name"], "sku": product["sku"], "pack_size": product["pack_size"], "variant_label": product.get("variant_label", ""),
            "image_url": product["image_url"], "unit_price": amount(product["price"]), "line_total": amount(total),
            "stock": product["stock"], "available": product["available"] and product["stock"] >= item["quantity"]})
        if not product["available"] or product["stock"] < item["quantity"]:
            issues.append(f"{product['name']}: only {product['stock'] if product['available'] else 0} units available.")
        fingerprints.append([product["id"], item["quantity"], product["version"], product["price"], product["stock"], product["available"]])
    from app import combos
    combo_discount, applied_combos = combos.savings(sellable, session)
    fingerprints += [["combo", c["id"], c["sets"], c["discount"]] for c in applied_combos]
    # Promo codes and points work on what is left after combo savings.
    discount, coupon_view = combo_discount, None
    if cart.get("coupon_code"):
        from app import coupons
        coupon_discount, coupon, problem = coupons.evaluate(cart["coupon_code"], subtotal - combo_discount, user, session)
        discount += coupon_discount
        coupon_view = {"code": cart["coupon_code"], "valid": not problem, "message": problem,
            "label": coupons.label(coupon) if coupon else "", "description": (coupon or {}).get("description", "")}
        fingerprints.append(["coupon", cart["coupon_code"], amount(discount)])
    points_view, points_discount = None, Decimal("0")
    if user:
        from app import loyalty
        if loyalty.get(session)["enabled"]:
            fresh = db.collection("users").find_one({"_id": user["_id"]}, {"points_balance": 1}, session=session) or {}
            usable, value, info = loyalty.redemption(fresh, subtotal - discount, session)
            applied = bool(cart.get("use_points")) and usable > 0
            points_discount = value if applied else Decimal("0")
            points_view = {**info, "applied": applied, "points_used": usable if applied else 0, "discount": amount(points_discount)}
            fingerprints.append(["points", usable if applied else 0])
    total = subtotal - discount - points_discount
    return {"items": lines, "version": cart["version"], "item_count": sum(i["quantity"] for i in cart["items"]),
        "currency": "INR", "subtotal": amount(subtotal), "discount": amount(discount), "coupon": coupon_view,
        "combo_discount": amount(combo_discount), "combos": applied_combos,
        "points": points_view, "points_discount": amount(points_discount),
        "shipping": "0.00", "total": amount(total),
        "issues": issues, "can_checkout": bool(lines) and not issues,
        "quote_token": digest(json.dumps([cart["version"], fingerprints], sort_keys=True)),
        "billing_note": "Awaiting verified payment. Shipping is free. Stock is allocated after payment capture."}

@db.guarded
def get_cart(user, token):
    return quote(load_cart(cart_key(user, token)), user=user)

@db.guarded
def set_cart_item(user, token, body):
    key = cart_key(user, token)
    def commit(session):
        cart = load_cart(key, session)
        if cart["version"] != body.version:
            raise HTTPException(409, "Your cart changed in another tab. Refresh it and try again.")
        if body.quantity:
            product = db.collection("products").find_one({"_id": body.product_id, "status": "published"}, session=session)
            if not product or not db.decode(product)["available"] or product["stock"] < body.quantity:
                raise HTTPException(409, "This quantity is no longer available. Refresh your cart.")
        items = [i for i in cart["items"] if i["product_id"] != body.product_id]
        if body.quantity:
            items.append({"product_id": body.product_id, "quantity": body.quantity})
        if len(items) > 50:
            raise HTTPException(422, "Your cart can contain at most 50 different products")
        cart["items"] = items
        save_cart(cart, session)
        return quote(cart, session, user)
    return db.transaction(commit)


@db.guarded
def set_coupon(user, token, code, version):
    """Apply a promo code to the cart, or remove it with an empty code."""
    from app import coupons
    key = cart_key(user, token)
    code = (code or "").strip().upper()
    def commit(session):
        cart = load_cart(key, session)
        if cart["version"] != version:
            raise HTTPException(409, "Your cart changed in another tab. Refresh it and try again.")
        if code:
            current = quote(cart, session)
            _, coupon, problem = coupons.evaluate(code, Decimal(current["subtotal"]) - Decimal(current["combo_discount"]), user, session)
            if problem:
                raise HTTPException(422, problem)
            cart["coupon_code"] = code
        else:
            cart.pop("coupon_code", None)
        save_cart(cart, session)
        return quote(cart, session, user)
    return db.transaction(commit)

@db.guarded
def set_points(user, use, version):
    """Choose whether loyalty points pay part of this cart."""
    def commit(session):
        cart = load_cart(cart_key(user, ""), session)
        if cart["version"] != version:
            raise HTTPException(409, "Your cart changed in another tab. Refresh it and try again.")
        if use:
            cart["use_points"] = True
        else:
            cart.pop("use_points", None)
        save_cart(cart, session)
        return quote(cart, session, user)
    return db.transaction(commit)

@db.guarded
def create_order(user, body):
    if needs_name(user):
        raise HTTPException(422, "Add your name to complete your profile before checkout")
    if not user.get("phone"):
        raise HTTPException(422, "Add a phone number to your account before preparing billing")
    if not user.get("email"):
        raise HTTPException(422, "Add an email address so we can send your order updates")
    def commit(session):
        previous = db.collection("orders").find_one({"user_id": user["_id"], "idempotency_key": body.idempotency_key}, session=session)
        if previous:
            return present_order(previous)
        coverage = db.collection("pages").find_one({"_id": "delivery"}, session=session)
        if not coverage or not coverage.get("enabled"):
            raise HTTPException(503, "Delivery is temporarily paused. Please try again later.")
        if not any(a["pincode"] == body.address.postal_code and a.get("enabled", False) for a in coverage.get("areas", [])):
            raise HTTPException(422, "Delivery is not available for this PIN code. Please change your delivery address.")
        cart = load_cart(cart_key(user, ""), session)
        summary = quote(cart, session, user)
        if not summary["can_checkout"]:
            raise HTTPException(409, "Your cart has unavailable items or is empty. Please review it.")
        if summary["version"] != body.cart_version or summary["quote_token"] != body.quote_token:
            raise HTTPException(409, "Prices, stock or your cart changed. Review the latest bill before continuing.")
        if summary["coupon"] and not summary["coupon"]["valid"]:
            raise HTTPException(409, f"Promo code {summary['coupon']['code']}: {summary['coupon']['message']} Remove it to continue.")
        cod = body.payment_method == "cod"
        gift = getattr(body, "gift", None)
        if cod and gift:
            raise HTTPException(422, "Gifts need to be paid for online, so the person receiving it isn't asked for money.")
        if cod:
            from app import store_settings
            allowed, reason = store_settings.cod_eligibility(user, summary["total"], session)
            if not allowed:
                raise HTTPException(422, reason)
        ident = uuid4().hex
        from app import slots, reminders
        delivery_slot = slots.reserve(getattr(body, "delivery_slot", None), session)
        sequence = db.next_id("order", session)
        items = [{k: v for k, v in line.items() if k not in ("stock", "available")} for line in summary["items"]]
        order = {"_id": ident, "number": f"DF-{now().year}-{sequence:06d}", "user_id": user["_id"],
            "idempotency_key": body.idempotency_key, "created_at": now(), "status": "awaiting_payment", "payment_status": "unpaid",
            "payment_method": "cod" if cod else "online",
            "fulfillment_status": "on_hold", "inventory_reserved": False, "currency": "INR",
            "customer": {"name": user["name"], "email": user.get("email", ""), "phone": user["phone"], "phone_verified": user.get("phone_verified", False)},
            "shipping_address": body.address.model_dump(), "items": items,
            "subtotal": summary["subtotal"], "discount": summary["discount"], "points_discount": summary["points_discount"],
            "shipping": summary["shipping"], "total": summary["total"],
            "document_type": "unpaid_order_summary", "billing_note": summary["billing_note"],
            "events": [{"at": now(), "status": "placed", "note": "Cash on delivery order placed" if cod else "Order placed, awaiting payment", "actor": "customer"}]}
        if summary["coupon"]:
            from app import coupons
            order["coupon"] = {"code": summary["coupon"]["code"], "label": summary["coupon"]["label"]}
            coupons.redeem(summary["coupon"]["code"], user, ident, session)
        if summary["points"] and summary["points"]["points_used"]:
            from app import loyalty
            loyalty.spend(user["_id"], ident, summary["points"]["points_used"], session)
            order["points_redeemed"] = summary["points"]["points_used"]
        if summary["combos"]:
            order.update(combos=summary["combos"], combo_discount=summary["combo_discount"])
        if gift:
            order["gift"] = gift.model_dump()
        if delivery_slot:
            order["delivery_slot"] = delivery_slot
        if reminders.recovered(cart):
            order["recovered_from_reminder"] = True
        if cod:
            # Nothing to capture first, so stock is allocated as the order is placed.
            from app import lots
            for line in items:
                if not lots.allocatable(line["product_id"], line["quantity"], session):
                    raise HTTPException(409, f"{line['name']} just sold out. Review your cart.")
                line["lots"] = lots.allocate(line["product_id"], line["quantity"], session, "cod_order_allocation")
            order.update(status="confirmed", payment_status="cod_pending", fulfillment_status="processing", inventory_reserved=True,
                billing_note="Cash on delivery. Please pay the courier when your order arrives.")
            order["events"].append({"at": now(), "status": "processing", "note": "Order confirmed and being prepared", "actor": "system"})
            from app import order_emails
            order_emails.queue(order)
        db.collection("orders").insert_one(order, session=session)
        cart["items"] = []
        cart.pop("coupon_code", None)
        cart.pop("use_points", None)
        save_cart(cart, session)
        return present_order(order)
    return db.transaction(commit)

HIDDEN = ("_id", "user_id", "idempotency_key", "payment_lock", "payment_lock_until", "staff_notes", "confirmation_email")


def iso(value):
    return value.isoformat() if hasattr(value, "isoformat") else value


def present_order(order, staff=False):
    from app import fulfillment
    from app.core.actor import for_customers
    seen = (lambda entry: entry) if staff else for_customers
    view = {k: v for k, v in order.items() if staff or k not in HIDDEN}
    view.pop("_id", None)
    for key in ("paid_at", "delivered_at", "cancelled_at", "shipped_at"):
        if view.get(key):
            view[key] = iso(view[key])
    view["events"] = [{**seen(e), "at": iso(e["at"])} for e in order.get("events", [])]
    view["refunds"] = [{k: iso(v) for k, v in seen(r).items()} for r in order.get("refunds", [])]
    if view.get("shipment"):
        view["shipment"] = {**view["shipment"], "activities": [{**a, "at": iso(a.get("at"))} for a in view["shipment"].get("activities", [])],
            "created_at": iso(view["shipment"].get("created_at"))}
    view["items"] = [dict(line) for line in order.get("items", [])]
    if not staff:
        for line in view["items"]:
            line.pop("lots", None)
    view.setdefault("payment_method", "online")
    view.setdefault("discount", "0.00")
    view.setdefault("combo_discount", "0.00")
    view.setdefault("points_discount", "0.00")
    return {**view, "id": order["_id"], "created_at": order["created_at"].isoformat(), **fulfillment.customer_actions(order)}

@db.guarded
def orders(user):
    return [present_order(o) for o in db.collection("orders").find({"user_id": user["_id"]}).sort("created_at", -1).limit(100)]

@db.guarded
def order(user, ident):
    doc = db.collection("orders").find_one({"_id": ident, "user_id": user["_id"]})
    if not doc:
        raise HTTPException(404, "Order not found")
    return present_order(doc)

STAFF_VIEWS = {
    "all": {},
    "to_ship": {"fulfillment_status": {"$in": ["processing", "packed"]}},
    "review": {"fulfillment_status": "review_required"},
    "in_transit": {"fulfillment_status": {"$in": ["shipped", "out_for_delivery"]}},
    "delivered": {"fulfillment_status": "delivered"},
    "unpaid": {"payment_status": "unpaid", "fulfillment_status": "on_hold"},
    "cancelled": {"fulfillment_status": {"$in": ["cancelled", "returned_to_origin"]}},
    "refunds": {"refunds.status": {"$in": ["pending", "failed"]}},
}


@db.guarded
def staff_orders(view="all", q="", page=1):
    query = dict(STAFF_VIEWS.get(view, {}))
    if q:
        pattern = {"$regex": re.escape(q), "$options": "i"}
        query["$or"] = [{"number": pattern}, {"customer.name": pattern}, {"customer.phone": pattern}, {"shipment.tracking_number": pattern}]
    counts = {name: db.collection("orders").count_documents(filter_) for name, filter_ in STAFF_VIEWS.items() if name != "all"}
    docs = db.collection("orders").find(query).sort("created_at", -1).skip((page - 1) * 50).limit(50)
    return {"items": [{"id": o["_id"], "number": o["number"], "created_at": o["created_at"].isoformat(),
        "customer_name": o["customer"]["name"], "item_count": sum(i["quantity"] for i in o["items"]),
        "total": o["total"], "payment_status": o["payment_status"], "payment_method": o.get("payment_method", "online"),
        "fulfillment_status": o["fulfillment_status"], "tracking_number": (o.get("shipment") or {}).get("tracking_number", ""),
        "delivery_slot": (o.get("delivery_slot") or {}).get("label", ""),
        "pending_refund": any(r.get("status") in ("pending", "failed") for r in o.get("refunds", []))} for o in docs],
        "total": db.collection("orders").count_documents(query), "page": page, "page_size": 50, "counts": counts}
