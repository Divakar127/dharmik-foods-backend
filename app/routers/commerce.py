import re
from typing import Literal
from fastapi import APIRouter, Depends, Header, HTTPException, Path, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from app import combos, commerce, restock, whatsapp_auth, payments, fulfillment, returns, reviews, shipping, slots, loyalty, recommendations, reminders
from app.core.config import settings

router = APIRouter(tags=["Customer commerce"])

def mongo_only():
    if settings.database_backend != "mongodb":
        raise HTTPException(503, "Customer commerce requires MongoDB")

router.dependencies.append(Depends(mongo_only))

def user(authorization: str = Header(default="")):
    return commerce.user_for(authorization.removeprefix("Bearer "))

def optional_user(authorization: str = Header(default="")):
    if authorization:
        return commerce.user_for(authorization.removeprefix("Bearer "))
    return None

class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

class GoogleCallback(Input):
    state: str = Field(min_length=43, max_length=128)
    code: str = Field(min_length=1, max_length=4096)
    guest_token: str = Field(default="", max_length=128)

class WhatsAppStart(Input):
    phone: str = Field(pattern=r"^\+[1-9][0-9]{7,14}$")
    consent: Literal[True]

class WhatsAppVerify(Input):
    phone: str = Field(pattern=r"^\+[1-9][0-9]{7,14}$")
    challenge_id: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")
    code: str = Field(pattern=r"^[0-9]{6}$")
    guest_token: str = Field(default="", max_length=128)

class CustomerName(Input):
    name: str = Field(min_length=2, max_length=120)

    @field_validator("name")
    @classmethod
    def real_name(cls, value):
        if value.casefold() == "customer" or not re.search(r"[^\W\d_]", value) or any(ord(c) < 32 for c in value):
            raise ValueError("Enter your name, not a placeholder")
        return value

class Profile(CustomerName):
    phone: str = Field(min_length=10, max_length=24)
    email: str = Field(default="", max_length=254)

    @field_validator("email")
    @classmethod
    def email_format(cls, value):
        value = value.strip()
        if value and not re.fullmatch(r"[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+", value):
            raise ValueError("Enter a valid email address")
        return value.casefold()

    @field_validator("phone")
    @classmethod
    def phone_format(cls, value):
        value = re.sub(r"[\s()-]", "", value)
        if not re.fullmatch(r"\+[1-9][0-9]{7,14}", value):
            raise ValueError("Use an international phone number, for example +919876543210")
        return value

class CartItem(Input):
    product_id: int = Field(gt=0)
    quantity: int = Field(ge=0, le=99)
    version: int = Field(ge=0)

class Address(Input):
    recipient: str = Field(min_length=2, max_length=120)
    line1: str = Field(min_length=5, max_length=180)
    line2: str = Field(default="", max_length=180)
    city: str = Field(min_length=2, max_length=100)
    state: str = Field(min_length=2, max_length=100)
    postal_code: str = Field(pattern=r"^[1-9][0-9]{5}$")
    country: Literal["India"] = "India"

class Gift(Input):
    recipient_phone: str = Field(min_length=10, max_length=24)
    sender_name: str = Field(min_length=2, max_length=80)
    message: str = Field(default="", max_length=300)

    @field_validator("recipient_phone")
    @classmethod
    def phone_format(cls, value):
        return restock.indian_mobile(value)

    @field_validator("sender_name", "message")
    @classmethod
    def printable(cls, value):
        value = value.replace("\r\n", "\n")
        if any(ord(c) < 32 and c != "\n" for c in value):
            raise ValueError("Remove any unusual characters")
        return value

class OrderCreate(Input):
    address: Address
    gift: Gift | None = None
    cart_version: int = Field(ge=1)
    quote_token: str = Field(pattern=r"^[a-f0-9]{64}$")
    idempotency_key: str = Field(pattern=r"^[a-zA-Z0-9_-]{20,100}$")
    acknowledge_unpaid: Literal[True]
    payment_method: Literal["online", "cod"] = "online"
    delivery_slot: slots.SlotChoice | None = None

class PointsChoice(Input):
    use: bool
    version: int = Field(ge=0)

class CouponApply(Input):
    code: str = Field(default="", max_length=24)
    version: int = Field(ge=0)

