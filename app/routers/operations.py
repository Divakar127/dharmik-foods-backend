"""Staff operations: orders and shipping, returns, reviews, coupons, lots and analytics."""
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query

from app import analytics, combos, coupons, commerce, fulfillment, lots, refunds, restock, returns, reviews, shipping, store_settings, slots, loyalty, reminders
from app.core.config import settings
from app.security import require_staff


def mongo_only():
    if settings.database_backend != "mongodb":
        raise HTTPException(503, "Store operations require MongoDB")


router = APIRouter(prefix="/warehouse", tags=["Operations"], dependencies=[Depends(require_staff), Depends(mongo_only)])
OrderId = Path(pattern=r"^[a-f0-9]{32}$")


@router.get("/orders")
def orders(view: Literal[tuple(commerce.STAFF_VIEWS)] = "all", q: str = Query(default="", max_length=80), page: int = Query(default=1, ge=1, le=1000)):
    return commerce.staff_orders(view, q, page)


@router.get("/orders/{ident}")
def order(ident: str = OrderId):
    return fulfillment.staff_order(ident)


@router.post("/orders/{ident}/status")
def order_status(body: fulfillment.Transition, ident: str = OrderId):
    return fulfillment.transition(ident, body)


@router.post("/orders/{ident}/shipment")
def order_shipment(body: fulfillment.ShipmentCreate, ident: str = OrderId):
    return fulfillment.create_shipment(ident, body)


@router.post("/orders/{ident}/tracking")
def order_tracking(ident: str = OrderId):
    return fulfillment.refresh_tracking(ident)


@router.post("/orders/{ident}/refunds")
def order_refund(body: fulfillment.RefundCreate, ident: str = OrderId):
    return fulfillment.staff_refund(ident, body)


@router.post("/orders/{ident}/refunds/{refund_id}/retry")
def retry_refund(ident: str = OrderId, refund_id: str = Path(pattern=r"^[a-f0-9]{32}$")):
    return refunds.retry(ident, refund_id)


@router.get("/shipping/config")
def shipping_config():
    return {"shiprocket_configured": shipping.configured(), "webhook_configured": bool(settings.shiprocket_webhook_token.get_secret_value()),
        "defaults": shipping.package_defaults()}


@router.get("/returns")
def return_list(status: Literal["", "requested", "approved", "received", "rejected", "refunded", "replaced"] = "", page: int = Query(default=1, ge=1)):
    return returns.staff_list(status, page)


@router.post("/returns/{ident}/action")
def return_action(body: returns.ReturnAction, ident: str = OrderId):
    return returns.act(ident, body)


@router.get("/reviews")
def review_queue(status: Literal["", "pending", "approved", "rejected"] = "pending", page: int = Query(default=1, ge=1)):
    return reviews.queue(status, page)


@router.post("/reviews/{ident}/moderate")
def moderate_review(body: reviews.Moderation, ident: str = OrderId):
    return reviews.moderate(ident, body)


@router.get("/coupons")
def coupon_list():
    return coupons.staff_list()


@router.post("/coupons", status_code=201)
def coupon_create(body: coupons.CouponCreate):
    return coupons.create(body)


@router.put("/coupons/{code}")
def coupon_update(body: coupons.CouponWrite, code: str = Path(pattern=coupons.CODE)):
    return coupons.update(code, body)


ComboId = Path(pattern=r"^[a-f0-9]{32}$")


@router.get("/combos")
def combo_list():
    return combos.staff_list()


@router.post("/combos", status_code=201)
def combo_create(body: combos.ComboWrite):
    return combos.create(body)


@router.put("/combos/{ident}")
def combo_update(body: combos.ComboUpdate, ident: str = ComboId):
    return combos.update(ident, body)


@router.delete("/combos/{ident}", status_code=204)
def combo_delete(ident: str = ComboId):
    combos.delete(ident)


AlertId = Path(pattern=r"^[a-f0-9]{64}$")


@router.get("/restock-alerts")
def restock_list():
    return restock.staff_list()


@router.post("/restock-alerts/{ident}/contacted")
def restock_contacted(ident: str = AlertId):
    return restock.mark_contacted(ident)


@router.delete("/restock-alerts/{ident}")
def restock_remove(ident: str = AlertId):
    return restock.remove(ident)


@router.get("/checkout-settings")
def checkout_settings():
    return store_settings.read()


@router.put("/checkout-settings")
def save_checkout_settings(body: store_settings.CheckoutSettings):
    return store_settings.save(body)


@router.get("/products/{product_id}/lots")
def product_lots(product_id: int):
    return lots.list_lots(product_id)


@router.post("/products/{product_id}/lots", status_code=201)
def receive_lot(product_id: int, body: lots.LotReceive):
    return lots.receive(product_id, body)


@router.patch("/lots/{ident}")
def adjust_lot(body: lots.LotAdjust, ident: str = OrderId):
    return lots.adjust(ident, body)


@router.get("/lots/{ident}/trace")
def trace_lot(ident: str = OrderId):
    return lots.trace(ident)


@router.post("/lots/write-off-expired")
def write_off():
    return lots.write_off_expired()


@router.get("/stock-alerts")
def stock_alerts(days: int = Query(default=30, ge=1, le=180)):
    return lots.alerts(days)


@router.get("/analytics")
def sales_analytics(days: int = Query(default=30, ge=1, le=365)):
    return analytics.report(days)


@router.get("/attention")
def attention():
    return analytics.attention()


@router.get("/slot-settings")
def slot_settings():
    return {"settings": slots.read(), "schedule": slots.schedule()}


@router.put("/slot-settings")
def save_slot_settings(body: slots.SlotSettings):
    return {"settings": slots.save(body), "schedule": slots.schedule()}


@router.get("/loyalty-settings")
def loyalty_settings():
    return loyalty.read()


@router.put("/loyalty-settings")
def save_loyalty_settings(body: loyalty.LoyaltySettings):
    return loyalty.save(body)


@router.get("/reminder-settings")
def reminder_settings():
    return reminders.read()


@router.put("/reminder-settings")
def save_reminder_settings(body: reminders.ReminderSettings):
    return reminders.save(body)
