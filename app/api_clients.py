"""Partner API clients for the remote MCP endpoint.

Each client (a partner company) has its own scopes, revocable API keys, a
per-minute rate limit and an activity log. Only a SHA-256 hash of each key is
stored; the key itself is shown once, when it is issued.
"""
import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from pymongo import ASCENDING, DESCENDING, ReturnDocument

from app import mongo_repository as db

SCOPES: dict[str, str] = {
    "catalog:read": "Read the full catalog including drafts, stock, product families, homepage banners and delivery settings",
    "products:write": "Create products and edit any product field",
    "inventory:write": "Change stock, storage location, best-before date and sold-out status",
    "pricing:write": "Change selling price, original price and discount display",
    "products:delete": "Delete products",
    "families:write": "Create and edit product families",
    "homepage:write": "Edit homepage banners",
    "media:write": "Upload product and banner images",
    "delivery:write": "Edit delivery PIN code coverage",
    "insights:read": "Read sales reports and the list of work waiting (no customer details)",
    "customers:read": "Search customers, including private contact details",
    "orders:read": "Read orders and returns, including names, phone numbers and addresses",
    "orders:write": "Pack, ship and deliver orders, book couriers, and handle returns without refunding",
    "refunds:write": "Cancel orders and send money back to customers",
    "promotions:manage": "See, create and change promo codes, combo packs and gift boxes",
    "support:manage": "Handle reviews, contact messages and back-in-stock requests, including contact details",
    "settings:manage": "See and change cash on delivery, return window, delivery slots, loyalty points and reminders",
    "vendors:manage": "See and update suppliers, including their contact and business details",
}
Scope = Literal[tuple(SCOPES)]
KEY_PREFIX = "dmk_"
EMAIL = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"
MAX_SIGN_IN_EMAILS = 20
MAX_ACTIVE_KEYS = 5
ACTIVITY_DAYS = 180


def now():
    return datetime.now(timezone.utc)


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def clean_emails(values):
    """Lower-cased, de-duplicated Google sign-in emails for a partner."""
    import re
    cleaned = sorted({v.strip().lower() for v in values if v.strip()})
    for value in cleaned:
        if len(value) > 254 or not re.match(EMAIL, value):
            raise ValueError(f"Not a valid email address: {value}")
    return cleaned


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ClientCreate(Input):
    name: str = Field(min_length=2, max_length=100)
    contact_email: str = Field(default="", max_length=254, pattern=r"^$|^[^@\s]+@[^@\s]+\.[^@\s]+$")
    notes: str = Field(default="", max_length=1000)
    scopes: list[Scope] = Field(default_factory=lambda: ["catalog:read"], max_length=len(SCOPES))
    rate_limit_per_minute: int = Field(default=60, ge=5, le=600)
    sign_in_emails: list[str] = Field(default_factory=list, max_length=MAX_SIGN_IN_EMAILS)

    @field_validator("scopes")
    @classmethod
    def unique(cls, values):
        return sorted(set(values))

    @field_validator("sign_in_emails")
    @classmethod
    def emails(cls, values):
        return clean_emails(values)


class ClientPatch(Input):
    version: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=2, max_length=100)
    contact_email: str | None = Field(default=None, max_length=254, pattern=r"^$|^[^@\s]+@[^@\s]+\.[^@\s]+$")
    notes: str | None = Field(default=None, max_length=1000)
    scopes: list[Scope] | None = Field(default=None, max_length=len(SCOPES))
    rate_limit_per_minute: int | None = Field(default=None, ge=5, le=600)
    status: Literal["active", "suspended"] | None = None
    sign_in_emails: list[str] | None = Field(default=None, max_length=MAX_SIGN_IN_EMAILS)

    @field_validator("scopes")
    @classmethod
    def unique(cls, values):
        return None if values is None else sorted(set(values))

    @field_validator("sign_in_emails")
    @classmethod
    def emails(cls, values):
        return None if values is None else clean_emails(values)


class KeyCreate(Input):
    label: str = Field(default="", max_length=60)


