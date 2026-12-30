"""Longer guidance for a product: benefits, habits, how to use it, what to avoid, recipes and videos.

One guide covers every pack size of a variety. Staff write a draft, send it for review, and a
reviewer approves it. Shoppers only ever see the last approved copy, so editing never changes the
store by itself. Every health benefit or effect must name where it comes from.
"""
import re
from datetime import datetime, timezone
from typing import Literal
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from pymongo.errors import DuplicateKeyError

from app import families as family_store
from app import mongo_repository as db
from app.claims import MEDICAL
from app.schemas import ProductWrite

CLAIMS = {"benefits": "Health benefits", "effects": "What it changes"}


def https(value):
    parsed = urlsplit(value)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or any(c.isspace() for c in value):
        raise ValueError("Use a full link that starts with https://")
    return value


class Part(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Point(Part):
    text: str = Field(min_length=3, max_length=400)
    source: str = Field(default="", max_length=200)
    source_url: str = Field(default="", max_length=1000)

    @field_validator("source_url")
    @classmethod
    def safe_link(cls, value):
        return https(value) if value else value


class Recipe(Part):
    title: str = Field(min_length=2, max_length=120)
    summary: str = Field(default="", max_length=240)
    minutes: int | None = Field(default=None, ge=1, le=2880)
    serves: int | None = Field(default=None, ge=1, le=100)
    image_url: str = Field(default="", max_length=1000)
    ingredients: list[str] = Field(default_factory=list, max_length=40)
    steps: list[str] = Field(default_factory=list, max_length=30)

    @field_validator("image_url")
    @classmethod
    def safe_image(cls, value):
        return ProductWrite.safe_image(value)

    @field_validator("ingredients", "steps")
    @classmethod
    def clean_lines(cls, values):
        lines = [value.strip() for value in values if value.strip()]
        if any(len(line) > 600 for line in lines):
            raise ValueError("Keep each line under 600 characters")
        return lines


def youtube_id(url):
    """The video number in any kind of YouTube link, or an empty string."""
    parsed = urlsplit(url)
    host = (parsed.hostname or "").removeprefix("www.").removeprefix("m.")
    found = ""
    if host == "youtu.be":
        found = parsed.path.strip("/")
    elif host in ("youtube.com", "youtube-nocookie.com"):
        parts = parsed.path.strip("/").split("/")
        found = parse_qs(parsed.query).get("v", [""])[0] if parts[0] == "watch" else parts[1] if len(parts) > 1 and parts[0] in ("shorts", "embed", "live") else ""
    return found if re.fullmatch(r"[A-Za-z0-9_-]{11}", found) else ""


class Video(Part):
    title: str = Field(min_length=2, max_length=120)
    url: str = Field(max_length=1000)
    poster_url: str = Field(default="", max_length=1000)

    @field_validator("url")
    @classmethod
    def playable(cls, value):
        https(value)
        if not youtube_id(value) and not re.search(r"\.(mp4|webm)$", urlsplit(value).path, re.I):
            raise ValueError("Use a YouTube link, or a link to an .mp4 or .webm video")
        return value

    @field_validator("poster_url")
    @classmethod
    def safe_poster(cls, value):
        return ProductWrite.safe_image(value)


class Guide(Part):
    benefits: list[Point] = Field(default_factory=list, max_length=8)
    effects: list[Point] = Field(default_factory=list, max_length=8)
    habits: list[Point] = Field(default_factory=list, max_length=8)
    usage: list[Point] = Field(default_factory=list, max_length=8)
    avoid: list[Point] = Field(default_factory=list, max_length=8)
    recipes: list[Recipe] = Field(default_factory=list, max_length=12)
    videos: list[Video] = Field(default_factory=list, max_length=4)


class Draft(Part):
    version: int = Field(ge=0)
    guide: Guide


class Step(Part):
    """One move along the way from draft to store, and who made it."""
    version: int = Field(ge=1)
    name: str = Field(min_length=2, max_length=80)


class Approval(Step):
    checked: Literal[True]


def problems(guide: Guide):
    """Everything that must be put right before a guide can be sent for review."""
    found = []
    for part, label in CLAIMS.items():
        for number, point in enumerate(getattr(guide, part), 1):
            word = MEDICAL.search(point.text)
            if word:
                found.append(f"{label} {number}: take out “{word.group(0)}”. A food can't be described as treating or preventing an illness.")
            if not point.source:
                found.append(f"{label} {number}: say where this comes from, such as a study or an official food table.")
    for number, recipe in enumerate(guide.recipes, 1):
        if not recipe.ingredients or not recipe.steps:
            found.append(f"Recipe {number}: add its ingredients and steps.")
    if not any(getattr(guide, name) for name in Guide.model_fields):
        found.append("Write at least one part of the guide first.")
    return found


def now():
    return datetime.now(timezone.utc)


def group_of(product):
    return product.get("variant_group") or f"product-{product['_id']}"


def find_product(product_id):
    product = db.collection("products").find_one({"_id": product_id})
    if product is None:
        raise HTTPException(404, "Product not found")
    return product


def find_guide(product):
    # Renaming a variety gives it a new group, so the product numbers saved with the guide still lead back to it.
    rows = db.collection("product_guides")
    return rows.find_one({"group": group_of(product)}) or rows.find_one({"product_ids": product["_id"]})


def state_of(doc):
    """none, draft, review or live; `editing` marks a live guide with newer, unapproved changes."""
    if not doc:
        return {"state": "none", "editing": False}
    live = bool(doc.get("live"))
    if doc["stage"] == "approved":
        return {"state": "live" if live else "draft", "editing": False}
    return {"state": doc["stage"], "editing": live}


def filled(guide):
    return {name: len(guide.get(name) or []) for name in Guide.model_fields} if guide else {name: 0 for name in Guide.model_fields}


def names(product):
    return {"name": product.get("variety_name") or product["name"], "brand": product.get("brand", ""), "image_url": product.get("image_url", "")}


def present(product, doc):
    doc = doc or {}
    guide = Guide(**(doc.get("draft") or {}))
    packs = list(db.collection("products").find({"variant_group": product["variant_group"]}, {"pack_size": 1, "price_amount": 1}).sort("price_amount", 1)) if product.get("variant_group") else [product]
    return {"product": {"id": product["_id"], **names(product), "category": product["category"], "status": product["status"], "packs": [pack["pack_size"] for pack in packs]},
        "guide": guide.model_dump(), "version": doc.get("version", 0), **state_of(doc), "problems": problems(guide),
        "history": [{**entry, "at": entry["at"].isoformat()} for entry in reversed(doc.get("history", []))]}


@db.guarded
def read(product_id):
    product = find_product(product_id)
    return present(product, find_guide(product))


def change(product, doc, version, fields, entry=None):
    """Write only if nobody else has since; the version decides."""
    group = group_of(product)
    ids = [row["_id"] for row in db.collection("products").find({"variant_group": product["variant_group"]}, {"_id": 1})] if product.get("variant_group") else [product["_id"]]
    update = {"$set": {**fields, "group": group, "product_ids": ids, "updated_at": now()}, "$inc": {"version": 1}}
    if entry:
        update["$push"] = {"history": {"$each": [{**entry, "at": now()}], "$slice": -30}}
    stale = HTTPException(409, "Someone else changed this guide. Reload it to see their version before saving yours.")
    if doc is None:
        if version != 0:
            raise stale
        try:
            db.collection("product_guides").insert_one({"_id": uuid4().hex, "version": 1, "live": None, "history": [], **update["$set"]})
        except DuplicateKeyError:
            raise stale from None
    elif not db.collection("product_guides").update_one({"_id": doc["_id"], "version": version}, update).matched_count:
        raise stale
    return present(product, find_guide(product))


@db.guarded
def save(product_id, body: Draft):
    product = find_product(product_id)
    return change(product, find_guide(product), body.version, {"draft": body.guide.model_dump(), "stage": "draft"})


def existing(product):
    doc = find_guide(product)
    if doc is None:
        raise HTTPException(404, "This product has no guide yet")
    return doc


@db.guarded
def submit(product_id, body: Step):
    product = find_product(product_id)
    doc = existing(product)
    found = problems(Guide(**doc["draft"]))
    if found:
        raise HTTPException(422, " ".join(found))
    if doc["stage"] != "draft":
        raise HTTPException(409, "There are no new changes to review")
    return change(product, doc, body.version, {"stage": "review"}, {"action": "Sent for review", "name": body.name})


@db.guarded
def approve(product_id, body: Approval):
    product = find_product(product_id)
    doc = existing(product)
    if doc["stage"] != "review":
        raise HTTPException(409, "Send this guide for review first")
    found = problems(Guide(**doc["draft"]))
    if found:
        raise HTTPException(422, " ".join(found))
    return change(product, doc, body.version, {"stage": "approved", "live": doc["draft"]}, {"action": "Approved and put on the store", "name": body.name})


@db.guarded
def send_back(product_id, body: Step):
    product = find_product(product_id)
    doc = existing(product)
    if doc["stage"] != "review":
        raise HTTPException(409, "This guide is not waiting for review")
    return change(product, doc, body.version, {"stage": "draft"}, {"action": "Sent back for changes", "name": body.name})


@db.guarded
def take_down(product_id, body: Step):
    product = find_product(product_id)
    doc = existing(product)
    if not doc.get("live"):
        raise HTTPException(409, "This guide is not on the store")
    return change(product, doc, body.version, {"live": None, "stage": "draft"}, {"action": "Taken off the store", "name": body.name})


@db.guarded
def directory():
    """Every variety once, with how far its guide has got."""
    docs = list(db.collection("product_guides").find({}))
    by_group, by_product = {doc["group"]: doc for doc in docs}, {ident: doc for doc in docs for ident in doc.get("product_ids", [])}
    families = {config["slug"]: config["name"] for config in family_store.configs()}
    items = {}
    for product in db.collection("products").find({}, {"name": 1, "variety_name": 1, "brand": 1, "image_url": 1, "variant_group": 1, "family_slug": 1, "category": 1, "status": 1}).sort("_id", 1):
        group = group_of(product)
        if group in items:
            if product["status"] == "published":
                items[group]["status"] = "published"
            continue
        doc = by_group.get(group) or by_product.get(product["_id"])
        items[group] = {"id": product["_id"], **names(product), "range": families.get(product.get("family_slug"), "") or product["category"], "status": product["status"],
            **state_of(doc), "filled": filled((doc or {}).get("draft")), "updated_at": doc["updated_at"].isoformat() if doc else None}
    return {"items": sorted(items.values(), key=lambda item: (item["range"].casefold(), item["name"].casefold()))}


def waiting():
    return db.collection("product_guides").count_documents({"stage": "review"})


def attach(item):
    """Add the approved guide to one public product. A missing guide never fails the product page."""
    try:
        doc = db.collection("product_guides").find_one({"group": item.get("variant_group") or f"product-{item['id']}"}, {"live": 1}) or db.collection("product_guides").find_one({"product_ids": item["id"]}, {"live": 1})
    except Exception:
        return item
    live = (doc or {}).get("live")
    if live:
        item["guide"] = {name: value for name, value in live.items() if value}
        for video in item["guide"].get("videos", []):
            video["youtube_id"] = youtube_id(video["url"])
    return item


def initialize():
    db.collection("product_guides").create_index("group", unique=True, name="one_guide_per_variety")
    db.collection("product_guides").create_index("product_ids", name="guide_products")
