"""Publish catalog changes to the storefront immediately.

The storefront caches public catalog data for 60 seconds. After a successful
change (from the warehouse or a partner agent) we call its revalidation hook so
visitors see the change on their next page load. Bursts of changes collapse into
at most one extra call, and failures only mean the normal 60-second refresh.
"""
import asyncio
import logging

import httpx

from app.core.config import settings

log = logging.getLogger("dharmik.storefront_sync")
_state = {"running": False, "pending": False}
_tasks: set[asyncio.Task] = set()


def configured() -> bool:
    return bool(settings.storefront_revalidate_url and settings.storefront_revalidate_secret.get_secret_value())


async def _send():
    try:
        async with httpx.AsyncClient(timeout=5, follow_redirects=False, trust_env=False) as client:
            response = await client.post(settings.storefront_revalidate_url,
                                         headers={"x-revalidate-secret": settings.storefront_revalidate_secret.get_secret_value()})
        if response.status_code >= 300:
            log.warning("Storefront revalidation returned HTTP %s", response.status_code)
    except httpx.HTTPError:
        log.warning("Storefront revalidation failed; the store refreshes within 60 seconds anyway")


async def _run():
    _state["running"] = True
    try:
        while True:
            _state["pending"] = False
            await _send()
            if not _state["pending"]:
                return
    finally:
        _state["running"] = False


def publish():
    """Schedule a storefront refresh from async code. Never raises."""
    if not configured():
        return
    if _state["running"]:
        _state["pending"] = True
        return
    try:
        task = asyncio.get_running_loop().create_task(_run())
    except RuntimeError:
        return
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


WAREHOUSE_PREFIX = "/api/v1/warehouse/"
# Staff writes that change what shoppers see. Partner client admin and media uploads do not.
PUBLISHED_PATHS = ("products", "families", "homepage", "theme", "delivery", "combos", "reviews", "lots", "orders", "returns")


def affects_storefront(method: str, path: str, status: int) -> bool:
    if method in {"GET", "HEAD", "OPTIONS"} or status >= 400 or not path.startswith(WAREHOUSE_PREFIX):
        return False
    route = path[len(WAREHOUSE_PREFIX):].strip("/").split("/")
    # A guide's drafts stay in the warehouse; only approving one or taking it down changes the store.
    if route[0] == "guides":
        return route[-1] in ("approve", "take-down")
    return route[0] in PUBLISHED_PATHS
