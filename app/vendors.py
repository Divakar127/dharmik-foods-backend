"""Vendor partnerships: public applications, a staged supplier lifecycle and private warehouse records.

Lifecycle (modelled on how large retailers run supplier onboarding):
    new -> screening -> samples -> compliance -> terms -> active, with on_hold / declined / archived off-ramps.
Each record carries compliance documents (FSSAI, GST, certifications) with expiry dates, sample trials, a
scorecard, commercial terms and an append-only activity log. Nothing here contacts the vendor or creates
products; staff do both deliberately.
"""
import csv
import hashlib
import io
import json
import re
from datetime import date, datetime, timedelta, timezone
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, UUID4, field_validator
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError
from app import mongo_repository as db
from app.enquiries import ContactRequest
from app.taxonomy import CATEGORIES

Stage = Literal["new", "screening", "samples", "compliance", "terms", "active", "on_hold", "declined", "archived"]
PIPELINE = ("new", "screening", "samples", "compliance", "terms")
STAGES = PIPELINE + ("active", "on_hold", "declined", "archived")
OPEN = PIPELINE + ("on_hold",)
# Records saved by the first version of this feature used a flat status.
LEGACY_STATUS = {"new": "new", "reviewing": "screening", "info_requested": "screening", "approved": "active", "declined": "declined", "archived": "archived"}
SCORE_KEYS = ("quality", "price", "packaging", "shelf_life", "reliability")
GSTIN = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
FSSAI = re.compile(r"^[0-9]{14}$")
BusinessType = Literal["producer", "manufacturer", "distributor", "farmer", "other"]
Channel = Literal["online", "store"]


def clean_gstin(value: str) -> str:
    value = value.strip().upper().replace(" ", "")
    if value and not GSTIN.match(value):
        raise ValueError("Enter a valid 15-character GSTIN, or leave it blank")
    return value


def clean_fssai(value: str) -> str:
    value = re.sub(r"\s", "", value)
    if value and not FSSAI.match(value):
        raise ValueError("Enter the 14-digit FSSAI licence or registration number, or leave it blank")
    return value


def clean_url(value: str) -> str:
    if value:
        from pydantic import HttpUrl, TypeAdapter
        url = TypeAdapter(HttpUrl).validate_python(value)
        if url.scheme != "https" or url.username or url.password:
            raise ValueError("Use a public HTTPS catalogue or business link")
        return str(url)
    return value


class VendorRequest(BaseModel):
    """Public application from the storefront."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    submission_id: UUID4
    business_name: str = Field(min_length=2, max_length=160)
    brand_name: str = Field(default="", max_length=160)
    name: str = Field(min_length=2, max_length=120)
    email: str = Field(min_length=5, max_length=254)
    phone: str = Field(min_length=8, max_length=24)
    business_type: BusinessType
    city: str = Field(min_length=2, max_length=100)
    state: str = Field(min_length=2, max_length=100)
    gstin: str = Field(default="", max_length=20)
    fssai_number: str = Field(default="", max_length=20)
    categories: list[str] = Field(min_length=1, max_length=28)
    channels: list[Channel] = Field(min_length=1, max_length=2)
    product_summary: str = Field(min_length=20, max_length=3000)
    supply_capacity: str = Field(min_length=5, max_length=1000)
    certifications: str = Field(default="", max_length=1000)
    catalog_url: str = Field(default="", max_length=500)
    consent: Literal[True]
    website: str = Field(default="", max_length=200)

    _email = field_validator("email")(lambda cls, v: ContactRequest.valid_email(v))
    _phone = field_validator("phone")(lambda cls, v: ContactRequest.valid_phone(v))
    _gstin = field_validator("gstin")(lambda cls, v: clean_gstin(v))
    _fssai = field_validator("fssai_number")(lambda cls, v: clean_fssai(v))
    _url = field_validator("catalog_url")(lambda cls, v: clean_url(v))

    @field_validator("categories")
    @classmethod
    def categories_valid(cls, v):
        if any(c not in CATEGORIES for c in v):
            raise ValueError("Choose a valid product category")
        return list(dict.fromkeys(v))

    @field_validator("channels")
    @classmethod
    def channels_valid(cls, v):
        return list(dict.fromkeys(v))


class VendorCreate(BaseModel):
    """A supplier the team met in person, by phone or at a trade fair."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    business_name: str = Field(min_length=2, max_length=160)
    brand_name: str = Field(default="", max_length=160)
    name: str = Field(min_length=2, max_length=120)
    email: str = Field(default="", max_length=254)
    phone: str = Field(min_length=8, max_length=24)
    business_type: BusinessType = "producer"
    city: str = Field(default="", max_length=100)
    state: str = Field(default="", max_length=100)
    gstin: str = Field(default="", max_length=20)
    fssai_number: str = Field(default="", max_length=20)
    categories: list[str] = Field(default_factory=list, max_length=28)
    channels: list[Channel] = Field(default_factory=lambda: ["online", "store"], max_length=2)
    product_summary: str = Field(default="", max_length=3000)
    supply_capacity: str = Field(default="", max_length=1000)
    catalog_url: str = Field(default="", max_length=500)
    source: Literal["walk_in", "referral", "trade_fair", "outreach", "other"] = "outreach"
    owner: str = Field(default="", max_length=120)
    by: str = Field(default="", max_length=80)

    _email = field_validator("email")(lambda cls, v: ContactRequest.valid_email(v) if v else v)
    _phone = field_validator("phone")(lambda cls, v: ContactRequest.valid_phone(v))
    _gstin = field_validator("gstin")(lambda cls, v: clean_gstin(v))
    _fssai = field_validator("fssai_number")(lambda cls, v: clean_fssai(v))
    _url = field_validator("catalog_url")(lambda cls, v: clean_url(v))

    @field_validator("categories")
    @classmethod
    def categories_valid(cls, v):
        if any(c not in CATEGORIES for c in v):
            raise ValueError("Choose a valid product category")
        return list(dict.fromkeys(v))


