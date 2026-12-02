from fastapi import APIRouter, Depends
from app import families
from app.security import require_staff
from app.mongo_repository import guarded
router=APIRouter(tags=["Product families"])

@router.get("/families")
@guarded
def directory():
    return {"items":families.directory()}

@router.get("/families/{slug}")
@guarded
def detail(slug:str):
    return families.detail(slug)

staff=APIRouter(prefix="/warehouse/families",dependencies=[Depends(require_staff)])
@staff.get("")
@guarded
def staff_directory():
    return {"items":families.directory(staff=True)}

@staff.post("",status_code=201)
@guarded
def create(body:families.FamilyWrite):
    return families.save(body)

@staff.put("/{slug}")
@guarded
def update(slug:str,body:families.FamilyWrite):
    return families.save(body,slug)

router.include_router(staff)
