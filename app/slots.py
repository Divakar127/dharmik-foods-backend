"""Delivery time slots: staff-defined windows with a daily capacity.

Times are store-local (India Standard Time). Capacity is reserved inside the order
transaction, so two customers cannot take the last place in a window, and it is
given back when the order is cancelled or returned to origin.
"""
from datetime import date, datetime, timedelta, timezone

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app import mongo_repository as db

IST = timezone(timedelta(hours=5, minutes=30))
DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
DEFAULTS = {"enabled": False, "days_ahead": 3, "lead_hours": 3, "closed_weekdays": [], "windows": [
    {"id": "morning", "label": "Morning", "start": "08:00", "end": "12:00", "capacity": 25},
    {"id": "evening", "label": "Evening", "start": "16:00", "end": "20:00", "capacity": 25}]}


class Window(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-z0-9-]{1,24}$")
    label: str = Field(min_length=1, max_length=40)
    start: str = Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
    end: str = Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
    capacity: int = Field(ge=0, le=10000)

    @model_validator(mode="after")
    def ordered(self):
        if self.end <= self.start:
            raise ValueError(f"{self.label}: the window must end after it starts")
        return self


class SlotSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = False
    days_ahead: int = Field(default=3, ge=1, le=14)
    lead_hours: int = Field(default=3, ge=0, le=72)
    closed_weekdays: list[int] = Field(default_factory=list, max_length=6)
    windows: list[Window] = Field(default_factory=list, max_length=8)

    @field_validator("closed_weekdays")
    @classmethod
    def weekdays(cls, value):
        if any(day < 0 or day > 6 for day in value):
            raise ValueError("Weekdays are numbered 0 (Monday) to 6 (Sunday)")
        return sorted(set(value))

    @model_validator(mode="after")
    def usable(self):
        if len({w.id for w in self.windows}) != len(self.windows):
            raise ValueError("Each window needs its own ID")
        if self.enabled and not self.windows:
            raise ValueError("Add at least one delivery window before turning slots on")
        return self


class SlotChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    window_id: str = Field(pattern=r"^[a-z0-9-]{1,24}$")


def initialize():
    db.collection("slot_bookings").create_index("date")


def get(session=None):
    doc = db.collection("pages").find_one({"_id": "slots"}, session=session) or {}
    return {key: doc.get(key, value) for key, value in DEFAULTS.items()}


@db.guarded
def read():
    return get()


@db.guarded
def save(body: SlotSettings):
    db.collection("pages").update_one({"_id": "slots"}, {"$set": body.model_dump()}, upsert=True)
    return get()


def local_now():
    from app.commerce import now
    return now().astimezone(IST)


def start_of(day, window):
    hour, minute = map(int, window["start"].split(":"))
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=IST)


def text(day, window):
    return f"{DAYS[day.weekday()]} {day.day} {day.strftime('%b')}, {window['label']} ({window['start']}–{window['end']})"


def options(session=None):
    """Upcoming windows with the places left in each."""
    config = get(session)
    if not config["enabled"]:
        return {"enabled": False, "days": []}
    current = local_now()
    first = current.date()
    dates = [first + timedelta(days=offset) for offset in range(config["days_ahead"] + 1)]
    booked = {doc["_id"]: doc.get("count", 0) for doc in db.collection("slot_bookings").find(
        {"date": {"$in": [d.isoformat() for d in dates]}}, session=session)}
    days = []
    for day in dates:
        if day.weekday() in config["closed_weekdays"]:
            continue
        windows = []
        for window in config["windows"]:
            if start_of(day, window) < current + timedelta(hours=config["lead_hours"]):
                continue
            left = max(0, window["capacity"] - booked.get(f"{day.isoformat()}:{window['id']}", 0))
            windows.append({"id": window["id"], "label": window["label"], "start": window["start"], "end": window["end"], "remaining": left, "available": left > 0})
        if windows:
            days.append({"date": day.isoformat(), "label": f"{DAYS[day.weekday()]} {day.day} {day.strftime('%b')}",
                "relative": "Today" if day == first else "Tomorrow" if day == first + timedelta(days=1) else "", "windows": windows})
    return {"enabled": True, "days": days}


@db.guarded
def public():
    return options()


def reserve(choice, session):
    """Take one place in the chosen window, or explain why it is no longer offered. Returns the order field."""
    config = get(session)
    if not config["enabled"]:
        return None
    if choice is None:
        raise HTTPException(422, "Choose a delivery slot to continue.")
    offered = options(session)
    day = next((d for d in offered["days"] if d["date"] == choice.date), None)
    window = next((w for w in (day or {}).get("windows", []) if w["id"] == choice.window_id), None)
    if not window:
        raise HTTPException(409, "That delivery slot is no longer offered. Choose another slot.")
    if not window["available"]:
        raise HTTPException(409, f"The {window['label'].lower()} slot on {day['label']} just filled up. Choose another slot.")
    capacity = next(w["capacity"] for w in config["windows"] if w["id"] == choice.window_id)
    key = f"{choice.date}:{choice.window_id}"
    doc = db.collection("slot_bookings").find_one({"_id": key}, session=session)
    if doc and doc.get("count", 0) >= capacity:
        raise HTTPException(409, "That delivery slot just filled up. Choose another slot.")
    # Both statements run in the order transaction; a concurrent booking of the same window
    # conflicts on this document and the transaction is retried against the new count.
    db.collection("slot_bookings").update_one({"_id": key}, {"$inc": {"count": 1}, "$setOnInsert": {"date": choice.date, "window_id": choice.window_id}},
        upsert=True, session=session)
    parsed = date.fromisoformat(choice.date)
    full = next(w for w in config["windows"] if w["id"] == choice.window_id)
    return {"date": choice.date, "window_id": choice.window_id, "label": text(parsed, full), "start": full["start"], "end": full["end"]}


def release(order, session):
    slot = order.get("delivery_slot")
    if not slot or slot.get("released"):
        return
    db.collection("slot_bookings").update_one({"_id": f"{slot['date']}:{slot['window_id']}", "count": {"$gt": 0}}, {"$inc": {"count": -1}}, session=session)
    slot["released"] = True


@db.guarded
def schedule(days=7):
    """Staff view: bookings per window for the coming days."""
    config = get()
    first = local_now().date()
    dates = [(first + timedelta(days=offset)).isoformat() for offset in range(days)]
    booked = {doc["_id"]: doc.get("count", 0) for doc in db.collection("slot_bookings").find({"date": {"$in": dates}})}
    return [{"date": d, "closed": date.fromisoformat(d).weekday() in config["closed_weekdays"], "windows": [{"id": w["id"], "label": w["label"], "booked": booked.get(f"{d}:{w['id']}", 0), "capacity": w["capacity"]}
        for w in config["windows"]]} for d in dates]
