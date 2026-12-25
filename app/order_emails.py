"""Order confirmation emails, sent over SMTP by a background job.

The transaction that confirms an order also queues its email on the order itself,
so an order is never confirmed without one, and a slow or broken mail server can
never hold up or undo a checkout. The job claims each email before sending it, so
several backend workers do not send it twice, and retries failures with a delay.
"""
import logging
import smtplib
import ssl
from datetime import timedelta
from decimal import Decimal
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from html import escape
from uuid import uuid4

from pymongo import ReturnDocument

from app import commerce, mongo_repository as db
from app.core.config import settings

log = logging.getLogger("dharmik.order_emails")

RETRY_MINUTES = (2, 10, 60, 360)  # Wait after each failed attempt; the next failure is final.
CLAIM = timedelta(minutes=10)  # A worker that stops mid-send gives the email up after this long.
STALE = timedelta(days=2)  # A confirmation later than this would confuse more than help.
BATCH = 20


def configured():
    return bool(settings.smtp_host and settings.email_from and settings.storefront_url)


def initialize():
    db.collection("orders").create_index([("confirmation_email.status", 1), ("confirmation_email.next_at", 1)],
        partialFilterExpression={"confirmation_email.status": {"$type": "string"}})


def queue(order):
    """Mark an order for its confirmation email. The caller saves it in its own transaction."""
    if order.get("customer", {}).get("email") and "confirmation_email" not in order:
        order["confirmation_email"] = {"status": "pending", "attempts": 0, "queued_at": commerce.now(), "next_at": commerce.now()}


def money(value):
    return f"₹{Decimal(str(value)):,.2f}"


def content(order, return_days):
    """Subject, plain text and HTML for one order. Everything shown comes from the saved order."""
    review = order["fulfillment_status"] == "review_required"
    cod = order.get("payment_method") == "cod"
    name = (order["customer"].get("name") or "").strip() or "there"
    address = order["shipping_address"]
    url = f"{settings.storefront_url}/orders/{order['_id']}"
    if review:
        subject = f"We've received your payment for {order['number']}"
        title = "We've received your payment"
        intro = "Something about this order needs a check by our team before we can prepare it. We'll either confirm it or refund you. There's no need to pay again."
    else:
        subject = f"Order confirmed: {order['number']}"
        title = "Your order is confirmed"
        intro = "Thank you for shopping with Dharmik Foods. We're getting your order ready."

    lines = [(line["name"], line.get("pack_size") or "", line["quantity"], money(line["line_total"])) for line in order["items"]]
    totals = [("Subtotal", money(order["subtotal"]))]
    combo_saving = Decimal(order.get("combo_discount") or "0")
    other_discount = Decimal(order.get("discount") or "0") - combo_saving
    if combo_saving > 0:
        totals.append(("Combo saving", "−" + money(combo_saving)))
    if other_discount > 0:
        totals.append(("Discount", "−" + money(other_discount)))
    if Decimal(order.get("points_discount") or "0") > 0:
        totals.append(("Reward points", "−" + money(order["points_discount"])))
    totals.append(("Delivery", money(order["shipping"]) if Decimal(order["shipping"]) > 0 else "Free"))
    totals.append(("To pay on delivery" if cod else "Total paid", money(order["total"])))
    destination = [part for part in (address.get("recipient"), address.get("line1"), address.get("line2"),
        f"{address.get('city', '')}, {address.get('state', '')} {address.get('postal_code', '')}") if part]
    notes = []
    if order.get("gift"):
        notes.append(f"This is a gift from {order['gift']['sender_name']}. " + ("Your message will go in the parcel." if order["gift"].get("message") else "You didn't add a message."))
    if not review:
        notes.append("You can cancel from your order page until the order is packed.")
        if return_days:
            notes.append(f"If something is wrong when it arrives, ask for a refund or replacement within {return_days} day{'s' if return_days != 1 else ''} of delivery.")
    notes.append("This email is an order confirmation, not a tax invoice.")

    text = "\n".join([f"Hello {name},", "", title + ".", intro, "", f"Order {order['number']}", ""]
        + [f"{quantity} x {item}{f' ({pack})' if pack else ''}: {total}" for item, pack, quantity, total in lines] + [""]
        + [f"{label}: {value}" for label, value in totals]
        + ["", "Delivering to:"] + destination + ["", f"View your order: {url}", ""] + notes + ["", "Dharmik Foods"])

    e = lambda value: escape(str(value), quote=True)
    cell = "padding:10px 0;border-bottom:1px solid #e4e0d6;"
    rows = "".join(f'<tr><td style="{cell}">{e(item)}<br><span style="color:#5d655e;font-size:13px">{e(f"{pack} · " if pack else "")}Qty {quantity}</span></td>'
        f'<td align="right" style="{cell}white-space:nowrap;vertical-align:top">{e(total)}</td></tr>' for item, pack, quantity, total in lines)
    sums = "".join(f'<tr><td style="padding:5px 0;{"font-weight:bold;" if i == len(totals) - 1 else ""}">{e(label)}</td>'
        f'<td align="right" style="padding:5px 0;{"font-weight:bold;" if i == len(totals) - 1 else ""}">{e(value)}</td></tr>' for i, (label, value) in enumerate(totals))
    html = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>{e(subject)}</title></head>
