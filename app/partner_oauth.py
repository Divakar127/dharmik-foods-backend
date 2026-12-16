"""OAuth sign-in for partner agents that connect through connector screens (Claude.ai, ChatGPT).

The MCP SDK serves discovery, /register, /authorize, /token and /revoke. This
module stores app registrations, pending sign-ins, codes and tokens in MongoDB,
and runs the sign-in step: a partner approves a connection either with Google
(an email staff linked to the partner) or by entering one of its API keys.

Connections never get more than the partner's scopes, and every call rechecks
the partner: suspending it, removing a scope, revoking the key used to approve
the connection, or revoking the connection in the warehouse takes effect at once.
Only SHA-256 hashes of codes and tokens are stored.
"""
import hashlib
import secrets
import time
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from fastapi import HTTPException
from mcp.server.auth.provider import (AccessToken, AuthorizationCode, AuthorizationParams, AuthorizeError,
                                      RefreshToken, RegistrationError, TokenError, construct_redirect_uri)
from mcp.server.auth.settings import ClientRegistrationOptions, RevocationOptions
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pymongo import DESCENDING, ReturnDocument
from starlette.concurrency import run_in_threadpool

from app import api_clients
from app import mongo_repository as db
from app.core.config import settings

ACCESS_SECONDS = 3600
REFRESH_SECONDS = 30 * 86400
CODE_SECONDS = 300
REQUEST_SECONDS = 15 * 60
MAX_KEY_ATTEMPTS = 5
MAX_REGISTRATIONS_PER_HOUR = 200


def now():
    return datetime.now(timezone.utc)


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def resource_url():
    return f"{settings.public_api_url}/mcp"


def apps():
    return db.collection("partner_oauth_apps")


def sign_ins():
    return db.collection("partner_oauth_requests")


def codes():
    return db.collection("partner_oauth_codes")


def tokens():
    return db.collection("partner_oauth_tokens")


def initialize():
    for collection in (sign_ins(), codes(), tokens(), db.collection("partner_oauth_rate")):
        collection.create_index("expires_at", expireAfterSeconds=0, name="expiry")
    tokens().create_index("grant_id", name="grant")
    tokens().create_index([("partner_id", 1), ("kind", 1)], name="partner_tokens")


def registration_options():
    scopes = list(api_clients.SCOPES)
    return ClientRegistrationOptions(enabled=True, valid_scopes=scopes, default_scopes=scopes)


def revocation_options():
    return RevocationOptions(enabled=True)


def allowed_redirect(uri: str) -> bool:
    """HTTPS on an approved connector host, or http(s) on the user's own machine (desktop agents)."""
    from urllib.parse import urlparse
    parts = urlparse(uri)
    host = (parts.hostname or "").lower()
    if host in ("localhost", "127.0.0.1", "::1"):
        return parts.scheme in ("http", "https")
    hosts = [h.strip().lower() for h in settings.partner_oauth_redirect_hosts.split(",") if h.strip()]
    return parts.scheme == "https" and any(host == h or host.endswith("." + h) for h in hosts)


def active_partner(partner_id, via_key=None):
    """The partner, if it is active and (for key-approved connections) that key is still valid."""
    partner = api_clients.clients().find_one({"_id": partner_id, "status": "active"})
    if not partner:
        return None
    if via_key and not api_clients.keys().count_documents({"_id": via_key, "revoked_at": None}, limit=1):
        return None
    return partner


def principal_for(partner, grant_id):
    return api_clients.Principal(client_id=partner["_id"], name=partner["name"], scopes=tuple(partner.get("scopes", [])),
                                 key_id=f"oauth:{grant_id}", rate_limit_per_minute=partner.get("rate_limit_per_minute", 60))


class PartnerCode(AuthorizationCode):
    partner_id: str
    grant_id: str
    via_key: str | None = None


class PartnerRefresh(RefreshToken):
    partner_id: str
    grant_id: str
    via_key: str | None = None


