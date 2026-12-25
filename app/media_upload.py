"""Images from partner agents: fetched from a link, sent as data, or uploaded through a one-time link.

Language models cannot type out a photo's bytes, so agents hand images over in one of three ways:
ChatGPT passes a file link, agents that can run commands send the file to a one-time upload link, and
people can open that same link in a browser. All of them end in experience.upload_image, exactly like
a warehouse upload: converted to WebP, saved to media storage and recorded in MongoDB.
"""
import base64
import binascii
import hashlib
import ipaddress
import secrets
import socket
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin, urlsplit

import urllib3
from fastapi import HTTPException
from pymongo import ReturnDocument

from app import experience
from app import mongo_repository as db
from app.core.actor import acting_as, current_actor
from app.core.config import settings

LINK_MINUTES = 30
MAX_REDIRECTS = 3
FETCH_SECONDS = 25
MAX_BASE64 = 2_000_000
NAT64 = ipaddress.ip_network("64:ff9b::/96")
AZURE_HOST = ipaddress.ip_address("168.63.129.16")  # Azure's internal service, on a public-looking address.


def now():
    return datetime.now(timezone.utc)


def links():
    return db.collection("media_uploads")


def initialize():
    links().create_index("delete_at", expireAfterSeconds=0, name="expiry")


def require_permanent_storage():
    """The hosted server's own disk is wiped on restart, so a link to it would break. Refuse instead."""
    if settings.media_storage != "azure" and settings.public_api_url.startswith("https://"):
        raise HTTPException(503, "Permanent image storage is not set up on the server yet, so images cannot be uploaded. Ask Dharmik Foods to turn it on.")


def store(data):
    require_permanent_storage()
    if not data:
        raise HTTPException(422, "The image is empty")
    saved = experience.upload_image(data)
    return {"url": saved["url"], "width": saved["width"], "height": saved["height"], "bytes": saved["bytes"], "expires": "never",
            "next": "Use url as image_url or in gallery_images with create_product or update_product. Nothing shows in the store until then."}


# ---- From a link -------------------------------------------------------------------------
def is_public(address):
    if address.version == 6 and (address.ipv4_mapped or address.sixtofour or address.teredo or address in NAT64):
        return False
    return address.is_global and not address.is_multicast and address != AZURE_HOST


def public_address(host):
    """An address for host, only when everything it resolves to is on the public internet."""
    try:
        found = {row[4][0] for row in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)}
    except (OSError, UnicodeError):
        raise HTTPException(422, "The image link's website could not be found") from None
    addresses = [ipaddress.ip_address(value.split("%")[0]) for value in found]
    if not addresses or not all(map(is_public, addresses)):
        raise HTTPException(422, "The image link must point to a public website")
    return str(min(addresses, key=lambda a: a.version))


def fetch(url):
    """Download an image from a public HTTPS link. Connects to the address that was checked, so a name cannot
    be switched to a private address in between, and checks every redirect the same way."""
    deadline = time.monotonic() + FETCH_SECONDS
    for _ in range(MAX_REDIRECTS + 1):
        try:
            parsed = urlsplit(url)
            port = parsed.port
        except ValueError:
            raise HTTPException(422, "The image link is not valid") from None
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or port not in (None, 443) or any(c.isspace() for c in url):
            raise HTTPException(422, "Use a plain https:// image link")
        host = parsed.hostname
        path = (parsed.path or "/") + (f"?{parsed.query}" if parsed.query else "")
        with urllib3.HTTPSConnectionPool(public_address(host), 443, server_hostname=host, assert_hostname=host, retries=False,
                                         timeout=urllib3.Timeout(connect=8, read=10)) as pool:
            try:
                reply = pool.request("GET", path, headers={"Host": host, "Accept": "image/png,image/jpeg,image/webp", "User-Agent": "DharmikFoods/1.0"},
                                     redirect=False, preload_content=False, decode_content=False)
                try:
                    if reply.status in (301, 302, 303, 307, 308) and reply.headers.get("Location"):
                        url = urljoin(url, reply.headers["Location"])
                        continue
                    if reply.status != 200:
                        raise HTTPException(422, f"The image link answered with HTTP {reply.status}. It may have expired.")
                    data = bytearray()
                    for chunk in reply.stream(65536):
                        data += chunk
                        if len(data) > experience.MAX_UPLOAD:
                            raise HTTPException(413, "Images must be 8 MB or smaller")
                        if time.monotonic() > deadline:
                            raise HTTPException(504, "The image took too long to download")
                    return bytes(data)
                finally:
                    reply.close()
            except urllib3.exceptions.HTTPError:
                raise HTTPException(422, "The image could not be downloaded from that link") from None
    raise HTTPException(422, "The image link redirects too many times")