class PaymentVerification(Input):
    razorpay_order_id: str = Field(pattern=r"^order_[A-Za-z0-9]+$")
    razorpay_payment_id: str = Field(pattern=r"^pay_[A-Za-z0-9]+$")
    razorpay_signature: str = Field(pattern=r"^[a-fA-F0-9]{64}$")

@router.get("/payments/config")
def payment_config():
    from app import store_settings
    config = store_settings.read()
    return {**payments.config(), "cod": {"enabled": config["cod_enabled"], "max_order_value": config["cod_max_order_value"],
        "requires_verified_phone": config["cod_requires_verified_phone"]}, "return_window_days": config["return_window_days"],
        "slots_enabled": slots.read()["enabled"]}

@router.post("/orders/{ident}/payment")
def start_payment(ident: str, current=Depends(user)):
    return payments.start(current, ident)

@router.post("/orders/{ident}/payment/verify")
def verify_payment(ident: str, body: PaymentVerification, current=Depends(user)):
    return payments.verify(current, ident, body.razorpay_order_id, body.razorpay_payment_id, body.razorpay_signature)

@router.post("/orders/{ident}/payment/status")
def payment_status(ident: str, current=Depends(user)):
    return payments.reconcile(current, ident)

@router.post("/payments/razorpay/webhook")
async def payment_webhook(request: Request):
    raw = bytearray()
    async for part in request.stream():
        raw.extend(part)
        if len(raw) > 262144:
            raise HTTPException(413, "Webhook payload too large")
    # Database and HTTP work runs in FastAPI's thread pool.
    from starlette.concurrency import run_in_threadpool
    return await run_in_threadpool(payments.webhook, bytes(raw), request.headers.get("x-razorpay-signature", ""))

@router.get("/auth/config")
def auth_config():
    return {"google_configured": commerce.google_configured(), "whatsapp_configured": whatsapp_auth.configured(),
            "phone_verification_enabled": whatsapp_auth.configured()}

@router.post("/auth/whatsapp/start")
def whatsapp_start(body: WhatsAppStart, request: Request):
    commerce.limit_auth(request.client.host if request.client else "unknown")
    return whatsapp_auth.start(body.phone)

@router.post("/auth/whatsapp/verify")
def whatsapp_verify(body: WhatsAppVerify, request: Request):
    commerce.limit_auth(request.client.host if request.client else "unknown")
    return whatsapp_auth.verify(body.phone, body.challenge_id, body.code, body.guest_token)

@router.post("/auth/google/start")
def google_start(request: Request):
    commerce.limit_auth(request.client.host if request.client else "unknown")
    return commerce.google_start()

@router.post("/auth/google/callback")
def google_callback(body: GoogleCallback, request: Request):
    commerce.limit_auth(request.client.host if request.client else "unknown")
    return commerce.google_finish(body.state, body.code, body.guest_token)

@router.get("/auth/me")
def me(current=Depends(user)):
    return commerce.public_user(current)

@router.patch("/auth/name")
def customer_name(body: CustomerName, current=Depends(user)):
    return commerce.update_name(current, body.name)

@router.patch("/auth/me")
def profile(body: Profile, current=Depends(user)):
    return commerce.update_profile(current, body)

@router.post("/auth/logout", status_code=204)
def logout(authorization: str = Header(default="")):
    commerce.logout(authorization.removeprefix("Bearer "))

@router.get("/cart")
def cart(current=Depends(optional_user), x_cart_token: str = Header(default="", max_length=128)):
    return commerce.get_cart(current, x_cart_token)

@router.put("/cart/items")
def cart_item(body: CartItem, current=Depends(optional_user), x_cart_token: str = Header(default="", max_length=128)):
    return commerce.set_cart_item(current, x_cart_token, body)

@router.get("/combos")
def combo_list():
    return combos.public()

@router.post("/cart/combos/{ident}")
def cart_combo(body: combos.ComboAdd, ident: str = Path(pattern=r"^[a-f0-9]{32}$"), current=Depends(optional_user),
               x_cart_token: str = Header(default="", max_length=128)):
    return combos.add_to_cart(current, x_cart_token, ident, body)

@router.post("/products/{product_id}/restock-alerts", status_code=201)
def restock_alert(product_id: int, body: restock.RestockRequest, request: Request):
    return restock.subscribe(product_id, body, request.client.host if request.client else "unknown")