def issue(app_id, grant):
    """A fresh access and refresh token for one connection (grant)."""
    access, refresh = "dma_" + secrets.token_urlsafe(32), "dmr_" + secrets.token_urlsafe(32)
    at, epoch = now(), time.time()
    shared = {key: grant[key] for key in ("grant_id", "partner_id", "via_key", "via", "app_name", "granted_at", "scopes", "resource")}
    tokens().insert_many([
        {"_id": digest(access), "kind": "access", "client_id": app_id, **shared, "exp": epoch + ACCESS_SECONDS,
         "expires_at": at + timedelta(seconds=ACCESS_SECONDS)},
        {"_id": digest(refresh), "kind": "refresh", "client_id": app_id, **shared, "exp": epoch + REFRESH_SECONDS,
         "expires_at": at + timedelta(seconds=REFRESH_SECONDS), "refreshed_at": at},
    ])
    return OAuthToken(access_token=access, expires_in=ACCESS_SECONDS, scope=" ".join(grant["scopes"]) or None,
                      refresh_token=refresh)


class PartnerOAuthProvider:
    """OAuthAuthorizationServerProvider backed by MongoDB; also accepts partner API keys as bearer tokens."""

    async def get_client(self, client_id: str):
        doc = await run_in_threadpool(apps().find_one, {"_id": client_id})
        return OAuthClientInformationFull.model_validate(doc["info"]) if doc else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        for uri in client_info.redirect_uris or []:
            if not allowed_redirect(str(uri)):
                raise RegistrationError("invalid_redirect_uri",
                                        f"Redirects to {uri.host} are not allowed. Ask Dharmik Foods to approve this app.")

        def save():
            window = f"register:{int(time.time()) // 3600}"
            count = db.collection("partner_oauth_rate").find_one_and_update(
                {"_id": window}, {"$inc": {"count": 1}, "$setOnInsert": {"expires_at": now() + timedelta(hours=2)}},
                upsert=True, return_document=ReturnDocument.AFTER)["count"]
            if count > MAX_REGISTRATIONS_PER_HOUR:
                raise RegistrationError("invalid_client_metadata", "Too many app registrations; try again later")
            apps().insert_one({"_id": client_info.client_id, "info": client_info.model_dump(mode="json", exclude_none=True),
                               "name": client_info.client_name or "", "created_at": now()})
        await run_in_threadpool(save)

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        if params.resource and params.resource.rstrip("/") != resource_url():
            raise AuthorizeError("invalid_target", "This server only issues access to its /mcp endpoint")
        request = secrets.token_urlsafe(32)
        await run_in_threadpool(sign_ins().insert_one, {
            "_id": digest(request), "client_id": client.client_id, "app_name": (client.client_name or "An app")[:80],
            "params": params.model_dump(mode="json"), "attempts": 0,
            "exp": time.time() + REQUEST_SECONDS, "expires_at": now() + timedelta(seconds=REQUEST_SECONDS)})
        return f"{settings.public_api_url}/oauth/partner/sign-in?request={request}"

    async def load_authorization_code(self, client, authorization_code: str):
        doc = await run_in_threadpool(codes().find_one, {"_id": digest(authorization_code), "client_id": client.client_id})
        if not doc:
            return None
        return PartnerCode(code=authorization_code, scopes=doc["scopes"], expires_at=doc["exp"], client_id=doc["client_id"],
                           code_challenge=doc["code_challenge"], redirect_uri=doc["redirect_uri"],
                           redirect_uri_provided_explicitly=doc["redirect_uri_provided_explicitly"], resource=doc.get("resource"),
                           subject=doc["partner_id"], partner_id=doc["partner_id"], grant_id=doc["grant_id"], via_key=doc.get("via_key"))

    async def exchange_authorization_code(self, client, authorization_code: PartnerCode) -> OAuthToken:
        def exchange():
            doc = codes().find_one_and_delete({"_id": digest(authorization_code.code), "client_id": client.client_id})
            if not doc:
                raise TokenError("invalid_grant", "Authorization code was already used")
            if not active_partner(doc["partner_id"], doc.get("via_key")):
                raise TokenError("invalid_grant", "This partner account is not active")
            return issue(client.client_id, doc)
        return await run_in_threadpool(exchange)

    async def load_refresh_token(self, client, refresh_token: str):
        doc = await run_in_threadpool(tokens().find_one, {"_id": digest(refresh_token), "kind": "refresh", "client_id": client.client_id})
        if not doc or doc["exp"] < time.time():
            return None
        return PartnerRefresh(token=refresh_token, client_id=client.client_id, scopes=doc["scopes"], expires_at=int(doc["exp"]),
                              resource=doc.get("resource"), subject=doc["partner_id"], partner_id=doc["partner_id"],
                              grant_id=doc["grant_id"], via_key=doc.get("via_key"))

    async def exchange_refresh_token(self, client, refresh_token: PartnerRefresh, scopes: list[str]) -> OAuthToken:
        def exchange():
            # Rotation: the presented refresh token and the connection's access tokens stop working.
            doc = tokens().find_one_and_delete({"_id": digest(refresh_token.token), "kind": "refresh", "client_id": client.client_id})
            if not doc:
                raise TokenError("invalid_grant", "Refresh token was already used or revoked")
            tokens().delete_many({"grant_id": doc["grant_id"], "kind": "access"})
            if not active_partner(doc["partner_id"], doc.get("via_key")):
                raise TokenError("invalid_grant", "This partner account is not active")
            if scopes:
                doc["scopes"] = [scope for scope in doc["scopes"] if scope in scopes]
            return issue(client.client_id, doc)
        return await run_in_threadpool(exchange)

    async def load_access_token(self, token: str):
        return await run_in_threadpool(verify_bearer, token)

    async def revoke_token(self, token) -> None:
        def revoke():
            doc = tokens().find_one({"_id": digest(token.token)}, {"grant_id": 1})
            if doc:
                tokens().delete_many({"grant_id": doc["grant_id"]})
        await run_in_threadpool(revoke)


