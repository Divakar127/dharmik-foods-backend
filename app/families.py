"""Warehouse-owned family discovery. Varieties, brands and pack SKUs stay separate."""
import json
from typing import Literal
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from app.core.config import settings
from app.schemas import Category, ProductWrite
from app.taxonomy import canonical_category

Facet = Literal["brand", "origin", "preparation", "taste_notes", "best_for"]
Lens = Literal["auto", "spectrum", "map", "table", "plot", "tiles", "tabs", "use", "none"]
Axis = Literal["variety_group", "preparation", "brand", "origin", "taste_notes"]


class ScaleSetting(BaseModel):
    """Names a product's 1-5 level field for this family, e.g. Flavour: Mild → Robust or Smoke point: Low → High."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    label: str = Field(min_length=1, max_length=40)
    low: str = Field(min_length=1, max_length=30)
    high: str = Field(min_length=1, max_length=30)


class FamilyDisplay(BaseModel):
    """How the storefront explains the differences between varieties. Every mode works for any family."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(default="", max_length=80)
    subtitle: str = Field(default="", max_length=160)
    spectrum_scale: Literal["primary", "secondary"] = "primary"
    map_rows: Axis = "variety_group"
    map_columns: Axis = "preparation"
    show_uses: bool = True
    uses_title: str = Field(default="What are you cooking?", min_length=1, max_length=60)
    primary: ScaleSetting = ScaleSetting(label="Flavour", low="Mild", high="Robust")
    secondary: ScaleSetting = ScaleSetting(label="Cooking effort", low="Quick", high="Plan ahead")

    @model_validator(mode="after")
    def distinct_axes(self):
        if self.map_rows == self.map_columns:
            raise ValueError("Grid rows and columns must use different product fields")
        return self


