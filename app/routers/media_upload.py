"""The one-time upload link: agents send a file to it, people open it in a browser. The token in the address is the only key."""
import secrets

from fastapi import APIRouter, HTTPException, Path, Request
from fastapi.responses import HTMLResponse
from starlette.concurrency import run_in_threadpool

from app import experience, media_upload

router = APIRouter(prefix="/media/uploads", tags=["Partner API"])
Token = Path(pattern=r"^[A-Za-z0-9_-]{43}$")
PRIVATE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex", "X-Content-Type-Options": "nosniff"}

STYLE = """body{margin:0;min-height:100vh;display:grid;place-items:center;background:#e8eee2;color:#22301f;font:16px/1.5 system-ui,sans-serif}
main{box-sizing:border-box;width:min(440px,calc(100% - 32px));padding:32px;border-radius:16px;background:#fff}h1{margin:0 0 8px;font-size:24px;line-height:1.25}
p{margin:0 0 20px}label{display:block;margin-bottom:8px;font-weight:600}input{box-sizing:border-box;width:100%;margin-bottom:16px;padding:12px;border:1px solid #8b9a86;border-radius:8px;font:inherit}
button{width:100%;min-height:48px;border:0;border-radius:8px;background:#1c4631;color:#fff;font:600 16px system-ui,sans-serif;cursor:pointer}button:disabled{opacity:.55;cursor:default}
img{display:block;width:100%;max-height:260px;object-fit:contain;margin-bottom:16px}#note{margin:16px 0 0}:focus-visible{outline:3px solid #6aa84f;outline-offset:2px}"""
SCRIPT = """const file=document.getElementById("file"),send=document.getElementById("send"),note=document.getElementById("note"),view=document.getElementById("view");
file.onchange=()=>{const f=file.files[0];send.disabled=!f;note.textContent="";view.hidden=!f;if(f)view.src=URL.createObjectURL(f)};
send.onclick=async()=>{send.disabled=file.disabled=true;note.textContent="Uploading…";try{const r=await fetch(location.href,{method:"PUT",body:file.files[0]}),d=await r.json();
if(!r.ok)throw Error(typeof d.detail==="string"?d.detail:"The upload did not work. Try again.");note.textContent="Uploaded. Go back to your chat and say it is done.";send.hidden=true}
catch(e){note.textContent=e instanceof TypeError?"No connection. Try again.":e.message;send.disabled=file.disabled=false}};"""


def page(title, body, status=200, script=""):
    nonce = secrets.token_urlsafe(16)
    policy = f"default-src 'none'; style-src 'nonce-{nonce}'; script-src 'nonce-{nonce}'; img-src blob:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    html = (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title>'
            f'<style nonce="{nonce}">{STYLE}</style></head><body><main><h1>{title}</h1>{body}</main>' + (f'<script nonce="{nonce}">{script}</script>' if script else "") + "</body></html>")
    return HTMLResponse(html, status_code=status, headers={**PRIVATE, "Content-Security-Policy": policy})


@router.get("/{token}", include_in_schema=False)
async def upload_page(token: str = Token):
    if not await run_in_threadpool(media_upload.link_open, token):
        return page("This upload link has ended", "<p>It has expired or was already used. Ask for a new link in your chat.</p>", 410)
    return page("Upload a product image", '<p>JPEG, PNG or WebP, up to 8 MB. This link takes one image.</p><img id="view" alt="Your chosen image" hidden>'
                '<label for="file">Image</label><input id="file" type="file" accept="image/jpeg,image/png,image/webp"><button id="send" type="button" disabled>Upload image</button>'
                '<p id="note" role="status"></p>', script=SCRIPT)


@router.put("/{token}", include_in_schema=False)
@router.post("/{token}", include_in_schema=False)
async def upload_file(request: Request, token: str = Token):
    if request.headers.get("content-type", "").startswith("multipart/"):
        raise HTTPException(415, "Send the image file itself as the request body, for example: curl -T photo.png <link>")
    # Unknown links are turned away before any of the file is read.
    if not await run_in_threadpool(media_upload.link_open, token):
        raise HTTPException(410, "This upload link has expired or was already used. Ask for a new one.")
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > experience.MAX_UPLOAD:
            raise HTTPException(413, "Images must be 8 MB or smaller")
    from fastapi.responses import JSONResponse
    return JSONResponse(await run_in_threadpool(media_upload.receive, token, bytes(data)), 201, headers=PRIVATE)
