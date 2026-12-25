""""Tell me when it's back": one message when a sold-out product can be bought again.

No account is needed. Each request is used for a single message and then expires.
Messages go out by themselves on the channels that are set up (a WhatsApp template
or SMTP). Everyone else is listed in the warehouse, so staff can message them.
"""
import hashlib
import logging
import re
from datetime import timedelta
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from html import escape
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app import commerce, messaging, mongo_repository as db, order_emails
from app.core.config import settings

log = logging.getLogger("dharmik.restock")

KEEP = timedelta(days=180)  # How long a request waits for stock.
KEEP_DONE = timedelta(days=30)  # How long a finished one is kept.
CLAIM = timedelta(minutes=10)
EMAIL_ATTEMPTS = 3
BATCH = 50


def indian_mobile(value):
    digits = re.sub(r"[\s()-]", "", value)
    digits = re.sub(r"^(\+?91|0)(?=[6-9]\d{9}$)", "", digits)
    if not re.fullmatch(r"[6-9]\d{9}", digits):
        raise ValueError("Enter a 10-digit Indian mobile number")
    return "+91" + digits


class RestockRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    phone: str = Field(default="", max_length=24)
    email: str = Field(default="", max_length=254)
    consent: Literal[True]
    website: str = Field(default="", max_length=200)  # Left empty by people; bots fill it in.

    @field_validator("phone")
    @classmethod
    def phone_format(cls, value):
        return indian_mobile(value) if value else value

    @field_validator("email")
    @classmethod
    def email_format(cls, value):
        if value and not re.fullmatch(r"[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+", value):
            raise ValueError("Enter a valid email address")
        return value.casefold()

    @model_validator(mode="after")
    def one_contact(self):
        if bool(self.phone) == bool(self.email):
            raise ValueError("Enter a WhatsApp number or an email address")
        return self


def initialize():
    alerts = db.collection("restock_alerts")
    alerts.create_index("expires_at", expireAfterSeconds=0)
    alerts.create_index([("status", 1), ("product_id", 1), ("created_at", 1)])
    db.collection("enquiry_limits").create_index("expires_at", expireAfterSeconds=0)


def limit(scope, value, most):
    current = commerce.now()
    counter = db.collection("enquiry_limits").find_one_and_update(
        {"_id": f"restock-{scope}:{hashlib.sha256(value.encode()).hexdigest()}:{int(current.timestamp()) // 3600}"},
        {"$inc": {"count": 1}, "$setOnInsert": {"expires_at": current + timedelta(hours=2)}},
        upsert=True, return_document=ReturnDocument.AFTER)
    if counter["count"] > most:
        raise HTTPException(429, "Too many requests. Please try again in an hour.")


@db.guarded
def subscribe(product_id, body: RestockRequest, peer):
    if body.website:
        raise HTTPException(400, "The request could not be saved. Please try again.")
    contact = body.phone or body.email
    limit("contact", contact, 10)
    limit("network", peer, 300)  # The storefront's proxy can put many shoppers on one address.
    doc = db.collection("products").find_one({"_id": product_id, "status": "published"})
    if not doc:
        raise HTTPException(404, "Product not found")
    if db.decode(doc)["available"]:
        raise HTTPException(409, "Good news: this is back in stock. Refresh the page to buy it.")
    current = commerce.now()
    ident = commerce.digest(f"restock:{product_id}:{contact}")
    fresh = {"product_id": product_id, "channel": "whatsapp" if body.phone else "email", "contact": contact, "status": "waiting",
        "attempts": 0, "next_at": current, "created_at": current, "expires_at": current + KEEP}
    try:
        # A request that is still waiting keeps its place; a finished one starts again.
        db.collection("restock_alerts").replace_one({"_id": ident, "status": {"$nin": ["waiting", "sending"]}}, fresh, upsert=True)
    except DuplicateKeyError:
        pass
    return {"status": "saved"}


# Sending ----------------------------------------------------------------------

def channels():
    ready = []
    if messaging.configured(settings.whatsapp_restock_template):
        ready.append("whatsapp")
    if order_emails.configured():
        ready.append("email")
    return ready


def configured():
    return bool(channels())