@router.post("/orders", status_code=201)
def create_order(body: OrderCreate, current=Depends(user)):
    return commerce.create_order(current, body)

@router.get("/orders")
def orders(current=Depends(user)):
    return commerce.orders(current)

@router.get("/orders/{ident}")
def order(ident: str, current=Depends(user)):
    return commerce.order(current, ident)

@router.put("/cart/coupon")
def cart_coupon(body: CouponApply, current=Depends(optional_user), x_cart_token: str = Header(default="", max_length=128)):
    return commerce.set_coupon(current, x_cart_token, body.code, body.version)

@router.post("/orders/{ident}/cancel")
def cancel_order(ident: str, body: fulfillment.CustomerCancel, current=Depends(user)):
    return fulfillment.customer_cancel(current, ident, body.reason)

@router.get("/orders/{ident}/returns")
def order_returns(ident: str, current=Depends(user)):
    return returns.for_order(current, ident)

@router.post("/orders/{ident}/returns", status_code=201)
def request_return(ident: str, body: returns.ReturnRequest, current=Depends(user)):
    return returns.request(current, ident, body)

@router.get("/products/{product_id}/reviews")
def product_reviews(product_id: int, page: int = Query(default=1, ge=1, le=500), sort: Literal["recent", "highest", "lowest"] = "recent"):
    return reviews.public(product_id, page, sort)

@router.get("/products/{product_id}/reviews/me")
def my_review(product_id: int, current=Depends(user)):
    return reviews.mine(current, product_id)

@router.put("/products/{product_id}/reviews/me")
def write_review(product_id: int, body: reviews.ReviewWrite, current=Depends(user)):
    return reviews.write(current, product_id, body)

@router.post("/shipping/courier-updates")
async def courier_updates(request: Request):
    # Shiprocket webhook. Its URL must not contain words like "shiprocket", hence the neutral path.
    if not shipping.webhook_authorized(request.headers.get("x-api-key", "")):
        raise HTTPException(401, "Invalid courier token")
    raw = await request.body()
    if len(raw) > 262144:
        raise HTTPException(413, "Payload too large")
    try:
        import json
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError()
    except ValueError:
        raise HTTPException(400, "Invalid payload") from None
    from starlette.concurrency import run_in_threadpool
    return await run_in_threadpool(fulfillment.courier_webhook, payload)


@router.get("/delivery/slots")
def delivery_slots():
    return slots.public()

@router.put("/cart/points")
def cart_points(body: PointsChoice, current=Depends(user)):
    return commerce.set_points(current, body.use, body.version)

@router.get("/cart/recommendations")
def cart_recommendations(current=Depends(optional_user), x_cart_token: str = Header(default="", max_length=128)):
    if not current and not x_cart_token:
        return {"items": []}
    return recommendations.for_cart(current, x_cart_token)

@router.get("/products/{product_id}/recommendations")
def product_recommendations(product_id: int):
    return recommendations.for_product(product_id)

@router.get("/account/rewards")
def rewards(current=Depends(user)):
    return loyalty.summary(current)

@router.post("/account/referral")
def referral(body: loyalty.ReferralCode, current=Depends(user)):
    return loyalty.apply_referral(current, body.code)

@router.get("/account/preferences")
def preferences(current=Depends(user)):
    return reminders.preferences(current)

@router.put("/account/preferences")
def set_preferences(body: reminders.Preferences, current=Depends(user)):
    return reminders.set_preferences(current, body)

@router.get("/account/buy-again")
def buy_again(current=Depends(user)):
    return reminders.buy_again(current)

@router.get("/account/repeat-plans")
def repeat_plans(current=Depends(user)):
    return reminders.plans(current)

@router.delete("/account/repeat-plans/{plan_id}")
def stop_repeat_plan(plan_id: str = Path(pattern=r"^[a-f0-9]{32}$"), current=Depends(user)):
    return reminders.stop_plan(current, plan_id)

@router.post("/orders/{ident}/reorder")
def reorder(ident: str, body: reminders.Reorder, current=Depends(user)):
    return reminders.reorder(current, ident, body)

@router.post("/orders/{ident}/repeat", status_code=201)
def repeat(ident: str, body: reminders.RepeatPlanCreate, current=Depends(user)):
    return reminders.create_plan(current, ident, body)
