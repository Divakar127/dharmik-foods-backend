# Backend container

For the complete workspace Compose configuration and Azure guide, see [deployment/README.md](deployment/README.md).

From this repository:

```powershell
docker build -t dharmik-foods-backend:release .
docker run --rm -p 127.0.0.1:8000:8000 --env-file .env --mount source=dharmik-backend-storage,target=/app/storage dharmik-foods-backend:release
```

Uses Python 3.12 and runs Uvicorn on `0.0.0.0:8000`, without auto-reload, as non-root UID/GID 10001. Configuration is runtime-only; `.env`, uploads, databases, local environments and tests are excluded from the image. The optional stdio MCP adapter is not hosted as an HTTP service by this image.

Set `DATABASE_BACKEND=mongodb`, `DATABASE_NAME=DharmicFoods` and a private `MONGODB_URI` for a transaction-capable replica set/Atlas deployment. Keep `WAREHOUSE_API_KEY` identical to the warehouse's runtime key. The container does not seed data. `/health` checks database connectivity.

The named Docker volume preserves local uploads across container recreation but does not import existing host uploads. Migrate them before switching, retaining ownership UID/GID 10001. Do not delete the volume if it contains required files.

For Azure Container Apps, use internal HTTPS ingress with target port 8000. Configure TCP startup/liveness probes and HTTP readiness `/health` separately; allow up to 120 seconds for initial startup and a 15-second readiness timeout. Set runtime environment variables from `.env.example`, with secret references for MongoDB, staff key, WhatsApp, Maps, Google, Razorpay and Azure Storage credentials. Configure `CORS_ORIGINS` and Google OAuth redirect for the actual HTTPS domains.

Use `MEDIA_STORAGE=azure` and the existing Azure Blob settings for new uploads; Container Apps local storage is ephemeral. Existing `/media/` uploads and stored image references need migration or a persistent Azure Files mount at `/app/storage`. Never bake storage credentials or uploaded files into the image. The public storefront can forward Razorpay webhooks through `/api/payments/razorpay/webhook`, keeping backend ingress internal.