<body style="margin:0;padding:24px 12px;background:#f6f4ee;font-family:Arial,Helvetica,sans-serif;color:#1f2a22;font-size:15px;line-height:1.6">
<table role="presentation" align="center" width="100%" cellpadding="0" cellspacing="0" style="max-width:560px;margin:0 auto;background:#ffffff;border:1px solid #e4e0d6;border-radius:12px">
<tr><td style="padding:28px">
<p style="margin:0 0 20px;font-weight:bold;color:#2f5d3a">Dharmik Foods</p>
<h1 style="margin:0 0 12px;font-size:24px;line-height:1.25">{e(title)}</h1>
<p style="margin:0 0 6px">Hello {e(name)},</p>
<p style="margin:0 0 20px">{e(intro)}</p>
<p style="margin:0 0 8px;font-weight:bold">Order {e(order["number"])}</p>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="font-size:15px">{rows}</table>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin-top:12px;font-size:15px">{sums}</table>
<p style="margin:22px 0 4px;font-weight:bold">Delivering to</p>
<p style="margin:0 0 24px">{"<br>".join(e(part) for part in destination)}</p>
<p style="margin:0 0 24px"><a href="{e(url)}" style="display:inline-block;padding:12px 22px;border-radius:8px;background:#2f5d3a;color:#ffffff;text-decoration:none;font-weight:bold">View your order</a></p>
{"".join(f'<p style="margin:0 0 8px;color:#5d655e;font-size:13px">{e(note)}</p>' for note in notes)}
</td></tr></table></body></html>"""
    return subject, text, html


def build(order, return_days):
    subject, text, html = content(order, return_days)
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = formataddr(("Dharmik Foods", settings.email_from))
    message["To"] = order["customer"]["email"]
    if settings.email_reply_to:
        message["Reply-To"] = settings.email_reply_to
    message["Date"] = formatdate()
    message["Message-ID"] = make_msgid(domain=settings.email_from.rpartition("@")[2])
    message["Auto-Submitted"] = "auto-generated"
    message.set_content(text)
    message.add_alternative(html, subtype="html")
    return message


def deliver(message):
    """Send one message. The connection is always encrypted before signing in."""
    context = ssl.create_default_context()
    if settings.smtp_port == 465:
        server = smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=20, context=context)
    else:
        server = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20)
    with server:
        if settings.smtp_port != 465:
            server.starttls(context=context)
        if settings.smtp_username:
            server.login(settings.smtp_username, settings.smtp_password.get_secret_value())
        server.send_message(message)


def claim():
    now = commerce.now()
    return db.collection("orders").find_one_and_update(
        {"confirmation_email.status": {"$in": ["pending", "sending"]}, "confirmation_email.next_at": {"$lte": now}},
        {"$set": {"confirmation_email.status": "sending", "confirmation_email.claim": uuid4().hex, "confirmation_email.next_at": now + CLAIM},
         "$inc": {"confirmation_email.attempts": 1}},
        sort=[("confirmation_email.next_at", 1)], return_document=ReturnDocument.AFTER)


def finish(order, status, **extra):
    db.collection("orders").update_one({"_id": order["_id"], "confirmation_email.claim": order["confirmation_email"]["claim"]},
        {"$set": {"confirmation_email.status": status, **{"confirmation_email." + key: value for key, value in extra.items()}}})


def send_due():
    """Send queued confirmations. Without mail settings they stay queued, untouched."""
    if not configured():
        return 0
    from app import store_settings
    sent = 0
    for _ in range(BATCH):
        order = claim()
        if not order:
            break
        state = order["confirmation_email"]
        if order["fulfillment_status"] == "cancelled" or state["queued_at"] < commerce.now() - STALE:
            finish(order, "skipped")
            continue
        try:
            deliver(build(order, store_settings.get()["return_window_days"]))
        except Exception as error:  # noqa: BLE001 - one bad address must not stop the others
            # The error type only: SMTP errors can contain the customer's address.
            attempts = state["attempts"]
            log.warning("Confirmation email for %s failed on attempt %s (%s)", order["number"], attempts, type(error).__name__)
            if attempts > len(RETRY_MINUTES):
                finish(order, "failed", error=type(error).__name__)
            else:
                finish(order, "pending", error=type(error).__name__, next_at=commerce.now() + timedelta(minutes=RETRY_MINUTES[attempts - 1]))
        else:
            finish(order, "sent", sent_at=commerce.now())
            sent += 1
    return sent
