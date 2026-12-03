from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.responses import Response
from app import vendors
from app.routers.experience import mongo_only
from app.security import require_staff

router = APIRouter(tags=["Vendor partnerships"], dependencies=[Depends(mongo_only)])
Ident = Path(pattern=r"^[a-f0-9]{32}$")
StageFilter = Query(default="", pattern=r"^(|open|new|screening|samples|compliance|terms|active|on_hold|declined|archived)$")


@router.post("/vendors/applications", status_code=201)
def apply(body: vendors.VendorRequest, request: Request):
    return vendors.submit(body, request.client.host if request.client else "unknown")


@router.post("/vendors/status")
def status(body: vendors.StatusCheck, request: Request):
    return vendors.public_status(body, request.client.host if request.client else "unknown")


staff = APIRouter(prefix="/warehouse/vendors", dependencies=[Depends(require_staff)])


@staff.get("")
def directory(q: str = Query(default="", max_length=120), stage: str = StageFilter, owner: str = Query(default="", max_length=120),
              category: str = Query(default="", max_length=120), attention: bool = False,
              sort: str = Query(default="updated", pattern=r"^(updated|newest|follow_up|name)$"),
              page: int = Query(default=1, ge=1), page_size: int = Query(default=20, ge=1, le=200)):
    return vendors.list_vendors(q, stage, owner, category, attention, sort, page, page_size)


@staff.post("", status_code=201)
def create(body: vendors.VendorCreate):
    return vendors.create(body)


@staff.get("/export")
def export(q: str = Query(default="", max_length=120), stage: str = StageFilter, owner: str = Query(default="", max_length=120),
           category: str = Query(default="", max_length=120), attention: bool = False):
    return Response(vendors.export_csv(q, stage, owner, category, attention), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="dharmik-vendors.csv"'})


@staff.get("/{ident}")
def detail(ident: str = Ident):
    return vendors.get_vendor(ident)


@staff.patch("/{ident}")
def update(body: vendors.VendorPatch, ident: str = Ident):
    return vendors.update_vendor(ident, body)


@staff.post("/{ident}/activity", status_code=201)
def activity(body: vendors.ActivityIn, ident: str = Ident):
    return vendors.add_activity(ident, body)


router.include_router(staff)
