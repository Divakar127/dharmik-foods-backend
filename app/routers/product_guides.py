"""Staff routes for product guides. The public copy travels with GET /products/{id}."""
from fastapi import APIRouter, Depends

from app import product_guides as guides
from app.security import require_staff

router = APIRouter(prefix="/warehouse/guides", tags=["Warehouse"], dependencies=[Depends(require_staff)])


@router.get("")
def directory():
    return guides.directory()


@router.get("/{product_id}")
def read(product_id: int):
    return guides.read(product_id)


@router.put("/{product_id}")
def save(product_id: int, body: guides.Draft):
    return guides.save(product_id, body)


@router.post("/{product_id}/submit")
def submit(product_id: int, body: guides.Step):
    return guides.submit(product_id, body)


@router.post("/{product_id}/send-back")
def send_back(product_id: int, body: guides.Step):
    return guides.send_back(product_id, body)


@router.post("/{product_id}/approve")
def approve(product_id: int, body: guides.Approval):
    return guides.approve(product_id, body)


@router.post("/{product_id}/take-down")
def take_down(product_id: int, body: guides.Step):
    return guides.take_down(product_id, body)
