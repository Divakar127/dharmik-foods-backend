from fastapi import APIRouter, Depends, HTTPException, Path, Query

from app import api_clients
from app.core.config import settings
from app.security import require_staff


def mongo_only():
    if settings.database_backend != "mongodb":
        raise HTTPException(503, "Partner API clients require MongoDB")


Ident = Path(pattern=r"^[a-f0-9]{32}$")
router = APIRouter(prefix="/warehouse", tags=["Partner API"], dependencies=[Depends(require_staff), Depends(mongo_only)])


@router.get("/api-clients")
def list_clients():
    return api_clients.list_clients()


@router.post("/api-clients", status_code=201)
def create_client(body: api_clients.ClientCreate):
    return api_clients.create_client(body)


@router.get("/api-clients/{ident}")
def get_client(ident: str = Ident):
    return api_clients.get_client(ident)


@router.patch("/api-clients/{ident}")
def update_client(body: api_clients.ClientPatch, ident: str = Ident):
    return api_clients.update_client(ident, body)


@router.post("/api-clients/{ident}/keys", status_code=201)
def issue_key(body: api_clients.KeyCreate, ident: str = Ident):
    return api_clients.issue_key(ident, body)


@router.delete("/api-clients/{ident}/keys/{key_id}")
def revoke_key(ident: str = Ident, key_id: str = Path(pattern=r"^[a-f0-9]{32}$")):
    return api_clients.revoke_key(ident, key_id)


@router.get("/api-activity")
def activity(client_id: str = Query(default="", pattern=r"^$|^[a-f0-9]{32}$"), writes_only: bool = False,
             page: int = Query(default=1, ge=1, le=1000)):
    return api_clients.list_activity(client_id, writes_only, page)


@router.get("/api-clients/{ident}/connections")
def connections(ident: str = Ident):
    """Apps connected to this partner through OAuth (Claude.ai, ChatGPT connectors and similar)."""
    from app import partner_oauth
    api_clients.get_client(ident)
    return {"items": partner_oauth.list_connections(ident)}


@router.delete("/api-clients/{ident}/connections/{grant_id}")
def revoke_connection(ident: str = Ident, grant_id: str = Path(pattern=r"^[a-f0-9]{32}$")):
    from app import partner_oauth
    return partner_oauth.revoke_connection(ident, grant_id)