def build_email(address, product):
    url = f"{settings.storefront_url}/products/{product['id']}"
    name = " ".join(product["name"].split())
    why = "You asked us to tell you when this was back. This is the only message we'll send about it."
    message = EmailMessage()
    message["Subject"] = f"Back in stock: {name}"
    message["From"] = formataddr(("Dharmik Foods", settings.email_from))
    message["To"] = address
    if settings.email_reply_to:
        message["Reply-To"] = settings.email_reply_to
    message["Date"] = formatdate()
    message["Message-ID"] = make_msgid(domain=settings.email_from.rpartition("@")[2])
    message["Auto-Submitted"] = "auto-generated"
    message.set_content(f"{name} is back in stock at Dharmik Foods.\n\nSee it here: {url}\n\n{why}\n\nDharmik Foods")
    message.add_alternative(f"""<!doctype html>
<html lang="en"><body style="margin:0;padding:24px 12px;background:#f6f4ee;font-family:Arial,Helvetica,sans-serif;color:#1f2a22;font-size:15px;line-height:1.6">
<table role="presentation" align="center" width="100%" cellpadding="0" cellspacing="0" style="max-width:560px;margin:0 auto;background:#ffffff;border:1px solid #e4e0d6;border-radius:12px"><tr><td style="padding:28px">
<p style="margin:0 0 20px;font-weight:bold;color:#2f5d3a">Dharmik Foods</p>
<h1 style="margin:0 0 12px;font-size:24px;line-height:1.25">{escape(name)} is back in stock</h1>
<p style="margin:0 0 24px"><a href="{escape(url)}" style="display:inline-block;padding:12px 22px;border-radius:8px;background:#2f5d3a;color:#ffffff;text-decoration:none;font-weight:bold">View product</a></p>
<p style="margin:0;color:#5d655e;font-size:13px">{why}</p>
</td></tr></table></body></html>""", subtype="html")
    return message


def buyable():
    """Products people are waiting for that can be bought now, by ID."""
    ids = db.collection("restock_alerts").distinct("product_id", {"status": {"$in": ["waiting", "sending", "failed"]}})
    found = (db.decode(doc) for doc in db.collection("products").find({"_id": {"$in": ids}, "status": "published"})) if ids else ()
    return {product["id"]: product for product in found if product["available"]}


def send_due():
    ready, alerts, sent = channels(), db.collection("restock_alerts"), 0
    if not ready:
        return 0
    # A worker stopped mid-send: the message may have gone out, so leave it to staff.
    alerts.update_many({"status": "sending", "next_at": {"$lte": commerce.now()}}, {"$set": {"status": "failed"}})
    products = buyable()
    for _ in range(BATCH if products else 0):
        current = commerce.now()
        alert = alerts.find_one_and_update({"status": "waiting", "channel": {"$in": ready}, "product_id": {"$in": list(products)}, "next_at": {"$lte": current}},
            {"$set": {"status": "sending", "next_at": current + CLAIM}, "$inc": {"attempts": 1}},
            sort=[("created_at", 1)], return_document=ReturnDocument.AFTER)
        if not alert:
            break
        product = products[alert["product_id"]]
        try:
            if alert["channel"] == "whatsapp":
                messaging.send_template(alert["contact"], settings.whatsapp_restock_template, [product["name"]], f"products/{product['id']}")
            else:
                order_emails.deliver(build_email(alert["contact"], product))
        except Exception as error:  # noqa: BLE001 - one bad contact must not stop the others
            log.warning("Restock message for product %s failed (%s)", product["id"], type(error).__name__)
            # A WhatsApp request that timed out may have been delivered, so it is never sent again by itself.
            again = alert["channel"] == "email" and alert["attempts"] < EMAIL_ATTEMPTS
            change = {"status": "waiting", "next_at": current + timedelta(minutes=30)} if again else {"status": "failed"}
        else:
            change = {"status": "sent", "sent_at": commerce.now(), "expires_at": commerce.now() + KEEP_DONE}
            sent += 1
        alerts.update_one({"_id": alert["_id"], "status": "sending"}, {"$set": change})
    return sent


# Staff ------------------------------------------------------------------------

@db.guarded
def staff_list():
    """Everyone still waiting, grouped by product. Products that are back come first."""
    rows = list(db.collection("restock_alerts").find({"status": {"$in": ["waiting", "sending", "failed"]}}).sort("created_at", 1).limit(1000))
    ids = list({row["product_id"] for row in rows})
    products = {doc["_id"]: db.decode(doc) for doc in db.collection("products").find({"_id": {"$in": ids}})} if ids else {}
    groups = {}
    for row in rows:
        product = products.get(row["product_id"])
        group = groups.setdefault(row["product_id"], {"product_id": row["product_id"], "name": product["name"] if product else "Deleted product",
            "sku": product["sku"] if product else "", "available": bool(product and product["available"]), "contacts": []})
        group["contacts"].append({"id": row["_id"], "channel": row["channel"], "contact": row["contact"], "status": row["status"],
            "created_at": row["created_at"].isoformat()})
    return {"items": sorted(groups.values(), key=lambda g: (not g["available"], -len(g["contacts"]))), "waiting": len(rows),
        "automatic": {name: name in channels() for name in ("whatsapp", "email")}}


@db.guarded
def mark_contacted(ident):
    done = db.collection("restock_alerts").update_one({"_id": ident, "status": {"$in": ["waiting", "failed"]}},
        {"$set": {"status": "contacted", "sent_at": commerce.now(), "expires_at": commerce.now() + KEEP_DONE}})
    if not done.matched_count:
        raise HTTPException(409, "This request has already been dealt with. Refresh the list.")
    return staff_list()


@db.guarded
def remove(ident):
    if not db.collection("restock_alerts").delete_one({"_id": ident}).deleted_count:
        raise HTTPException(404, "Request not found")
    return staff_list()
