from typing import Literal
from fastapi import APIRouter, Depends, Path, Query, Request
from app import enquiries
from app.routers.experience import mongo_only
from app.security import require_staff

router = APIRouter(tags=["Contact enquiries"], dependencies=[Depends(mongo_only)])

@router.post("/contact/enquiries", status_code=201)
def contact(body: enquiries.ContactRequest, request: Request):
    return enquiries.submit(body, request.client.host if request.client else "unknown")

staff = APIRouter(prefix="/warehouse/enquiries", dependencies=[Depends(require_staff)])

@staff.get("")
def inbox(q: str = Query(default="", max_length=120), status: Literal["", "new", "in_progress", "resolved", "spam"] = "", page: int = Query(default=1, ge=1), page_size: int = Query(default=20, ge=1, le=50)):
    return enquiries.list_enquiries(q, status, page, page_size)

@staff.get("/{ident}")
def detail(ident: str = Path(pattern=r"^[a-f0-9]{32}$")):
    return enquiries.get_enquiry(ident)

@staff.put("/{ident}")
def update(body: enquiries.EnquiryUpdate, ident: str = Path(pattern=r"^[a-f0-9]{32}$")):
    return enquiries.update_enquiry(ident, body)

router.include_router(staff)
