"""Courier shipments: entered by hand, or booked through Shiprocket.

Shiprocket is optional and turns on when SHIPROCKET_EMAIL, SHIPROCKET_PASSWORD
and SHIPROCKET_PICKUP_LOCATION are set (the pickup location is the nickname of a
pickup address saved in the Shiprocket panel). Tracking updates arrive through a
webhook protected by SHIPROCKET_WEBHOOK_TOKEN, or can be pulled on demand.
"""
import re
import secrets
import time
from decimal import Decimal
from threading import Lock

import requests
from fastapi import HTTPException

from app.core.config import settings

BASE = "https://apiv2.shiprocket.in/v1/external/"
_token = {"value": "", "expires": 0.0}
_lock = Lock()

# Shiprocket status text → our fulfillment status. Anything else is recorded as an activity only.
STATUS_MAP = [
    (re.compile(r"^RTO"), "returned_to_origin"),
    (re.compile(r"^DELIVERED$"), "delivered"),
    (re.compile(r"OUT FOR DELIVERY"), "out_for_delivery"),
    (re.compile(r"PICKED UP|IN TRANSIT|SHIPPED|REACHED|DISPATCHED"), "shipped"),
]


def configured():
    return bool(settings.shiprocket_email and settings.shiprocket_password.get_secret_value() and settings.shiprocket_pickup_location)


def tracking_url(awb):
    return f"https://shiprocket.co/tracking/{awb}" if awb else ""


def map_status(text):
    text = (text or "").upper().strip()
    return next((status for pattern, status in STATUS_MAP if pattern.search(text)), None)


def token(force=False):
    with _lock:
        if force or not _token["value"] or _token["expires"] < time.time():
            try:
                response = requests.post(BASE + "auth/login", json={"email": settings.shiprocket_email,
                    "password": settings.shiprocket_password.get_secret_value()}, timeout=12)
                response.raise_for_status()
                _token.update(value=response.json()["token"], expires=time.time() + 8 * 86400)  # Tokens last ten days.
            except (requests.RequestException, KeyError, ValueError):
                raise HTTPException(503, "Shiprocket sign-in failed. Check the Shiprocket API user in backend settings.") from None
        return _token["value"]


def call(method, path, **kwargs):
    if not configured():
        raise HTTPException(503, "Shiprocket is not configured. Enter the courier and tracking number by hand instead.")
    for attempt in (0, 1):
        try:
            response = requests.request(method, BASE + path, headers={"Authorization": "Bearer " + token(force=attempt == 1)}, timeout=20, **kwargs)
            if response.status_code == 401 and attempt == 0:
                continue
            data = response.json()
            if response.status_code >= 400:
                message = data.get("message") if isinstance(data, dict) else ""
                raise HTTPException(502, f"Shiprocket: {message or 'request failed'}")
            return data
        except (requests.RequestException, ValueError):
            raise HTTPException(503, "Shiprocket is unavailable. Try again shortly or enter the shipment by hand.") from None
    raise HTTPException(503, "Shiprocket rejected the API credentials")


def book(order, weight_kg, length_cm, breadth_cm, height_cm):
    """Create the Shiprocket order and assign a courier. Returns shipment details."""
    address, customer = order["shipping_address"], order["customer"]
    first, _, last = address["recipient"].partition(" ")
    cod = order.get("payment_method") == "cod"
    # The courier calls whoever is receiving the parcel; for a gift that isn't the buyer.
    phone = re.sub(r"\D", "", (order.get("gift") or {}).get("recipient_phone") or customer.get("phone", ""))[-10:]
    created = call("POST", "orders/create/adhoc", json={
        "order_id": order["number"], "order_date": order["created_at"].strftime("%Y-%m-%d %H:%M"),
        "pickup_location": settings.shiprocket_pickup_location,
        "billing_customer_name": first, "billing_last_name": last, "billing_address": address["line1"],
        "billing_address_2": address.get("line2", ""), "billing_city": address["city"], "billing_pincode": address["postal_code"],
        "billing_state": address["state"], "billing_country": "India", "billing_email": customer.get("email") or "orders@example.invalid",
        "billing_phone": phone, "shipping_is_billing": True,
        "order_items": [{"name": line["name"][:100], "sku": line["sku"], "units": line["quantity"], "selling_price": str(line["unit_price"])} for line in order["items"]],
        "payment_method": "COD" if cod else "Prepaid", "sub_total": str(order["total"]),
        "total_discount": str(order.get("discount", "0")),
        "length": str(length_cm), "breadth": str(breadth_cm), "height": str(height_cm), "weight": str(weight_kg)})
    shipment_id = created.get("shipment_id")
    if not shipment_id:
        raise HTTPException(502, f"Shiprocket did not create a shipment: {created.get('message') or created.get('status') or 'unknown reason'}")
    assigned = call("POST", "courier/assign/awb", json={"shipment_id": shipment_id})
    data = (assigned.get("response") or {}).get("data") or {}
    awb = data.get("awb_code", "")
    if not awb:
        raise HTTPException(502, f"Shiprocket created shipment {shipment_id} but could not assign a courier: {assigned.get('message') or 'check the Shiprocket panel'}")
    return {"provider": "shiprocket", "courier": data.get("courier_name", "Shiprocket courier"), "tracking_number": awb,
        "tracking_url": tracking_url(awb), "provider_order_id": str(created.get("order_id", "")), "provider_shipment_id": str(shipment_id)}


def track(awb):
    """Pull current status and scan history for an AWB."""
    data = call("GET", f"courier/track/awb/{awb}")
    tracking = (data.get("tracking_data") or {}) if isinstance(data, dict) else {}
    tracks = tracking.get("shipment_track") or [{}]
    activities = [{"at": a.get("date", ""), "status": a.get("activity", "") or a.get("sr-status-label", ""), "location": a.get("location", "")}
        for a in tracking.get("shipment_track_activities") or []]
    return {"status_text": tracks[0].get("current_status", ""), "activities": activities}


def webhook_authorized(header_value):
    expected = settings.shiprocket_webhook_token.get_secret_value()
    return bool(expected) and secrets.compare_digest(header_value or "", expected)


def package_defaults():
    return {"weight_kg": float(settings.shipping_default_weight_kg), "length_cm": settings.shipping_default_length_cm,
        "breadth_cm": settings.shipping_default_breadth_cm, "height_cm": settings.shipping_default_height_cm}


def weight(value):
    return Decimal(str(value)).quantize(Decimal("0.001"))
