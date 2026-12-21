"""Staff-editable checkout rules: cash on delivery and the return window."""
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from app import mongo_repository as db

DEFAULTS = {"cod_enabled": False, "cod_max_order_value": "2000.00", "cod_requires_verified_phone": False, "return_window_days": 7}


class CheckoutSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cod_enabled: bool = False
    cod_max_order_value: Decimal = Field(default=Decimal("2000"), gt=0, le=1000000, decimal_places=2)
    cod_requires_verified_phone: bool = False
    return_window_days: int = Field(default=7, ge=0, le=60)


def get(session=None):
    doc = db.collection("pages").find_one({"_id": "checkout"}, session=session) or {}
    return {key: doc.get(key, value) for key, value in DEFAULTS.items()}


@db.guarded
def read():
    return get()


@db.guarded
def save(body: CheckoutSettings):
    data = body.model_dump()
    data["cod_max_order_value"] = str(Decimal(data["cod_max_order_value"]).quantize(Decimal("0.01")))
    db.collection("pages").update_one({"_id": "checkout"}, {"$set": data}, upsert=True)
    return get()


def cod_eligibility(user, total, session=None):
    """Return (allowed, reason) for paying cash on delivery."""
    config = get(session)
    if not config["cod_enabled"]:
        return False, "Cash on delivery isn't available right now."
    limit = Decimal(config["cod_max_order_value"])
    if Decimal(total) > limit:
        return False, f"Cash on delivery is available for orders up to ₹{limit:,.0f}."
    if config["cod_requires_verified_phone"] and user is not None and not user.get("phone_verified"):
        return False, "Cash on delivery needs a phone number verified through WhatsApp sign-in."
    return True, ""
