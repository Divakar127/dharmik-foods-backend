"""Browser pages for the partner OAuth sign-in step (served by the API, not the storefront)."""
from html import escape
from urllib.parse import urlparse

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app import partner_oauth
from app.core.config import settings

router = APIRouter(prefix="/oauth/partner", include_in_schema=False)

SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:; base-uri 'none'; frame-ancestors 'none'",
    "X-Frame-Options": "DENY",
    # Not "no-referrer": under that policy browsers send "Origin: null" with the key form, and the
    # same-origin check below rejected every real sign-in. "same-origin" still never sends the
    # sign-in URL (which carries the request id) to another site.
    "Referrer-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
}


def same_origin_post(http: Request) -> bool:
    """The key form was posted from our own sign-in page (CSRF guard)."""
    origin = (http.headers.get("origin") or "").rstrip("/")
    if not origin:
        return True
    if origin == settings.public_api_url.rstrip("/"):
        return True
    # Pages served before the policy change still post "Origin: null"; browsers mark those same-origin.
    return origin == "null" and http.headers.get("sec-fetch-site") == "same-origin"

STYLE = """
*{box-sizing:border-box}body{margin:0;min-height:100vh;display:grid;place-items:center;background:#f5f3ec;color:#1f2a1f;
font:16px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif;padding:24px}
main{width:100%;max-width:440px;background:#fff;border-radius:16px;padding:32px;box-shadow:0 10px 40px rgba(31,42,31,.08)}
.brand{font-weight:700;letter-spacing:.04em;color:#2f6b3a;font-size:13px;text-transform:uppercase;margin:0 0 20px}
h1{font-size:22px;line-height:1.3;margin:0 0 12px}p{margin:0 0 14px;color:#4a554a}.small{font-size:13px}
.note{background:#f5f3ec;border-radius:10px;padding:12px 14px;font-size:14px;margin:0 0 20px}
label{display:block;font-weight:600;font-size:14px;margin:0 0 6px}
input{width:100%;padding:11px 12px;border:1px solid #c9cfc4;border-radius:10px;font:inherit;margin:0 0 14px}
input:focus{outline:2px solid #2f6b3a;outline-offset:1px}
button,.button{display:block;width:100%;padding:12px 16px;border-radius:10px;border:0;font:600 15px system-ui,sans-serif;cursor:pointer;
text-align:center;text-decoration:none;margin:0 0 10px}
.primary{background:#2f6b3a;color:#fff}.secondary{background:#fff;color:#1f2a1f;border:1px solid #c9cfc4}
.link{background:none;color:#4a554a;font-weight:500;padding:6px}
.error{background:#fdecea;color:#8a1c12;border-radius:10px;padding:10px 12px;font-size:14px;margin:0 0 14px}
.or{display:flex;align-items:center;gap:10px;color:#7a847a;font-size:13px;margin:6px 0 14px}.or:before,.or:after{content:"";flex:1;border-top:1px solid #e2e5de}
"""


def page(title: str, body: str, status: int = 200) -> HTMLResponse:
    html = (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<meta name="robots" content="noindex"><title>{escape(title)} · Dharmik Foods</title><style>{STYLE}</style></head>'
            f'<body><main><p class="brand">Dharmik Foods · Partner access</p>{body}</main></body></html>')
    return HTMLResponse(html, status_code=status, headers=SECURITY_HEADERS)


def problem(message: str, status: int = 400) -> HTMLResponse:
    return page("Sign-in problem", f"<h1>We couldn't finish connecting</h1><p>{escape(message)}</p>"
                "<p class=\"small\">You can close this window and start again from your app.</p>", status)


def redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


def return_host(doc) -> str:
    return urlparse(doc["params"]["redirect_uri"]).hostname or "your app"


def sign_in_page(request_id: str, doc, error: str = "", status: int = 200) -> HTMLResponse:
    app_name, host = escape(doc["app_name"]), escape(return_host(doc))
    google = ""
    if partner_oauth.google_enabled():
        google = (f'<a class="button secondary" href="/oauth/partner/google?request={escape(request_id)}">Continue with Google</a>'
                  '<div class="or">or use a partner API key</div>')
    body = (f"<h1>{app_name} wants to connect to your Dharmik Foods partner account</h1>"
            f'<div class="note">If you approve, {app_name} can use the partner API with the permissions Dharmik Foods gave your account. '
            f"Changes it makes go live on the store immediately. You'll return to <strong>{host}</strong>.</div>"
            + (f'<p class="error" role="alert">{escape(error)}</p>' if error else "")
            + google
            + '<form method="post" action="/oauth/partner/sign-in" autocomplete="off">'
            f'<input type="hidden" name="request" value="{escape(request_id)}">'
            '<label for="key">Partner API key</label>'
            '<input id="key" name="key" type="password" placeholder="dmk_…" spellcheck="false" autocapitalize="off">'
            '<button class="primary" name="action" value="approve" type="submit">Approve connection</button>'
            '<button class="link" name="action" value="deny" type="submit" formnovalidate>Cancel</button></form>'
            '<p class="small">The key is checked here and is never shared with the app. '
            "Don't have one? Ask your Dharmik Foods contact.</p>")
    return page("Connect an app", body, status)


@router.get("/sign-in")
def sign_in(request: str = ""):
    doc = partner_oauth.pending(request) if request else None
    if not doc:
        return problem("This sign-in link expired or was already used.")
    return sign_in_page(request, doc)


@router.post("/sign-in")
def submit(http: Request, request: str = Form(""), action: str = Form("approve"), key: str = Form("")):
    if not same_origin_post(http):
        return problem("This form must be submitted from the Dharmik Foods sign-in page.", 403)
    if action == "deny":
        url = partner_oauth.deny(request) if request else None
        return redirect(url) if url else problem("This sign-in link expired or was already used.")
    if not request or len(key) > 200:
        return problem("This sign-in link expired or was already used.")
    url, error = partner_oauth.approve_with_key(request, key)
    if url:
        return redirect(url)
    doc = partner_oauth.pending(request)
    return sign_in_page(request, doc, error, 401) if doc else problem(error)


@router.get("/google")
def google(request: str = ""):
    if not partner_oauth.google_enabled():
        return problem("Google sign-in is not available for partners yet. Use your partner API key.", 404)
    try:
        return redirect(partner_oauth.start_google(request))
    except HTTPException as error:
        return problem(str(error.detail), error.status_code)


@router.get("/google/callback")
def google_callback(state: str = "", code: str = "", error: str = ""):
    if error or not state or not code:
        return problem("Google sign-in was cancelled.")
    try:
        url, message = partner_oauth.finish_google(state, code)
    except HTTPException as failure:
        return problem(str(failure.detail), failure.status_code)
    return redirect(url) if url else problem(message, 403)
