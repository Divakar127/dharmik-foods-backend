"""Who is making the current change, for audit records.

Warehouse requests keep the default ("warehouse"). The remote MCP endpoint sets
the API client's identity (for example "api:<client id>") around each tool call.
"""
from contextlib import contextmanager
from contextvars import ContextVar

current_actor: ContextVar[str] = ContextVar("current_actor", default="warehouse")


@contextmanager
def acting_as(actor: str):
    token = current_actor.set(actor)
    try:
        yield
    finally:
        current_actor.reset(token)


def for_customers(entry: dict) -> dict:
    """A timeline entry or refund as customers see it: which connected app did it is staff business."""
    return {**entry, "actor": "warehouse"} if str(entry.get("actor", "")).startswith("api:") else entry