class Sample(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    id: str = Field(pattern=r"^[a-z0-9]{6,32}$")
    product: str = Field(min_length=1, max_length=160)
    requested_on: date | None = None
    received_on: date | None = None
    result: Literal["pending", "passed", "failed"] = "pending"
    note: str = Field(default="", max_length=500)


class Document(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    id: str = Field(pattern=r"^[a-z0-9]{6,32}$")
    kind: Literal["fssai", "gst", "organic", "lab_report", "trademark", "msme", "other"]
    number: str = Field(default="", max_length=80)
    expires_on: date | None = None
    verified: bool = False
    note: str = Field(default="", max_length=500)


class Terms(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    payment_terms: str = Field(default="", max_length=80)
    lead_time_days: int | None = Field(default=None, ge=0, le=365)
    moq: str = Field(default="", max_length=120)
    margin: str = Field(default="", max_length=80)
    delivery: Literal["", "direct_store", "warehouse", "courier"] = ""
    notes: str = Field(default="", max_length=1000)


class VendorPatch(BaseModel):
    """Partial update: only the fields sent are changed. `version` guards against overwriting a colleague."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    version: int = Field(ge=1)
    by: str = Field(default="", max_length=80)
    stage: Stage | None = None
    decision_reason: str | None = Field(default=None, max_length=1000)
    owner: str | None = Field(default=None, max_length=120)
    follow_up: date | None = None
    waiting_on_vendor: bool | None = None
    waiting_note: str | None = Field(default=None, max_length=500)
    scores: dict[str, int] | None = None
    samples: list[Sample] | None = Field(default=None, max_length=40)
    documents: list[Document] | None = Field(default=None, max_length=40)
    terms: Terms | None = None
    approved_channels: list[Channel] | None = Field(default=None, max_length=2)
    business_name: str | None = Field(default=None, min_length=2, max_length=160)
    brand_name: str | None = Field(default=None, max_length=160)
    name: str | None = Field(default=None, min_length=2, max_length=120)
    email: str | None = Field(default=None, max_length=254)
    phone: str | None = Field(default=None, max_length=24)
    city: str | None = Field(default=None, max_length=100)
    state: str | None = Field(default=None, max_length=100)
    gstin: str | None = Field(default=None, max_length=20)
    fssai_number: str | None = Field(default=None, max_length=20)

    _email = field_validator("email")(lambda cls, v: ContactRequest.valid_email(v) if v else v)
    _phone = field_validator("phone")(lambda cls, v: ContactRequest.valid_phone(v) if v else v)
    _gstin = field_validator("gstin")(lambda cls, v: clean_gstin(v) if v is not None else v)
    _fssai = field_validator("fssai_number")(lambda cls, v: clean_fssai(v) if v is not None else v)

    @field_validator("scores")
    @classmethod
    def scores_valid(cls, v):
        if v is None:
            return v
        if any(key not in SCORE_KEYS for key in v) or any(not 0 <= score <= 5 for score in v.values()):
            raise ValueError("Scores are 0 (not rated) to 5 for quality, price, packaging, shelf_life and reliability")
        return v


class ActivityIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    kind: Literal["note", "call", "email", "whatsapp", "meeting", "visit"]
    text: str = Field(min_length=1, max_length=2000)
    by: str = Field(default="", max_length=80)


class StatusCheck(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    reference: str = Field(pattern=r"^[Dd][Ff][Vv]-[0-9A-Fa-f]{12}$")
    email: str = Field(min_length=5, max_length=254)


def now():
    return datetime.now(timezone.utc)


def today() -> str:
    return date.today().isoformat()


def event(kind: str, text: str, by: str = "", at=None):
    return {"id": uuid4().hex[:12], "at": at or now(), "by": by, "kind": kind, "text": text}


STAGE_LABELS = {"new": "New", "screening": "Screening", "samples": "Samples", "compliance": "Compliance", "terms": "Terms", "active": "Active partner", "on_hold": "On hold", "declined": "Declined", "archived": "Archived"}


def initialize():
    items = db.collection("vendors")
    items.create_index("request_key", unique=True, sparse=True)
    items.create_index("reference", unique=True)
    items.create_index([("stage", 1), ("updated_at", -1)])
    items.create_index("created_at")
    items.create_index("email_key")
    items.create_index("phone")
    items.create_index("gstin")
    db.collection("vendor_limits").create_index("expires_at", expireAfterSeconds=0)
    # One-time upgrade of first-version records to the staged lifecycle.
    for item in items.find({"stage": {"$exists": False}}):
        stage = LEGACY_STATUS.get(item.get("status", "new"), "new")
        log = [event("stage", f"Moved to {STAGE_LABELS[LEGACY_STATUS.get(h.get('status'), 'new')]}", "", h.get("at")) for h in item.get("history", [])]
        if item.get("notes"):
            log.append(event("note", item["notes"]))
        items.update_one({"_id": item["_id"]}, {"$set": {
            "stage": stage, "stage_since": item.get("updated_at") or item.get("created_at"), "owner": item.get("assigned_to", ""),
            "waiting_on_vendor": item.get("status") == "info_requested", "waiting_note": "", "activity": log,
            "email_key": (item.get("email") or "").lower(), "source": "website", "gstin": "", "fssai_number": "",
            "scores": {}, "samples": [], "documents": [], "terms": {}, "approved_channels": [], "decision_reason": ""},
            "$unset": {"status": "", "history": "", "notes": "", "assigned_to": ""}})


def new_record(fields: dict, source: str, by: str = "", owner: str = ""):
    current = now()
    ident = uuid4().hex
    created = "Application received from the website" if source == "website" else f"Added by the team ({source.replace('_', ' ')})"
    return {**fields, "_id": ident, "reference": "DFV-" + ident[:12].upper(), "source": source,
            "email_key": (fields.get("email") or "").lower(), "created_at": current, "updated_at": current,
            "stage": "new", "stage_since": current, "owner": owner, "follow_up": None,
            "waiting_on_vendor": False, "waiting_note": "", "scores": {}, "samples": [], "documents": [], "terms": {},
            "approved_channels": [], "decision_reason": "", "decided_at": None,
            "activity": [event("system", created, by, current)] + ([event("owner", f"Owner set to {owner}", by, current)] if owner else []),
            "version": 1}


def receipt(item):
    return {"reference": item["reference"], "status": "received"}


def limit(scope: str, value: str, ceiling: int, message: str):
    current = now()
    digest = hashlib.sha256(value.encode()).hexdigest()
    counter = db.collection("vendor_limits").find_one_and_update(
        {"_id": f"{scope}:{digest}:{int(current.timestamp()) // 3600}"},
        {"$inc": {"count": 1}, "$setOnInsert": {"expires_at": current + timedelta(hours=2)}},
        upsert=True, return_document=ReturnDocument.AFTER)
    if counter["count"] > ceiling:
        raise HTTPException(429, message)


@db.guarded
def submit(body: VendorRequest, peer: str):
    if body.website:
        raise HTTPException(400, "The application could not be submitted. Please try again.")
    fields = body.model_dump(exclude={"submission_id", "website"})
    fingerprint = hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()
    key = str(body.submission_id)
    existing = db.collection("vendors").find_one({"request_key": key})
    if existing:
        if existing["fingerprint"] != fingerprint:
            raise HTTPException(409, "This submission reference has already been used for a different application.")
        return receipt(existing)
    # Shared counters across workers. Proxy peers may share an IP, so email has the tighter limit;
    # personal contact details are only stored as hashes in counters.
    limit("email", body.email.lower(), 5, "Too many applications. Please try again later.")
    limit("network", peer, 120, "Too many applications. Please try again later.")
    item = {**new_record(fields, "website"), "request_key": key, "fingerprint": fingerprint, "consent_at": now()}
    try:
        db.collection("vendors").insert_one(item)
    except DuplicateKeyError:
        existing = db.collection("vendors").find_one({"request_key": key})
        if existing and existing["fingerprint"] == fingerprint:
            return receipt(existing)
        raise HTTPException(409, "This submission reference has already been used. Please submit again.") from None
    return receipt(item)


@db.guarded
def create(body: VendorCreate):
    fields = body.model_dump(exclude={"source", "owner", "by"})
    item = new_record({**fields, "certifications": "", "consent_at": None}, body.source, body.by, body.owner)
    db.collection("vendors").insert_one(item)
    return serialize(item, detail=True)


def score_of(scores: dict) -> float | None:
    rated = [value for value in (scores or {}).values() if value]
    return round(sum(rated) / len(rated), 1) if rated else None


def flags(item):
    """Derived signals the team acts on: overdue follow-ups, expiring documents, stale new applications."""
    stage = item.get("stage", "new")
    open_stage = stage in OPEN
    soon = (date.today() + timedelta(days=30)).isoformat()
    expiring = [d for d in item.get("documents", []) if d.get("expires_on") and d["expires_on"] <= soon]
    created = item.get("created_at")
    stale = stage == "new" and not item.get("owner") and created and (now() - created.replace(tzinfo=created.tzinfo or timezone.utc)) > timedelta(days=3)
    return {
        "overdue": bool(open_stage and item.get("follow_up") and item["follow_up"] < today()),
        "due_today": bool(open_stage and item.get("follow_up") == today()),
        "documents_expiring": len(expiring),
        "documents_expired": len([d for d in expiring if d["expires_on"] < today()]),
        "unassigned": bool(stage == "new" and not item.get("owner")),
        "stale": bool(stale),
    }


def serialize(item, detail=False):
    fields = ("reference", "business_name", "brand_name", "name", "email", "phone", "business_type", "city", "state", "categories",
              "channels", "stage", "version", "created_at", "updated_at", "stage_since", "owner", "follow_up", "waiting_on_vendor",
              "waiting_note", "source", "gstin", "fssai_number")
    result = {key: item.get(key) for key in fields}
    result.update(id=item["_id"], score=score_of(item.get("scores")), flags=flags(item),
                  samples_summary={"total": len(item.get("samples", [])), "passed": sum(s.get("result") == "passed" for s in item.get("samples", []))},
                  documents_summary={"total": len(item.get("documents", [])), "verified": sum(bool(d.get("verified")) for d in item.get("documents", []))})
    if detail:
        result.update({key: item.get(key, default) for key, default in (
            ("product_summary", ""), ("supply_capacity", ""), ("certifications", ""), ("catalog_url", ""), ("consent_at", None),
            ("scores", {}), ("samples", []), ("documents", []), ("terms", {}), ("approved_channels", []), ("decision_reason", ""),
            ("decided_at", None))})
        result["activity"] = sorted(item.get("activity", []), key=lambda entry: entry["at"], reverse=True)
    else:
        result["message_preview"] = (item.get("product_summary") or "")[:140]
    return result


def attention_query():
    soon = (date.today() + timedelta(days=30)).isoformat()
    return {"$or": [
        {"stage": {"$in": list(OPEN)}, "follow_up": {"$ne": None, "$lte": today()}},
        {"stage": {"$in": list(OPEN)}, "waiting_on_vendor": True},
        {"stage": "new", "owner": ""},
        {"stage": {"$in": list(OPEN) + ["active"]}, "documents.expires_on": {"$ne": None, "$lte": soon}},
    ]}


def build_query(q="", stage="", owner="", category="", attention=False):
    clauses = []
    if stage == "open":
        clauses.append({"stage": {"$in": list(OPEN)}})
    elif stage:
        clauses.append({"stage": stage})
    else:
        clauses.append({"stage": {"$ne": "archived"}})
    if owner == "__none__":
        clauses.append({"owner": ""})
    elif owner:
        clauses.append({"owner": owner})
    if category:
        clauses.append({"categories": category})
    if attention:
        clauses.append(attention_query())
    if q:
        pattern = {"$regex": re.escape(q), "$options": "i"}
        clauses.append({"$or": [{key: pattern} for key in ("reference", "business_name", "brand_name", "name", "email", "phone", "city", "state", "categories", "product_summary", "gstin", "fssai_number")]})
    return {"$and": clauses}


SORTS = {"updated": [("updated_at", -1)], "newest": [("created_at", -1)], "follow_up": [("follow_up", 1), ("updated_at", -1)], "name": [("business_name", 1)]}


@db.guarded
def list_vendors(q="", stage="", owner="", category="", attention=False, sort="updated", page=1, page_size=20):
    items = db.collection("vendors")
    query = build_query(q, stage, owner, category, attention)
    counts = {key: 0 for key in STAGES}
    for group in items.aggregate([{"$group": {"_id": "$stage", "count": {"$sum": 1}}}]):
        if group["_id"] in counts:
            counts[group["_id"]] = group["count"]
    rows = items.find(query, {"activity": 0}).sort(SORTS.get(sort, SORTS["updated"]) + [("_id", -1)]).skip((page - 1) * page_size).limit(page_size)
    owners = sorted(o for o in items.distinct("owner") if o)
    return {"items": [serialize(item) for item in rows], "total": items.count_documents(query), "page": page, "page_size": page_size,
            "counts": counts, "owners": owners, "kpis": kpis()}


def kpis():
    items = db.collection("vendors")
    soon = (date.today() + timedelta(days=30)).isoformat()
    week = now() - timedelta(days=7)
    decided = list(items.find({"decided_at": {"$ne": None}}, {"created_at": 1, "decided_at": 1}).sort("decided_at", -1).limit(200))
    days = [(d["decided_at"] - d["created_at"]).total_seconds() / 86400 for d in decided if d.get("created_at") and d.get("decided_at")]
    return {
        "active": items.count_documents({"stage": "active"}),
        "in_pipeline": items.count_documents({"stage": {"$in": list(PIPELINE)}}),
        "new_this_week": items.count_documents({"created_at": {"$gte": week}}),
        "overdue": items.count_documents({"stage": {"$in": list(OPEN)}, "follow_up": {"$ne": None, "$lt": today()}}),
        "waiting_on_vendor": items.count_documents({"stage": {"$in": list(OPEN)}, "waiting_on_vendor": True}),
        "unassigned": items.count_documents({"stage": "new", "owner": ""}),
        "documents_expiring": items.count_documents({"stage": {"$in": list(OPEN) + ["active"]}, "documents.expires_on": {"$ne": None, "$lte": soon}}),
        "attention": items.count_documents(attention_query()),
        "avg_days_to_decision": round(sum(days) / len(days), 1) if days else None,
    }


@db.guarded
def export_csv(q="", stage="", owner="", category="", attention=False):
    rows = db.collection("vendors").find(build_query(q, stage, owner, category, attention), {"activity": 0}).sort("business_name", 1).limit(5000)
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["Reference", "Business", "Brand", "Stage", "Owner", "Follow-up", "Contact", "Email", "Phone", "City", "State", "GSTIN", "FSSAI",
                     "Categories", "Channels", "Score", "Samples passed", "Documents verified", "Payment terms", "Lead time (days)", "Source", "Created", "Updated"])
    for item in rows:
        s = serialize(item)
        terms = item.get("terms") or {}
        cells = [s["reference"], s["business_name"], s["brand_name"], STAGE_LABELS.get(s["stage"], s["stage"]), s["owner"], s["follow_up"] or "",
                 s["name"], s["email"], s["phone"], s["city"], s["state"], s["gstin"], s["fssai_number"], "; ".join(s["categories"] or []),
                 "; ".join(s["channels"] or []), s["score"] or "", f"{s['samples_summary']['passed']}/{s['samples_summary']['total']}",
                 f"{s['documents_summary']['verified']}/{s['documents_summary']['total']}", terms.get("payment_terms", ""), terms.get("lead_time_days") or "",
                 s["source"], s["created_at"].date().isoformat() if s["created_at"] else "", s["updated_at"].date().isoformat() if s["updated_at"] else ""]
        # Neutralise spreadsheet formulas in supplier-supplied text.
        writer.writerow([f"'{c}" if isinstance(c, str) and c[:1] in ("=", "+", "-", "@") else c for c in cells])
    return out.getvalue()


def duplicates(item):
    keys = [{"email_key": item["email_key"]}] if item.get("email_key") else []
    keys += [{"phone": item["phone"]}] if item.get("phone") else []
    keys += [{"gstin": item["gstin"]}] if item.get("gstin") else []
    if not keys:
        return []
    found = db.collection("vendors").find({"_id": {"$ne": item["_id"]}, "$or": keys}, {"reference": 1, "business_name": 1, "stage": 1}).limit(5)
    return [{"id": d["_id"], "reference": d["reference"], "business_name": d["business_name"], "stage": d.get("stage", "new")} for d in found]


@db.guarded
def get_vendor(ident):
    item = db.collection("vendors").find_one({"_id": ident})
    if not item:
        raise HTTPException(404, "Vendor not found")
    return {**serialize(item, detail=True), "duplicates": duplicates(item)}


@db.guarded
def update_vendor(ident, body: VendorPatch):
    item = db.collection("vendors").find_one({"_id": ident})
    if not item:
        raise HTTPException(404, "Vendor not found")
    if item.get("version") != body.version:
        raise HTTPException(409, "This vendor was changed by someone else. Reload to see the latest before saving.")
    sent = body.model_fields_set - {"version", "by"}
    changes, log, current, by = {}, [], now(), body.by
    for key in ("business_name", "brand_name", "name", "email", "phone", "city", "state", "gstin", "fssai_number", "waiting_note", "approved_channels"):
        if key in sent and getattr(body, key) is not None:
            changes[key] = getattr(body, key)
    if "email" in changes:
        changes["email_key"] = changes["email"].lower()
    if "stage" in sent and body.stage and body.stage != item.get("stage"):
        changes.update(stage=body.stage, stage_since=current)
        reason = (body.decision_reason or "").strip()
        if body.stage in ("active", "declined"):
            changes["decided_at"] = current
            changes["decision_reason"] = reason
        if body.stage != "on_hold" and item.get("waiting_on_vendor"):
            changes["waiting_on_vendor"] = False
        log.append(event("stage", f"Moved from {STAGE_LABELS.get(item.get('stage'), 'New')} to {STAGE_LABELS[body.stage]}" + (f": {reason}" if reason else ""), by, current))
    if "owner" in sent and body.owner is not None and body.owner != item.get("owner", ""):
        changes["owner"] = body.owner
        log.append(event("owner", f"Owner set to {body.owner}" if body.owner else "Owner removed", by, current))
    if "follow_up" in sent:
        value = body.follow_up.isoformat() if body.follow_up else None
        if value != item.get("follow_up"):
            changes["follow_up"] = value
            log.append(event("follow_up", f"Follow-up set for {value}" if value else "Follow-up cleared", by, current))
    if "waiting_on_vendor" in sent and body.waiting_on_vendor is not None and body.waiting_on_vendor != item.get("waiting_on_vendor", False):
        changes["waiting_on_vendor"] = body.waiting_on_vendor
        note = (body.waiting_note or "").strip()
        log.append(event("waiting", f"Waiting on the vendor: {note}" if body.waiting_on_vendor and note else "Waiting on the vendor" if body.waiting_on_vendor else "No longer waiting on the vendor", by, current))
    if "scores" in sent and body.scores is not None:
        changes["scores"] = {key: body.scores.get(key, 0) for key in SCORE_KEYS}
        if changes["scores"] != {key: (item.get("scores") or {}).get(key, 0) for key in SCORE_KEYS}:
            log.append(event("score", f"Scorecard updated ({score_of(changes['scores']) or 'not rated'} / 5)", by, current))
    if "samples" in sent and body.samples is not None:
        changes["samples"] = [s.model_dump(mode="json") for s in body.samples]
        before = {s["id"]: s for s in item.get("samples", [])}
        for s in changes["samples"]:
            old = before.get(s["id"])
            if not old:
                log.append(event("sample", f"Sample added: {s['product']}", by, current))
            elif old.get("result") != s["result"] and s["result"] != "pending":
                log.append(event("sample", f"Sample {s['result']}: {s['product']}", by, current))
    if "documents" in sent and body.documents is not None:
        changes["documents"] = [d.model_dump(mode="json") for d in body.documents]
        before = {d["id"]: d for d in item.get("documents", [])}
        for d in changes["documents"]:
            old = before.get(d["id"])
            label = d["kind"].replace("_", " ").upper() if d["kind"] in ("fssai", "gst", "msme") else d["kind"].replace("_", " ").capitalize()
            if not old:
                log.append(event("document", f"{label} document recorded", by, current))
            elif d["verified"] and not old.get("verified"):
                log.append(event("document", f"{label} document verified", by, current))
    if "terms" in sent and body.terms is not None:
        changes["terms"] = body.terms.model_dump()
        if changes["terms"] != (item.get("terms") or {}):
            log.append(event("terms", "Commercial terms updated", by, current))
    if not changes:
        return get_vendor(ident)
    changes["updated_at"] = current
    update = {"$set": changes, "$inc": {"version": 1}}
    if log:
        update["$push"] = {"activity": {"$each": log}}
    saved = db.collection("vendors").find_one_and_update({"_id": ident, "version": body.version}, update, return_document=ReturnDocument.AFTER)
    if not saved:
        raise HTTPException(409, "This vendor was changed by someone else. Reload to see the latest before saving.")
    return {**serialize(saved, detail=True), "duplicates": duplicates(saved)}


@db.guarded
def add_activity(ident, body: ActivityIn):
    entry = event(body.kind, body.text, body.by)
    saved = db.collection("vendors").find_one_and_update({"_id": ident}, {"$push": {"activity": entry}, "$set": {"updated_at": entry["at"]}}, return_document=ReturnDocument.AFTER)
    if not saved:
        raise HTTPException(404, "Vendor not found")
    return {**serialize(saved, detail=True), "duplicates": duplicates(saved)}


PUBLIC_STAGE = {"new": ("received", "Received", "Your application is with our team."),
                "screening": ("reviewing", "Under review", "Our team is reviewing your range and details."),
                "samples": ("reviewing", "Under review", "We are evaluating your products."),
                "compliance": ("reviewing", "Under review", "We are checking licences and product information."),
                "terms": ("reviewing", "Final steps", "We are discussing the next steps for a partnership."),
                "on_hold": ("reviewing", "Under review", "Your application is with our team."),
                "active": ("approved", "Approved", "Welcome aboard. Our team will be in touch about onboarding."),
                "declined": ("closed", "Not progressing", "Thank you for your interest. We are not able to take this application forward right now."),
                "archived": ("closed", "Closed", "This application is closed.")}


@db.guarded
def public_status(body: StatusCheck, peer: str):
    limit("status", peer, 30, "Too many status checks. Please try again later.")
    item = db.collection("vendors").find_one({"reference": body.reference.upper(), "email_key": body.email.strip().lower()})
    if not item:
        raise HTTPException(404, "We couldn’t find an application with that reference and email.")
    state, label, message = PUBLIC_STAGE.get(item.get("stage", "new"), PUBLIC_STAGE["new"])
    waiting = bool(item.get("waiting_on_vendor")) and item.get("stage") in OPEN
    return {"reference": item["reference"], "business_name": item["business_name"], "state": "action_needed" if waiting else state,
            "label": "Action needed" if waiting else label,
            "message": (item.get("waiting_note") or "Our team needs a little more information. Please check your email or WhatsApp.") if waiting else message,
            "submitted_on": item["created_at"].date().isoformat(), "updated_on": item["updated_at"].date().isoformat()}