@dataclass(frozen=True)
class Principal:
    """An authenticated API client, resolved from one of its keys."""
    client_id: str
    name: str
    scopes: tuple[str, ...]
    key_id: str
    rate_limit_per_minute: int

    @property
    def actor(self):
        return f"api:{self.client_id}"


def clients():
    return db.collection("api_clients")


def keys():
    return db.collection("api_keys")


def activity():
    return db.collection("api_activity")


def initialize():
    keys().create_index("hash", unique=True, name="key_hash")
    keys().create_index([("client_id", ASCENDING), ("created_at", DESCENDING)], name="client_keys")
    activity().create_index([("at", DESCENDING)], name="recent")
    activity().create_index([("client_id", ASCENDING), ("at", DESCENDING)], name="client_recent")
    activity().create_index("at", expireAfterSeconds=ACTIVITY_DAYS * 86400, name="retention")
    db.collection("api_rate").create_index("expires_at", expireAfterSeconds=0, name="expiry")
    clients().create_index("sign_in_emails", name="sign_in_emails")


def key_view(doc):
    return {"id": doc["_id"], "label": doc.get("label", ""), "prefix": doc["prefix"],
            "created_at": doc["created_at"].isoformat(),
            "last_used_at": doc["last_used_at"].isoformat() if doc.get("last_used_at") else None,
            "revoked_at": doc["revoked_at"].isoformat() if doc.get("revoked_at") else None}


def client_view(doc, key_docs=None):
    view = {k: doc.get(k) for k in ("name", "contact_email", "notes", "scopes", "rate_limit_per_minute", "status", "version", "created_by")}
    view["sign_in_emails"] = doc.get("sign_in_emails", [])
    view["id"] = doc["_id"]
    view["kind"] = doc.get("kind", "partner")
    view["created_at"] = doc["created_at"].isoformat()
    view["updated_at"] = doc["updated_at"].isoformat()
    if key_docs is not None:
        view["keys"] = [key_view(k) for k in key_docs]
    return view


@db.guarded
def list_clients():
    docs = list(clients().find().sort("created_at", DESCENDING).limit(500))
    by_client: dict[str, list] = {}
    for key in keys().find({"client_id": {"$in": [d["_id"] for d in docs]}}).sort("created_at", DESCENDING):
        by_client.setdefault(key["client_id"], []).append(key)
    return {"items": [client_view(d, by_client.get(d["_id"], [])) for d in docs], "scopes": SCOPES}


@db.guarded
def get_client(ident):
    doc = clients().find_one({"_id": ident})
    if not doc:
        raise HTTPException(404, "API client not found")
    return client_view(doc, list(keys().find({"client_id": ident}).sort("created_at", DESCENDING)))


def ensure_emails_free(emails, ident=None):
    """A Google account can sign in for one partner only."""
    if not emails:
        return
    query = {"sign_in_emails": {"$in": emails}}
    if ident:
        query["_id"] = {"$ne": ident}
    other = clients().find_one(query, {"name": 1, "sign_in_emails": 1})
    if other:
        taken = sorted(set(emails) & set(other.get("sign_in_emails", [])))
        raise HTTPException(409, f"{', '.join(taken)} already signs in for {other['name']}")


@db.guarded
def create_client(body: ClientCreate, by="warehouse"):
    ensure_emails_free(body.sign_in_emails)
    at = now()
    doc = {"_id": uuid4().hex, **body.model_dump(), "kind": "partner", "status": "active", "version": 1,
           "created_at": at, "updated_at": at, "created_by": by}
    clients().insert_one(doc)
    return client_view(doc, [])


@db.guarded
def update_client(ident, body: ClientPatch):
    changes = {k: v for k, v in body.model_dump(exclude={"version"}).items() if v is not None}
    if body.sign_in_emails:
        ensure_emails_free(body.sign_in_emails, ident)
    doc = clients().find_one_and_update({"_id": ident, "version": body.version},
                                        {"$set": {**changes, "updated_at": now()}, "$inc": {"version": 1}},
                                        return_document=ReturnDocument.AFTER)
    if not doc:
        if clients().count_documents({"_id": ident}, limit=1):
            raise HTTPException(409, "This client changed; reload before saving")
        raise HTTPException(404, "API client not found")
    return get_client(ident)