def from_link(url):
    require_permanent_storage()
    return store(fetch(url))


# ---- From data ---------------------------------------------------------------------------
def from_base64(value):
    require_permanent_storage()
    if value.startswith("data:"):
        value = value.partition(",")[2]
    try:
        data = base64.b64decode("".join(value.split()), validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(422, "The image data is not valid base64. Use create_image_upload to send the file itself.") from None
    return store(data)


# ---- One-time upload links ---------------------------------------------------------------
def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


@db.guarded
def create_link(client_id):
    require_permanent_storage()
    token, upload_id, at = secrets.token_urlsafe(32), secrets.token_hex(16), now()
    links().insert_one({"_id": digest(token), "upload_id": upload_id, "client_id": client_id, "actor": current_actor.get(), "status": "waiting",
                        "created_at": at, "expires_at": at + timedelta(minutes=LINK_MINUTES), "delete_at": at + timedelta(days=1)})
    url = f"{settings.public_api_url}/api/v1/media/uploads/{token}"
    return {"upload_id": upload_id, "upload_url": url, "link_works_for_minutes": LINK_MINUTES, "max_bytes": experience.MAX_UPLOAD,
            "command": f'curl -sS -T "IMAGE_FILE" "{url}"',
            "how": "If you can run commands, run the command with your image file; it prints the permanent image url. Otherwise ask your user to open "
                   "upload_url in a browser and choose the image, then call get_uploaded_image with upload_id. The link takes one image; "
                   "the time limit is only for uploading, the saved image does not expire."}


@db.guarded
def link_open(token):
    return bool(links().find_one({"_id": digest(token), "status": "waiting", "expires_at": {"$gt": now()}}, {"_id": 1}))


@db.guarded
def receive(token, data):
    """Save the file sent to a one-time link. A file that is not a usable image leaves the link open for another try."""
    key = {"_id": digest(token)}
    link = links().find_one_and_update({**key, "status": "waiting", "expires_at": {"$gt": now()}}, {"$set": {"status": "saving"}},
                                       return_document=ReturnDocument.AFTER)
    if not link:
        raise HTTPException(410, "This upload link has expired or was already used. Ask for a new one.")
    try:
        with acting_as(link["actor"]):
            result = store(data)
    except BaseException:
        links().update_one(key, {"$set": {"status": "waiting"}})
        raise
    links().update_one(key, {"$set": {"status": "done", "result": result}})
    return result


@db.guarded
def uploaded(upload_id, client_id):
    link = links().find_one({"upload_id": upload_id, "client_id": client_id})
    if not link:
        raise HTTPException(404, "Upload not found. Create a new link with create_image_upload.")
    if link["status"] == "done":
        return {"status": "done", **link["result"]}
    if link["expires_at"].replace(tzinfo=timezone.utc) <= now():
        return {"status": "expired", "next": "Nothing was uploaded in time. Create a new link with create_image_upload."}
    return {"status": "waiting", "next": "No image yet. Ask your user to finish the upload, then call this again."}
