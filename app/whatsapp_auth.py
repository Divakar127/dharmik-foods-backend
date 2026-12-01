"""WhatsApp OTP authentication; codes are hashed, limited, expiring and single-use."""
import hashlib
import hmac
import secrets
from datetime import timedelta
from uuid import uuid4

import requests
from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app import commerce, mongo_repository as db
from app.core.config import settings


def configured():
    return bool(settings.whatsapp_access_token.get_secret_value() and settings.whatsapp_phone_number_id
                and settings.whatsapp_otp_template and len(settings.whatsapp_otp_secret.get_secret_value()) >= 32)


def code_hash(phone, challenge, code):
    return hmac.new(settings.whatsapp_otp_secret.get_secret_value().encode(),
                    f"{phone}:{challenge}:{code}".encode(), hashlib.sha256).hexdigest()


def send_code(phone, code):
    body = {"messaging_product": "whatsapp", "to": phone.lstrip("+"), "type": "template",
            "template": {"name": settings.whatsapp_otp_template,
                         "language": {"code": settings.whatsapp_template_language},
                         "components": [
                             {"type": "body", "parameters": [{"type": "text", "text": code}]},
                             {"type": "button", "sub_type": "url", "index": "0",
                              "parameters": [{"type": "text", "text": code}]}]}}
    try:
        # No automatic retries: a timeout may already have sent the message.
        response = requests.post(
            f"https://graph.facebook.com/{settings.whatsapp_graph_version}/{settings.whatsapp_phone_number_id}/messages",
            headers={"Authorization": "Bearer " + settings.whatsapp_access_token.get_secret_value()},
            json=body, timeout=10)
        response.raise_for_status()
        if not response.json().get("messages"):
            raise ValueError("Message was not accepted")
    except (requests.RequestException, ValueError):
        raise HTTPException(503, "WhatsApp could not accept the code request. Please wait before trying again.") from None


@db.guarded
def start(phone):
    if not configured():
        raise HTTPException(503, "WhatsApp sign-in is not available yet. Please use another sign-in option.")
    now = commerce.now()
    # Five sends per phone per hour, shared across workers.
    bucket = f"otp:{commerce.digest(phone)}:{int(now.timestamp()) // 3600}"
    record = db.collection("auth_limits").find_one_and_update({"_id": bucket},
        {"$inc": {"count": 1}, "$setOnInsert": {"expires_at": now + timedelta(hours=2)}},
        upsert=True, return_document=ReturnDocument.AFTER)
    if record["count"] > 5:
        raise HTTPException(429, "Too many code requests for this number. Please try again later.")
    challenge = secrets.token_urlsafe(32)
    code = f"{secrets.randbelow(1000000):06d}"
    key = commerce.digest(phone)
    try:
        db.collection("otp_challenges").find_one_and_update(
            {"_id": key, "$or": [{"resend_after": {"$lte": now}}, {"resend_after": {"$exists": False}}]},
            {"$set": {"challenge": challenge, "phone": phone, "code_hash": code_hash(phone, challenge, code),
                      "expires_at": now + timedelta(minutes=5), "resend_after": now + timedelta(seconds=60),
                      "attempts": 0, "sent": False}}, upsert=True)
    except DuplicateKeyError:
        raise HTTPException(429, "Please wait 60 seconds before requesting another code.") from None
    try:
        send_code(phone, code)
    except HTTPException:
        db.collection("otp_challenges").update_one({"_id": key, "challenge": challenge}, {"$unset": {"code_hash": ""}})
        raise
    db.collection("otp_challenges").update_one({"_id": key, "challenge": challenge}, {"$set": {"sent": True}})
    return {"challenge_id": challenge, "expires_in": 300, "retry_after": 60,
            "message": "Code requested on WhatsApp. Enter the six-digit code to continue."}


@db.guarded
def verify(phone, challenge, code, guest_token=""):
    if not configured():
        raise HTTPException(503, "WhatsApp sign-in is not available yet.")
    query = {"_id": commerce.digest(phone), "challenge": challenge, "sent": True,
             "expires_at": {"$gt": commerce.now()}, "attempts": {"$lt": 5}}
    saved = db.collection("otp_challenges").find_one_and_update(query, {"$inc": {"attempts": 1}},
                                                               return_document=ReturnDocument.AFTER)
    if not saved or not hmac.compare_digest(saved.get("code_hash", ""), code_hash(phone, challenge, code)):
        raise HTTPException(401, "Code is incorrect, expired or used. Request a new code if needed.")
    token = secrets.token_urlsafe(32)

    def commit(session):
        consumed = db.collection("otp_challenges").find_one_and_delete(
            {"_id": saved["_id"], "challenge": challenge, "code_hash": saved["code_hash"],
             "expires_at": {"$gt": commerce.now()}, "attempts": {"$lte": 5}}, session=session)
        if not consumed:
            raise HTTPException(401, "Code expired or was already used. Request a new code.")
        now = commerce.now()
        # A self-reported phone on a Google account is never enough to merge identities.
        user = db.collection("users").find_one_and_update({"whatsapp_phone": phone}, {
            "$setOnInsert": {"_id": uuid4().hex, "name": "Customer", "email": "", "email_verified": False,
                             "created_at": now, "identity_provider": "whatsapp"},
            "$set": {"phone": phone, "phone_verified": True, "last_login_at": now, "updated_at": now}},
            upsert=True, return_document=ReturnDocument.AFTER, session=session)
        db.collection("customer_sessions").insert_one({"_id": commerce.digest(token), "user_id": user["_id"],
            "created_at": now, "expires_at": now + timedelta(days=7)}, session=session)
        if commerce.valid_token(guest_token):
            commerce.merge_guest(user, guest_token, session=session)
        commerce.record_login(user["_id"], "whatsapp", now, session)
        return user

    user = db.transaction(commit)
    return {"token": token, "user": commerce.public_user(user)}
