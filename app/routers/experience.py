from fastapi import APIRouter, Depends, Path, Query, UploadFile, HTTPException, Request
from pydantic import Field
from datetime import timedelta
from pymongo import ReturnDocument
from app import experience, repository, delivery, locations, commerce, store_theme, mongo_repository as db
from app.core.config import settings
from app.security import require_staff

def mongo_only():
    if settings.database_backend != "mongodb":
        raise HTTPException(503, "Store experience services require MongoDB")

router = APIRouter(tags=["Store experience"], dependencies=[Depends(mongo_only)])

@router.get("/delivery/check")
def check_delivery(pincode: str = Query(pattern=r"^[1-9][0-9]{5}$")):
    return delivery.check(pincode)

@db.guarded
def location_limit(request: Request):
    now=commerce.now()
    key="locations:"+commerce.digest(request.client.host if request.client else "unknown")+":"+str(int(now.timestamp())//600)
    record=db.collection("auth_limits").find_one_and_update({"_id":key},
        {"$inc":{"count":1},"$setOnInsert":{"expires_at":now+timedelta(minutes=20)}},
        upsert=True,return_document=ReturnDocument.AFTER)
    if record["count"]>180:
        raise HTTPException(429,"Too many location searches. Please try again later.")

class PlaceSelection(experience.Input):
    place_id: str = Field(min_length=1,max_length=256,pattern=r"^[A-Za-z0-9_-]+$")
    session_token: str = Field(pattern=r"^[A-Za-z0-9_-]{16,64}$")

class Coordinates(experience.Input):
    latitude: float = Field(ge=-90,le=90,allow_inf_nan=False)
    longitude: float = Field(ge=-180,le=180,allow_inf_nan=False)

@router.get("/delivery/config")
def location_config():
    return {"google_maps_configured":locations.configured()}

@router.get("/delivery/places",dependencies=[Depends(location_limit)])
def location_search(q: str = Query(min_length=3,max_length=120),session_token: str = Query(pattern=r"^[A-Za-z0-9_-]{16,64}$")):
    return locations.autocomplete(q,session_token)

@router.post("/delivery/place",dependencies=[Depends(location_limit)])
def selected_place(body: PlaceSelection):
    return locations.place(body.place_id,body.session_token)

@router.post("/delivery/location",dependencies=[Depends(location_limit)])
def current_location(body: Coordinates):
    return locations.current(body.latitude,body.longitude)

@router.get("/pages/homepage")
def homepage():
    return experience.homepage()

@router.get("/pages/theme")
def theme():
    return store_theme.read()

@router.get("/search/suggestions")
def suggestions(q: str = Query(default="", max_length=120)):
    if len(q.strip()) < 2:
        return {"items": [], "suggestions": []}
    page = repository.list_products(q=q, page_size=6)
    return {"items": [{"id": p["id"], "name": p["name"], "image_url": p["image_url"], "sku": p["sku"]} for p in page["items"]], "suggestions": [p["name"] for p in page["items"][:5]]}

@router.post("/newsletter/subscribe")
def subscribe(body: experience.Subscription):
    return experience.subscribe(body)

@router.post("/newsletter/unsubscribe")
def unsubscribe(body: experience.Unsubscribe):
    return experience.unsubscribe(body)

staff = APIRouter(prefix="/warehouse", dependencies=[Depends(require_staff)])

@staff.get("/delivery")
def delivery_settings():
    return delivery.settings()

@staff.get("/delivery/preset")
def delivery_preset():
    return delivery.coimbatore_preset()

@staff.post("/delivery", summary="Save the warehouse-managed delivery PIN code list")
@staff.put("/delivery")
def save_delivery(body: delivery.DeliverySettings):
    return delivery.save(body)

@staff.get("/homepage")
def staff_homepage():
    return experience.homepage(staff=True)

@staff.put("/homepage")
def save_homepage(body: experience.Homepage):
    return experience.save_homepage(body)

@staff.get("/theme")
def staff_theme():
    return store_theme.read(staff=True)

@staff.put("/theme")
def save_theme(body: store_theme.ThemeChoice):
    return store_theme.save(body)

@staff.get("/dashboard")
def dashboard():
    return experience.dashboard()

@staff.get("/customers")
def customers(q: str = Query(default="", max_length=120), page: int = Query(default=1, ge=1)):
    return experience.customers(q, page)

@staff.get("/customers/{ident}")
def customer_detail(ident: str = Path(pattern=r"^[a-f0-9]{32}$"), orders_page: int = Query(default=1, ge=1), logins_page: int = Query(default=1, ge=1)):
    from app.customer_insights import detail
    return detail(ident, orders_page, logins_page)

@staff.get("/media/config")
def media_config():
    return {"storage": settings.media_storage, "max_bytes": experience.MAX_UPLOAD, "azure_configured": bool(settings.azure_storage_connection_string.get_secret_value() and settings.azure_media_public_base_url)}

@staff.post("/media", status_code=201)
async def upload(file: UploadFile):
    try:
        data = await file.read(experience.MAX_UPLOAD + 1)
        # Image decoding and Azure network I/O run off the event loop.
        from starlette.concurrency import run_in_threadpool
        return await run_in_threadpool(experience.upload_image, data)
    finally:
        await file.close()

router.include_router(staff)