def verify_bearer(token: str):
    """Resolve an API key or OAuth access token to the partner it acts for, or None."""
    try:
        if token.startswith(api_clients.KEY_PREFIX):
            principal = api_clients.authenticate(token)
            if principal is None:
                return None
            return AccessToken(token=token, client_id=principal.client_id, scopes=list(principal.scopes),
                               claims={"partner_id": principal.client_id, "name": principal.name, "key_id": principal.key_id,
                                       "rate_limit_per_minute": principal.rate_limit_per_minute})
        if not token.startswith("dma_") or len(token) > 100:
            return None
        doc = tokens().find_one({"_id": digest(token), "kind": "access"})
        if not doc or doc["exp"] < time.time():
            return None
        partner = active_partner(doc["partner_id"], doc.get("via_key"))
        if not partner:
            return None
        allowed = set(partner.get("scopes", []))
        return AccessToken(token=token, client_id=doc["client_id"], scopes=[s for s in doc["scopes"] if s in allowed],
                           expires_at=int(doc["exp"]), resource=doc.get("resource"), subject=partner["_id"],
                           claims={"partner_id": partner["_id"], "name": partner["name"], "key_id": f"oauth:{doc['grant_id']}",
                                   "rate_limit_per_minute": partner.get("rate_limit_per_minute", 60)})
    except Exception:  # noqa: BLE001 - a database outage must read as "not authenticated", never a 500 with details
        import logging
        logging.getLogger("dharmik.partner_oauth").warning("Bearer token verification unavailable")
        return None


# ---- Sign-in step ----------------------------------------------------------------

@db.guarded
def pending(request: str):
    doc = sign_ins().find_one({"_id": digest(request)})
    if not doc or doc["exp"] < time.time():
        return None
    return doc


def granted_scopes(requested, partner):
    allowed = partner.get("scopes", [])
    return sorted(allowed if not requested else [scope for scope in requested if scope in allowed])


@db.guarded
def approve(request_hash: str, partner, via: str, via_key=None) -> str:
    """Finish a sign-in: issue a single-use code and return the app's redirect URL."""
    doc = sign_ins().find_one_and_delete({"_id": request_hash})
    if not doc or doc["exp"] < time.time():
        raise HTTPException(400, "This sign-in expired. Start connecting again from your app.")
    params = AuthorizationParams.model_validate(doc["params"])
    code, grant_id = "dmc_" + secrets.token_urlsafe(32), uuid4().hex
    codes().insert_one({
        "_id": digest(code), "client_id": doc["client_id"], "partner_id": partner["_id"], "grant_id": grant_id,
        "via_key": via_key, "via": via, "app_name": doc["app_name"], "granted_at": now(),
        "scopes": granted_scopes(params.scopes, partner), "code_challenge": params.code_challenge,
        "redirect_uri": str(params.redirect_uri), "redirect_uri_provided_explicitly": params.redirect_uri_provided_explicitly,
        "resource": params.resource, "exp": time.time() + CODE_SECONDS, "expires_at": now() + timedelta(seconds=CODE_SECONDS)})
    api_clients.record(principal_for(partner, grant_id), "connect_app", True, target=f"{doc['app_name']} via {via}")
    return construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state)


