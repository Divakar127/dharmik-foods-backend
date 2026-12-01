"""Contact form intake and staff-only enquiry handling."""
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, UUID4, field_validator
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError
from app import mongo_repository as db

Topic = Literal["general", "product", "order", "delivery", "wholesale", "feedback"]
Status = Literal["new", "in_progress", "resolved", "spam"]


class ContactRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    submission_id: UUID4
    name: str = Field(min_length=2, max_length=120)
    email: str = Field(min_length=5, max_length=254)
    phone: str = Field(default="", max_length=24)
    topic: Topic = "general"
    subject: str = Field(min_length=3, max_length=160)
    message: str = Field(min_length=10, max_length=4000)
    order_reference: str = Field(default="", max_length=80, pattern=r"^[A-Za-z0-9# _./-]*$")
    consent: Literal[True]
    website: str = Field(default="", max_length=200)

    @field_validator("email")
    @classmethod
    def valid_email(cls, value):
        if not re.fullmatch(r"[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+", value):
            raise ValueError("Enter a valid email address")
        return value.casefold()

    @field_validator("phone")
    @classmethod
    def valid_phone(cls, value):
        value = re.sub(r"[\s()-]", "", value)
        if re.fullmatch(r"\d{10}", value):
            value = "+91" + value
        if value and not re.fullmatch(r"\+[1-9]\d{7,14}", value):
            raise ValueError("Enter a valid phone number with country code")
        return value


class EnquiryUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    version: int = Field(ge=1)
    status: Status
    notes: str = Field(default="", max_length=4000)


def now():
    return datetime.now(timezone.utc)


def initialize():
    items = db.collection("enquiries")
    items.create_index("request_key", unique=True)
    items.create_index("reference", unique=True)
    items.create_index([("status", 1), ("created_at", -1)])
    items.create_index("created_at")
    db.collection("enquiry_limits").create_index("expires_at", expireAfterSeconds=0)


def receipt(item):
    return {"reference": item["reference"], "status": "received"}


@db.guarded
def submit(body: ContactRequest, peer: str):
    if body.website:
        raise HTTPException(400, "The enquiry could not be submitted. Please try again.")
    fields = body.model_dump(exclude={"submission_id", "website"})
    fingerprint = hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()
    key = str(body.submission_id)
    existing = db.collection("enquiries").find_one({"request_key": key})
    if existing:
        if existing["fingerprint"] != fingerprint:
            raise HTTPException(409, "This submission reference has already been used for a different message.")
        return receipt(existing)
    current = now()
    # Shared counters across workers. Proxy peers may share an IP, so email has
    # the tighter limit; personal contact details are not stored in counters.
    for scope, value, limit in (("email", body.email, 5), ("network", peer, 120)):
        digest = hashlib.sha256(value.encode()).hexdigest()
        counter = db.collection("enquiry_limits").find_one_and_update(
            {"_id": f"{scope}:{digest}:{int(current.timestamp()) // 3600}"},
            {"$inc": {"count": 1}, "$setOnInsert": {"expires_at": current + timedelta(hours=2)}},
            upsert=True, return_document=ReturnDocument.AFTER)
        if counter["count"] > limit:
            raise HTTPException(429, "Too many enquiries. Please try again later.")
    ident = uuid4().hex
    item = {**fields, "_id": ident, "reference": "DFE-" + ident[:12].upper(), "request_key": key,
            "fingerprint": fingerprint, "consent_at": current, "created_at": current, "updated_at": current,
            "status": "new", "notes": "", "version": 1}
    try:
        db.collection("enquiries").insert_one(item)
    except DuplicateKeyError:
        existing = db.collection("enquiries").find_one({"request_key": key})
        if existing and existing["fingerprint"] == fingerprint:
            return receipt(existing)
        raise HTTPException(409, "This submission reference has already been used. Please submit again.") from None
    return receipt(item)


def serialize(item, detail=False):
    result = {key: item.get(key, "") for key in ("reference", "name", "email", "phone", "topic", "subject", "status", "version", "created_at", "updated_at", "order_reference")}
    result["id"] = item["_id"]
    if detail:
        result.update(message=item["message"], notes=item.get("notes", ""))
    else:
        result["message_preview"] = item["message"][:140]
    return result


@db.guarded
def list_enquiries(q="", status="", page=1, page_size=20):
    query = {}
    if status:
        query["status"] = status
    if q:
        query["$or"] = [{key: {"$regex": re.escape(q), "$options": "i"}} for key in ("reference", "name", "email", "phone", "subject", "message", "order_reference")]
    items = db.collection("enquiries")
    counts = {key: 0 for key in ("new", "in_progress", "resolved", "spam")}
    for group in items.aggregate([{"$group": {"_id": "$status", "count": {"$sum": 1}}}]):
        if group["_id"] in counts:
            counts[group["_id"]] = group["count"]
    return {"items": [serialize(item) for item in items.find(query).sort([("created_at", -1), ("_id", -1)]).skip((page-1)*page_size).limit(page_size)],
            "total": items.count_documents(query), "page": page, "page_size": page_size, "counts": counts}


@db.guarded
def get_enquiry(ident):
    item = db.collection("enquiries").find_one({"_id": ident})
    if not item:
        raise HTTPException(404, "Enquiry not found")
    return serialize(item, detail=True)


@db.guarded
def update_enquiry(ident, body: EnquiryUpdate):
    item = db.collection("enquiries").find_one_and_update({"_id": ident, "version": body.version},
        {"$set": {"status": body.status, "notes": body.notes, "updated_at": now()}, "$inc": {"version": 1}},
        return_document=ReturnDocument.AFTER)
    if not item:
        if db.collection("enquiries").find_one({"_id": ident}, {"_id": 1}):
            raise HTTPException(409, "This enquiry was changed by another staff member. Reload it before saving.")
        raise HTTPException(404, "Enquiry not found")
    return serialize(item, detail=True)
