"""Background jobs that run once per interval even with several backend workers.

Each job takes a lease in the metadata collection before running. A worker that
finds the lease held skips that round; a crashed worker's lease simply expires.
"""
import asyncio
import logging
from datetime import timedelta
from uuid import uuid4

from pymongo.errors import DuplicateKeyError

from app import mongo_repository as db

log = logging.getLogger("dharmik.jobs")


def lease(name, seconds):
    """True when this worker may run the job now."""
    from app.commerce import now
    try:
        db.collection("metadata").update_one(
            {"_id": "job:" + name, "$or": [{"until": {"$lt": now()}}, {"until": {"$exists": False}}]},
            {"$set": {"until": now() + timedelta(seconds=seconds), "owner": uuid4().hex, "started_at": now()}}, upsert=True)
    except DuplicateKeyError:
        return False  # The lease is held by another worker and has not expired.
    return True


JOBS = []


def every(seconds):
    def register(fn):
        JOBS.append((fn.__name__, seconds, fn))
        return fn
    return register


async def run_forever():
    from starlette.concurrency import run_in_threadpool
    await asyncio.sleep(5)
    while True:
        for name, seconds, fn in JOBS:
            try:
                if await run_in_threadpool(lease, name, seconds - 5):
                    await run_in_threadpool(fn)
            except Exception:
                log.warning("Background job %s failed; it will run again next round", name, exc_info=True)
        await asyncio.sleep(60)


@every(3600)
def expire_lots():
    from app import lots
    lots.sweep()


@every(900)
def send_reminders():
    from app import reminders
    reminders.release_unpaid()
    reminders.run()


# Registered only where mail is set up. Otherwise a developer's backend on the same
# database would keep taking the lease and hold up the live store's emails.
from app import order_emails, restock  # noqa: E402

if order_emails.configured():
    @every(60)
    def send_order_emails():
        order_emails.send_due()

if restock.configured():
    @every(120)
    def send_restock_alerts():
        restock.send_due()
