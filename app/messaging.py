"""Outbound WhatsApp template messages (reminders). OTP sending stays in whatsapp_auth."""
import requests

from app.core.config import settings


class NotSent(Exception):
    pass


def configured(template):
    return bool(template and settings.whatsapp_access_token.get_secret_value() and settings.whatsapp_phone_number_id)


def send_template(phone, template, body_params, button_suffix=None):
    """Send an approved template. Returns the WhatsApp message id or raises NotSent."""
    if not configured(template):
        raise NotSent("template not configured")
    components = [{"type": "body", "parameters": [{"type": "text", "text": str(p)[:200]} for p in body_params]}]
    if button_suffix:
        components.append({"type": "button", "sub_type": "url", "index": "0", "parameters": [{"type": "text", "text": button_suffix}]})
    body = {"messaging_product": "whatsapp", "to": phone.lstrip("+"), "type": "template",
            "template": {"name": template, "language": {"code": settings.whatsapp_template_language}, "components": components}}
    try:
        # No automatic retries: a timeout may already have delivered the message.
        response = requests.post(f"https://graph.facebook.com/{settings.whatsapp_graph_version}/{settings.whatsapp_phone_number_id}/messages",
            headers={"Authorization": "Bearer " + settings.whatsapp_access_token.get_secret_value()}, json=body, timeout=10)
        response.raise_for_status()
        messages = response.json().get("messages") or []
        if not messages:
            raise ValueError("not accepted")
        return messages[0].get("id", "")
    except (requests.RequestException, ValueError) as error:
        raise NotSent(str(error)[:200]) from None
