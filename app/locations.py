"""Resolve Google places or consented coordinates, then apply warehouse PIN coverage."""
import re
from urllib.parse import quote

import requests
from fastapi import HTTPException
from app.core.config import settings
from app import delivery


def configured():
    return bool(settings.google_maps_api_key.get_secret_value())


def google(method, url, **kwargs):
    if not configured():
        raise HTTPException(503, "Location search is unavailable. You can still enter your PIN code.")
    try:
        response = requests.request(method, url, timeout=8, **kwargs)
        response.raise_for_status()
        data = response.json()
        if data.get("status") not in (None, "OK", "ZERO_RESULTS"):
            raise ValueError("Google could not resolve this location")
        return data
    except (requests.RequestException, ValueError):
        raise HTTPException(503, "Location service is unavailable. Please try again or enter your PIN code.") from None


def autocomplete(query, session_token):
    data = google("POST", "https://places.googleapis.com/v1/places:autocomplete",
        headers={"X-Goog-Api-Key": settings.google_maps_api_key.get_secret_value()},
        json={"input": query, "sessionToken": session_token, "includedRegionCodes": ["in"], "languageCode": "en"})
    return {"items": [{"place_id": p["placeId"], "label": p.get("text", {}).get("text", "")}
                       for item in data.get("suggestions", []) if (p := item.get("placePrediction")) and p.get("placeId")]}


def result(components, address, place_id):
    def component(kind, short=False):
        part = next((c for c in components if kind in c.get("types", [])), {})
        return part.get("shortText" if short else "longText", part.get("short_name" if short else "long_name", ""))
    pin = component("postal_code")
    if component("country", True) != "IN" or not re.fullmatch(r"[1-9][0-9]{5}", pin):
        raise HTTPException(422, "Choose an address in India with a complete PIN code, or enter the PIN manually.")
    return {**delivery.check(pin), "address": address, "place_id": place_id}


def place(place_id, session_token):
    data = google("GET", "https://places.googleapis.com/v1/places/" + quote(place_id, safe=""),
        headers={"X-Goog-Api-Key": settings.google_maps_api_key.get_secret_value(),
                 "X-Goog-FieldMask": "id,formattedAddress,addressComponents"},
        params={"sessionToken": session_token})
    return result(data.get("addressComponents", []), data.get("formattedAddress", ""), data.get("id", ""))


def current(latitude, longitude):
    data = google("GET", "https://maps.googleapis.com/maps/api/geocode/json",
        params={"latlng": f"{latitude},{longitude}", "key": settings.google_maps_api_key.get_secret_value()})
    for item in data.get("results", []):
        try:
            return result(item.get("address_components", []), item.get("formatted_address", ""), item.get("place_id", ""))
        except HTTPException as error:
            if error.status_code != 422:
                raise
    raise HTTPException(422, "We could not find a complete Indian delivery address. Search for your area or enter a PIN code.")
