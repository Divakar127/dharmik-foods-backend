import asyncio
import logging
import os
from contextlib import AsyncExitStack, asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from app.core.config import settings
from app import repository
from app.routers import inventory, products, commerce, experience, enquiries, families, vendors, operations, api_clients as api_clients_router
from app.routers import media_upload as media_upload_router
from app.routers import product_guides as product_guides_router
from app import storefront_sync
from fastapi.staticfiles import StaticFiles
from app.experience import UPLOAD_DIR

@asynccontextmanager
async def lifespan(app):
    repository.initialize()
    if settings.database_backend == "mongodb":
        from app.commerce import initialize
        initialize()
        from app.experience import initialize as initialize_experience
        initialize_experience()
        from app.delivery import initialize as initialize_delivery
        initialize_delivery()
        from app.enquiries import initialize as initialize_enquiries
        initialize_enquiries()
        from app.vendors import initialize as initialize_vendors
        initialize_vendors()
        from app.api_clients import initialize as initialize_api_clients
        initialize_api_clients()
        from app.partner_oauth import initialize as initialize_partner_oauth
        initialize_partner_oauth()
        from app.media_upload import initialize as initialize_media_upload
        initialize_media_upload()
        from app import lots, coupons, combos, returns, reviews, loyalty, slots, reminders, order_emails, restock, product_guides
        for module in (lots, coupons, combos, returns, reviews, loyalty, slots, reminders, order_emails, restock, product_guides):
            module.initialize()
    async with AsyncExitStack() as stack:
        if settings.database_backend == "mongodb":
            from app import jobs
            runner = asyncio.create_task(jobs.run_forever())
            stack.callback(runner.cancel)
        if remote_mcp is not None:
            await stack.enter_async_context(remote_mcp.running())
        try:
            yield
        finally:
            repository.close()

class RemoteMCPMount:
    """Mount target for the partner MCP endpoint.

    A mounted app's own lifespan does not run, and an MCP session manager can only
    run once, so each API lifespan builds and starts a fresh MCP app here.
    """
    def __init__(self):
        self.app = None

    @asynccontextmanager
    async def running(self):
        from app.remote_mcp import create_remote_app, create_remote_server
        server = create_remote_server()
        app = create_remote_app(server)
        async with server.session_manager.run():
            self.app = app
            try:
                yield
            finally:
                self.app = None

    async def __call__(self, scope, receive, send):
        if self.app is None:
            from starlette.responses import JSONResponse
            await JSONResponse({"detail": "Not found"}, status_code=404)(scope, receive, send)
            return
        await self.app(scope, receive, send)


remote_mcp = RemoteMCPMount() if settings.remote_mcp_enabled and settings.database_backend == "mongodb" else None

app = FastAPI(title=settings.app_name, version="0.2.0", lifespan=lifespan)

@app.middleware("http")
async def publish_storefront_changes(request: Request, call_next):
    response = await call_next(request)
    if storefront_sync.affects_storefront(request.method, request.url.path, response.status_code):
        storefront_sync.publish()
    return response
app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_credentials=False, allow_methods=["GET"], allow_headers=["Content-Type"])
app.include_router(products.router, prefix="/api/v1")
app.include_router(inventory.router, prefix="/api/v1")
app.include_router(commerce.router, prefix="/api/v1")
app.include_router(experience.router, prefix="/api/v1")
app.include_router(enquiries.router, prefix="/api/v1")
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/media", StaticFiles(directory=UPLOAD_DIR), name="media")

@app.get("/health", tags=["Health"])
def health():
    return {**repository.health(), "release": os.getenv("APP_RELEASE", "local")}

app.include_router(families.router, prefix="/api/v1")

app.include_router(vendors.router, prefix="/api/v1")
app.include_router(operations.router, prefix="/api/v1")
app.include_router(api_clients_router.router, prefix="/api/v1")
app.include_router(media_upload_router.router, prefix="/api/v1")
app.include_router(product_guides_router.router, prefix="/api/v1")

# Partner agents: remote MCP at /mcp (and its /.well-known metadata). Mounted last so
# every API route above takes precedence.
if remote_mcp is not None:
    from app.routers import partner_oauth as partner_oauth_router  # imports the MCP SDK, so only when enabled
    app.include_router(partner_oauth_router.router)
    app.mount("/", remote_mcp)