@db.guarded
def deny(request: str) -> str | None:
    doc = sign_ins().find_one_and_delete({"_id": digest(request)})
    if not doc:
        return None
    params = AuthorizationParams.model_validate(doc["params"])
    return construct_redirect_uri(str(params.redirect_uri), error="access_denied",
                                  error_description="The partner declined the connection", state=params.state)


@db.guarded
def approve_with_key(request: str, key: str):
    """Approve with a partner API key. Returns (redirect URL, None) or (None, error message)."""
    doc = sign_ins().find_one_and_update({"_id": digest(request), "attempts": {"$lt": MAX_KEY_ATTEMPTS}},
                                         {"$inc": {"attempts": 1}}, return_document=ReturnDocument.AFTER)
    if not doc or doc["exp"] < time.time():
        sign_ins().delete_one({"_id": digest(request)})
        return None, "This sign-in expired or had too many attempts. Start connecting again from your app."
    principal = api_clients.authenticate(key.strip()) if key else None
    if principal is None:
        left = MAX_KEY_ATTEMPTS - doc["attempts"]
        if left <= 0:
            sign_ins().delete_one({"_id": doc["_id"]})
            return None, "Too many attempts. Start connecting again from your app."
        return None, f"That key is not valid, revoked, or its partner account is suspended. {left} attempt{'s' if left != 1 else ''} left."
    partner = api_clients.clients().find_one({"_id": principal.client_id})
    return approve(doc["_id"], partner, via=f"key {key.strip()[:12]}…", via_key=principal.key_id), None


@db.guarded
def start_google(request: str):
    from app import commerce
    if not pending(request):
        raise HTTPException(400, "This sign-in expired. Start connecting again from your app.")
    return commerce.google_start(redirect_uri=google_redirect_uri(), extra={"partner_request": digest(request)})["url"]


def google_redirect_uri():
    return f"{settings.public_api_url}/oauth/partner/google/callback"


def google_enabled():
    from app import commerce
    return settings.partner_google_sign_in and commerce.google_configured()


@db.guarded
def finish_google(state: str, code: str):
    """Returns (redirect URL, None) or (None, error message) after Google sign-in."""
    from app import commerce
    saved = db.collection("oauth_states").find_one_and_delete(
        {"_id": commerce.digest(state), "expires_at": {"$gt": now()}, "partner_request": {"$exists": True}})
    if not saved:
        raise HTTPException(400, "This sign-in expired or was already used. Start connecting again from your app.")
    claims = commerce.verify_google(code, saved, redirect_uri=google_redirect_uri())
    email = claims["email"].strip().lower()
    partner = api_clients.clients().find_one({"sign_in_emails": email, "status": "active"})
    if not partner:
        return None, (f"{email} is not linked to an active Dharmik Foods partner account. "
                      "Ask Dharmik Foods to add it, or connect with your partner API key instead.")
    return approve(saved["partner_request"], partner, via=f"Google {email}"), None


# ---- Warehouse view of connections -------------------------------------------------

@db.guarded
def list_connections(partner_id: str):
    seen, items = set(), []
    for doc in tokens().find({"partner_id": partner_id, "kind": "refresh"}).sort("refreshed_at", DESCENDING).limit(200):
        if doc["grant_id"] in seen or doc["exp"] < time.time():
            continue
        seen.add(doc["grant_id"])
        items.append({"id": doc["grant_id"], "app_name": doc.get("app_name", ""), "via": doc.get("via", ""),
                      "scopes": doc["scopes"], "granted_at": _iso(doc.get("granted_at")), "last_refreshed_at": _iso(doc.get("refreshed_at"))})
    return items


@db.guarded
def revoke_connection(partner_id: str, grant_id: str):
    result = tokens().delete_many({"partner_id": partner_id, "grant_id": grant_id})
    if not result.deleted_count:
        raise HTTPException(404, "Connection not found")
    return {"revoked": grant_id}


def _iso(value):
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()
