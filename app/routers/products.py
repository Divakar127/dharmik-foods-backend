from decimal import Decimal
from typing import Literal
from fastapi import APIRouter, Depends, Query, Response, HTTPException
from app import repository
from app.schemas import Product, ProductDetail, ProductPage, ProductWrite, ProductUpdate, Category, Collection
from app.security import require_staff
from app.taxonomy import CATEGORIES, DEPARTMENTS, SHOPPING_DEPARTMENTS

router = APIRouter(tags=["Catalog"])

@router.get("/pages/about-us", tags=["Content"])
def about_page():
    return repository.get_about()

@router.get("/catalog/options")
def options():
    from typing import get_args
    return {"categories": CATEGORIES, "departments": DEPARTMENTS, "shopping_departments": SHOPPING_DEPARTMENTS, "collections": get_args(Collection)}

def filters(family: str = Query(default="",max_length=80), brand: str = Query(default="",max_length=100), origin: str = Query(default="",max_length=120), preparation: str = Query(default="",max_length=100), taste_notes: str = Query(default="",max_length=160), best_for: str = Query(default="",max_length=160), aisle: str = Query(default="", max_length=40), q: str = Query(default="", max_length=120), category: str = "", collection: str = "", in_stock: bool = False, department: Literal["", "Food", "Non-food"] = "",
            min_price: Decimal | None = Query(default=None, ge=0, le=10000000, decimal_places=2),
            max_price: Decimal | None = Query(default=None, ge=0, le=10000000, decimal_places=2),
            sort: Literal["featured", "price-asc", "price-desc", "name"] = "featured", page: int = Query(default=1, ge=1), page_size: int = Query(default=12, ge=1, le=100)):
    if aisle and aisle not in {group["id"] for group in SHOPPING_DEPARTMENTS}:
        raise HTTPException(422, "Unknown shopping department")
    if min_price is not None and max_price is not None and min_price > max_price:
        raise HTTPException(422, "Minimum price must not exceed maximum price")
    return dict(family=family,brand=brand,origin=origin,preparation=preparation,taste_notes=taste_notes,best_for=best_for,aisle=aisle, q=q, category=category, collection=collection, in_stock=in_stock, min_price=min_price, max_price=max_price, sort=sort, page=page, page_size=page_size, department=department)

def with_family(items):
    """Label family SKUs with their range name and live variety count for storefront cards."""
    if not any(item.get("family_slug") for item in items):
        return items
    from app import families
    summary = {family["slug"]: family for family in families.directory()}
    for item in items:
        family = summary.get(item.get("family_slug") or "")
        if family:
            item["family_name"] = family["name"]
            item["family_variety_count"] = family["variety_count"]
    return items

def with_ratings(items):
    from app.core.config import settings
    if settings.database_backend == "mongodb":
        from app import reviews
        reviews.attach(items)
    return items

@router.get("/products", response_model=ProductPage)
def products(params: dict = Depends(filters)):
    page = repository.list_products(**params)
    with_ratings(with_family(page["items"]))
    return page

@router.get("/products/categories")
def product_categories(params: dict = Depends(filters)):
    """Categories with something to show for these filters, largest first."""
    return {"items": repository.category_counts(**{key: value for key, value in params.items() if key not in ("sort", "page", "page_size")})}

@router.get("/products/{product_id}", response_model=ProductDetail)
def product(product_id: int):
    item = repository.get_product(product_id)
    with_ratings(with_family([item]))
    from app.core.config import settings
    if settings.database_backend == "mongodb":
        from app import product_guides
        product_guides.attach(item)
    return item

staff = APIRouter(prefix="/warehouse", tags=["Warehouse"], dependencies=[Depends(require_staff)])

@staff.get("/products", response_model=ProductPage)
def warehouse_products(params: dict = Depends(filters)):
    return repository.list_products(**params, staff=True)

@staff.get("/products/{product_id}", response_model=Product)
def warehouse_product(product_id: int):
    return repository.get_product(product_id, staff=True)

@staff.post("/products", response_model=Product, status_code=201)
def create(body: ProductWrite):
    return repository.write_product(body.model_dump(mode="json"))

@staff.post("/product-matches")
def product_matches(body: ProductWrite):
    """Products already in the catalogue that this new one may duplicate. Sizes already joined to it are left out."""
    from app import duplicates
    return {"items": [m for m in duplicates.find(body.model_dump(mode="json")) if not m["linked"]]}

@staff.put("/products/{product_id}", response_model=Product)
def update(product_id: int, body: ProductUpdate):
    return repository.write_product(body.model_dump(mode="json", exclude={"version"}), product_id, body.version)

@staff.delete("/products/{product_id}", status_code=204)
def delete(product_id: int, version: int = Query(ge=1)):
    repository.delete_product(product_id, version)
    return Response(status_code=204)

@staff.get("/audit")
def audit():
    return repository.list_audit()

router.include_router(staff)