class FamilyWrite(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    slug: str = Field(min_length=2, max_length=80, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    name: str = Field(min_length=2, max_length=100)
    introduction: str = Field(min_length=10, max_length=1200)
    image_url: str = Field(default="", max_length=1000)
    image_alt: str = Field(default="", max_length=180)
    category: Category
    featured: bool = False
    sort_order: int = Field(default=0, ge=0, le=10000)
    status: Literal["draft", "published"] = "draft"
    local_name: str = Field(default="", max_length=100)
    lens: Lens = "auto"
    display: FamilyDisplay = Field(default_factory=FamilyDisplay)
    facets: list[Facet] = Field(default_factory=lambda:["brand", "origin"], max_length=5)
    version: int = Field(default=0, ge=0)

    @field_validator("facets")
    @classmethod
    def unique_facets(cls, values):
        return list(dict.fromkeys(values))

    @field_validator("image_url")
    @classmethod
    def image(cls, value):
        if value in {f"/varieties/{name}-{width}.webp" for name in ("horse-gram","honey") for width in (480,960)}:
            return value
        import re
        if re.fullmatch(r"/families/[a-z0-9]+(?:-[a-z0-9]+)*\.webp", value):
            return value  # Family artwork shipped with the storefront (public/families).
        return ProductWrite.safe_image(value)


def configs():
    if settings.database_backend == "sqlite":
        from app.sqlite_repository import connection
        with connection() as db:
            return [json.loads(row[0]) for row in db.execute("SELECT value FROM metadata WHERE key LIKE 'family:%'")]
    from app import mongo_repository as db
    return list(db.collection("pages").find({"_id":{"$regex":"^family:"}}, {"_id":0,"catalog_revision":0}))


def get_config(slug):
    if settings.database_backend == "sqlite":
        from app.sqlite_repository import connection
        with connection() as db:
            row=db.execute("SELECT value FROM metadata WHERE key=?",("family:"+slug,)).fetchone()
        value=json.loads(row[0]) if row else None
    else:
        from app import mongo_repository as db
        value=db.collection("pages").find_one({"_id":"family:"+slug},{"_id":0,"catalog_revision":0})
    if value is None:
        raise HTTPException(404,"Product family not found")
    return value


def products(staff=False,slug=None):
    if settings.database_backend == "sqlite":
        from app.sqlite_repository import connection,decode
        with connection() as db:
            values=[decode(row) for row in db.execute("SELECT * FROM products")]
        return [p for p in values if p.get("family_slug") and (staff or p["status"] == "published") and (not slug or p["family_slug"] == slug)]
    from app import mongo_repository as db
    from datetime import date
    query={"family_slug":slug if slug else {"$exists":True,"$ne":""}}
    if not staff: query["status"]="published"
    fields={key:1 for key in ("family_slug","variety_name","brand","pack_size","origin","preparation","taste_notes","best_for","stock","force_sold_out","best_before","status","image_url","variety_group","swatch","flavour_level")}
    values=list(db.collection("products").find(query,fields))
    for product in values:
        product["available"]=product["stock"]>0 and product["status"]=="published" and not product.get("force_sold_out",False) and not (product.get("best_before") and product["best_before"]<date.today().isoformat())
    return values


def describe(config, items):
    variants={p.get("variety_name", "").casefold() for p in items if p.get("variety_name")}
    available={p.get("variety_name", "").casefold() for p in items if p.get("variety_name") and p["available"]}
    brands={p.get("brand", "").casefold() for p in items if p.get("brand")}
    from app.varieties import pack_key
    sizes={pack_key(p["pack_size"]) for p in items}
    facets={field: sorted({p[field].casefold():p[field] for p in items if p.get(field)}.values(), key=str.casefold) for field in config["facets"]}
    ordered=sorted(items,key=lambda p:(p.get("flavour_level") or 6,p.get("variety_name","").casefold()))
    swatches=list({p.get("variety_name","").casefold():p["swatch"] for p in ordered if p.get("swatch") and p.get("variety_name")}.values())[:8]
    groups=list(dict.fromkeys(p["variety_group"] for p in items if p.get("variety_group")))
    # One entry per variety; its image is the first published pack photo, so cards can show each variety.
    by_name={}
    for p in ordered:
        if not p.get("variety_name"):
            continue
        image=p.get("image_url","") if p.get("status")=="published" else ""
        entry=by_name.setdefault(p["variety_name"].casefold(),{"name":p["variety_name"],"swatch":p.get("swatch",""),"group":p.get("variety_group",""),"image":image})
        if not entry["image"] and image:
            entry["image"]=image
    varieties=list(by_name.values())[:60]
    return {"local_name":"","lens":"auto",**config,"display":FamilyDisplay(**config.get("display") or {}).model_dump(),"swatches":swatches,"groups":groups,"varieties":varieties,"category":canonical_category(config["category"]),"image_url":config["image_url"] or next((p["image_url"] for p in items if p.get("image_url") and p["status"] == "published"), ""),
            "variety_count":len(variants),"available_variety_count":len(available),"brand_count":len(brands),"pack_size_count":len(sizes),"sku_count":len(items),"facet_options":facets}


def directory(staff=False):
    grouped={}
    for product in products(staff):
        if product.get("family_slug"):
            grouped.setdefault(product["family_slug"], []).append(product)
    values=[{**describe(config, grouped.get(config["slug"], [])),**({"image_url":config["image_url"]} if staff else {})} for config in configs() if staff or (config["status"] == "published" and grouped.get(config["slug"]))]
    return sorted(values,key=lambda value:(value["sort_order"],value["name"].casefold()))


def detail(slug):
    config=get_config(slug)
    if config["status"] != "published":
        raise HTTPException(404,"Product family not found")
    return describe(config,products(slug=slug))


def validate_product(item):
    if item.get("family_slug"):
        family=get_config(item["family_slug"])
        if canonical_category(family["category"]) != canonical_category(item["category"]):
            raise HTTPException(422,"The product category must match its family")


def save(body, slug=None):
    if slug is not None and slug != body.slug:
        raise HTTPException(409,"A family URL cannot be changed; create a new family instead")
    document=body.model_dump(mode="json")
    document["category"]=canonical_category(document["category"])
    key="family:"+body.slug
    if settings.database_backend == "sqlite":
        from app.sqlite_repository import connection
        with connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("SELECT value FROM metadata WHERE key=?",(key,)).fetchone()
            current=json.loads(row[0]) if row else None
            check_version(current,body,slug)
            document["version"]=(current["version"] if current else 0)+1
            db.execute("INSERT INTO metadata(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(key,json.dumps(document)))
    else:
        from app import mongo_repository as db
        from pymongo.errors import DuplicateKeyError
        current=db.collection("pages").find_one({"_id":key})
        check_version(current,body,slug)
        document["version"]=(current["version"] if current else 0)+1
        if current:
            result=db.collection("pages").update_one({"_id":key,"version":body.version},{"$set":document})
            if not result.matched_count:
                raise HTTPException(409,"Family changed; reload before saving")
        else:
            try:
                db.collection("pages").insert_one({"_id":key,**document})
            except DuplicateKeyError:
                raise HTTPException(409,"This family URL already exists") from None
    return document


def check_version(current,body,slug):
    if slug is None and current:
        raise HTTPException(409,"This family URL already exists")
    if slug is not None and not current:
        raise HTTPException(404,"Product family not found")
    if current and current["version"] != body.version:
        raise HTTPException(409,"Family changed; reload before saving")
    if current and canonical_category(current["category"]) != canonical_category(body.category):
        raise HTTPException(409,"Family category is permanent; create a new family to move departments")