@db.guarded
def issue_key(ident, body: KeyCreate):
    client = clients().find_one({"_id": ident})
    if not client:
        raise HTTPException(404, "API client not found")
    if keys().count_documents({"client_id": ident, "revoked_at": None}) >= MAX_ACTIVE_KEYS:
        raise HTTPException(409, f"A client can have at most {MAX_ACTIVE_KEYS} active keys; revoke one first")
    secret = KEY_PREFIX + secrets.token_urlsafe(32)
    doc = {"_id": uuid4().hex, "client_id": ident, "label": body.label, "prefix": secret[:12],
           "hash": hash_key(secret), "created_at": now(), "last_used_at": None, "revoked_at": None}
    keys().insert_one(doc)
    # The plaintext key is returned once and never stored.
    return {**key_view(doc), "key": secret}


@db.guarded
def revoke_key(ident, key_id):
    result = keys().update_one({"_id": key_id, "client_id": ident, "revoked_at": None}, {"$set": {"revoked_at": now()}})
    if not result.matched_count:
        raise HTTPException(404, "Active key not found")
    return get_client(ident)


@db.guarded
def authenticate(token: str) -> Principal | None:
    """Resolve a presented API key to its client, or None if unknown, revoked or suspended."""
    if not token.startswith(KEY_PREFIX) or not 20 <= len(token) <= 100:
        return None
    key = keys().find_one({"hash": hash_key(token), "revoked_at": None})
    if not key:
        return None
    client = clients().find_one({"_id": key["client_id"], "status": "active"})
    if not client:
        return None
    at = now()
    # Record usage at most every five minutes per key, to keep authentication cheap.
    keys().update_one({"_id": key["_id"], "$or": [{"last_used_at": None}, {"last_used_at": {"$lt": at - timedelta(minutes=5)}}]},
                      {"$set": {"last_used_at": at}})
    return Principal(client_id=client["_id"], name=client["name"], scopes=tuple(client.get("scopes", [])),
                     key_id=key["_id"], rate_limit_per_minute=client.get("rate_limit_per_minute", 60))


@db.guarded
def within_rate_limit(principal: Principal) -> bool:
    at = now()
    window = f"{principal.client_id}:{int(at.timestamp()) // 60}"
    record = db.collection("api_rate").find_one_and_update(
        {"_id": window}, {"$inc": {"count": 1}, "$setOnInsert": {"expires_at": at + timedelta(minutes=5)}},
        upsert=True, return_document=ReturnDocument.AFTER)
    return record["count"] <= principal.rate_limit_per_minute


def record(principal: Principal, tool: str, ok: bool, *, target: str = "", error: str = "", write: bool = False):
    """Append to the client's activity log. Failures to log never break the request."""
    try:
        activity().insert_one({"_id": uuid4().hex, "at": now(), "client_id": principal.client_id,
                               "client_name": principal.name, "key_id": principal.key_id, "tool": tool,
                               "write": write, "ok": ok, "target": target[:200], "error": error[:300]})
    except Exception:  # noqa: BLE001 - audit logging must not take the endpoint down
        pass


@db.guarded
def list_activity(client_id: str = "", writes_only: bool = False, page: int = 1, page_size: int = 50):
    query: dict = {}
    if client_id:
        query["client_id"] = client_id
    if writes_only:
        query["write"] = True
    total = activity().count_documents(query)
    docs = activity().find(query).sort("at", DESCENDING).skip((page - 1) * page_size).limit(page_size)
    items = [{**{k: d.get(k) for k in ("client_id", "client_name", "tool", "write", "ok", "target", "error")},
              "id": d["_id"], "at": d["at"].isoformat()} for d in docs]
    return {"items": items, "total": total, "page": page, "page_size": page_size}
