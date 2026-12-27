"""Which seasonal or festival look the storefront wears. One switch, changed live by staff."""
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict

from app import mongo_repository as db

# "default" is the store's normal look. The storefront and warehouse keep the matching artwork in src/shared/seasons.tsx.
Theme = Literal["default", "spring", "summer", "monsoon", "autumn", "winter",
                "christmas", "new-year", "pongal", "tamil-new-year", "deepavali"]


class ThemeChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    theme: Theme


@db.guarded
def read(staff=False):
    doc = db.collection("pages").find_one({"_id": "theme"}) or {}
    result = {"theme": doc.get("theme", "default")}
    if staff:
        result["updated_at"] = doc.get("updated_at")
    return result


@db.guarded
def save(body: ThemeChoice):
    db.collection("pages").update_one({"_id": "theme"}, {"$set": {"theme": body.theme, "updated_at": datetime.now(timezone.utc)}}, upsert=True)
    return read(staff=True)
