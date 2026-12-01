# Docker and Azure deployment

The deployed Linux App Service configuration uses one shared B1 plan in Pune for all three apps. See [Azure App Service deployment](azure-appservice.md) for URLs, persistent uploads, runtime configuration and release instructions. The Container Apps section below remains an alternative deployment guide.

Each application has its own Dockerfile and build context, so its independent Git repository can be built without sibling checkouts. Images run as non-root users. Configuration is supplied at runtime; local `.env` files, uploads, databases, Git history and dependency folders are excluded from build contexts. The Next.js images contain the standalone server, static files and public assets. Local `npm run build` behavior is unchanged.

## Run all three locally

Start Docker Desktop with Linux containers. From the DM root:

```powershell
docker compose config --quiet
docker compose build
docker compose up -d
docker compose ps
```

This reads `backend/.env`, `apps/storefront/.env.local` and `apps/warehouse/.env.local`. Prepare them from their examples if missing. Keep the same `WAREHOUSE_API_KEY` in backend and warehouse. Use the existing MongoDB Atlas/replica-set URI; a standalone MongoDB server does not support the application's transactions. No seed runs automatically. **Starting this stack uses the database in your environment file**, so use a staging database deployment when testing against non-production data. The database name must remain `DharmicFoods`.

Stop existing development servers on ports 8000, 3000 and 3001 before starting Compose. It publishes only on loopback:

| Service | Local URL | Container port | Health endpoint |
| --- | --- | --- | --- |
| Storefront | http://localhost:3000 | 3000 | `/api/health` |
| Warehouse | http://localhost:3001 | 3001 | `/api/health` |
| Backend | http://localhost:8000 | 8000 | `/health` |

Compose overrides both frontends' `API_URL` with `http://backend:8000`. Browser requests still go through their own Next.js API routes. The backend health check verifies database connectivity; the frontend probes verify their server process. Compose waits for backend health before starting the frontends.

The images use production secure cookies. Use `localhost` for local browser testing, or put HTTPS in front of them; production and remote testing must use HTTPS. Do not disable secure cookies to make an HTTP deployment work. Never run `docker compose config` without `--quiet` in shared logs: its rendered configuration includes secrets.

```powershell
docker compose logs --tail 100
docker compose down
```

`down` retains the named `backend-storage` volume. Do not add `--volumes` if it contains uploads you need. Existing host uploads are **not** automatically copied into a new volume. Before switching from host execution with `MEDIA_STORAGE=local`, copy existing files once while the old backend is stopped:

```powershell
docker compose create backend
$backendContainer = docker compose ps --all --quiet backend
docker cp ./backend/storage/uploads/. "${backendContainer}:/app/storage/uploads/"
# Keep the non-root runtime user able to write newly uploaded files.
docker compose run --rm --no-deps --user root backend chown -R 10001:10001 /app/storage
```

Back up the host files first. Do not copy an active SQLite database; SQLite is an offline test adapter, not this production stack's database.

## Build each independent image

From the DM root (or use `docker build -t ... .` inside each repository):

```powershell
docker build -t dharmik-foods-backend:release ./backend
docker build -t dharmik-foods-storefront:release ./apps/storefront
docker build -t dharmik-foods-warehouse:release ./apps/warehouse
```

`PORT` can override the frontend listener at runtime; update the deployment's target port to match. The backend listens on 8000. No Maps, WhatsApp, database, staff or payment credentials are needed to build the images. Do not pass them as Docker build arguments.

## Azure Container Apps

After building the local images, run `python backend/deployment/verify_docker.py` from the DM root for an isolated container smoke test. It uses a disposable `mongo:7.0` replica set, randomly published loopback ports and generated test credentials. It reads no local environment files, sends no OTP/payment requests and removes its containers/network afterward. It requires the three `:local` images produced by `docker compose build` and Docker access to the Mongo image.

Deploy **three separate Container Apps in one environment**, using images in Azure Container Registry (ACR). Compose is for local orchestration; it is not the Azure deployment definition. Use HTTPS ingress for the two frontends and internal ingress for the backend. The storefront already proxies the public Razorpay webhook to the backend, so the backend does not need public ingress for it.

| App | Ingress | Target port | Runtime configuration |
| --- | --- | --- | --- |
| Backend | Internal | 8000 | Backend settings and secret references below |
| Storefront | External, HTTPS only | 3000 | `API_URL=https://<backend-internal-FQDN>`; optional business copy |
| Warehouse | External, HTTPS only | 3001 | Same `API_URL`; `WAREHOUSE_API_KEY` secret reference; `STOREFRONT_URL=https://<store-domain>` |

Start with one replica of each app (`minReplicas=1`, `maxReplicas=1`). Warehouse login rate limiting is currently process-local; add a shared limiter before increasing warehouse replicas. Size memory from staging measurements rather than assuming a production traffic limit.

### Build in ACR

These commands provision billable Azure resources when you run them. Choose your subscription, region and globally unique registry name first. They are documentation only; implementing Docker does not deploy anything.

```powershell
az login
$resourceGroup = "dharmik-foods-prod"
$azureRegion = "centralindia"
$registryName = "YOUR_UNIQUE_ACR_NAME"
$releaseTag = "release-001"
az group create --name $resourceGroup --location $azureRegion
az acr create --resource-group $resourceGroup --name $registryName --sku Basic --admin-enabled false
az acr build --registry $registryName --image "dharmik/backend:$releaseTag" ./backend
az acr build --registry $registryName --image "dharmik/storefront:$releaseTag" ./apps/storefront
az acr build --registry $registryName --image "dharmik/warehouse:$releaseTag" ./apps/warehouse
```

Use unique release tags and record the resulting digests for rollback. ACR can build these Dockerfiles remotely without a local Docker engine. Configure a user-assigned managed identity with `AcrPull` on the registry for Container Apps image pulls; keep the registry admin account disabled. In an ACR configured with ABAC repository permissions, use the corresponding repository reader role instead. Ensure ACR ARM-audience authentication is allowed for managed-identity image pulls.

In Azure Portal, create one Container Apps environment, then create the backend followed by the two frontends using the three image tags above. Assign the image-pull identity, set ingress/ports from the table, add runtime variables/secrets before starting each revision, and keep insecure ingress disabled. Copy the backend's **internal HTTPS FQDN** into both frontends' `API_URL`; do not use the Compose hostname or localhost in Azure.

### Secrets and external services

Add these privately as Container Apps secrets (or Key Vault references), then bind each environment variable to its secret. Only put the warehouse key on backend and warehouse. Never put it on the storefront or use `NEXT_PUBLIC_` for credentials.

| Backend environment variable | Configuration |
| --- | --- |
| `DATABASE_BACKEND`, `DATABASE_NAME` | `mongodb`, `DharmicFoods` |
| `MONGODB_URI` | Secret; MongoDB Atlas or a compatible replica set supporting transactions |
| `WAREHOUSE_API_KEY` | Secret; same value as warehouse |
| `CORS_ORIGINS` | JSON array of the actual HTTPS storefront and warehouse origins |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | OAuth app ID and secret |
| `GOOGLE_REDIRECT_URI` | `https://<store-domain>/api/auth/google/callback`; register exactly in Google |
| `GOOGLE_MAPS_API_KEY` | Secret; backend Places/Geocoding key with correct API restrictions |
| `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_OTP_SECRET` | Secrets |
| `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_OTP_TEMPLATE`, `WHATSAPP_TEMPLATE_LANGUAGE`, `WHATSAPP_GRAPH_VERSION` | Confirmed Meta configuration from backend `.env.example` |
| `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, `RAZORPAY_WEBHOOK_SECRET` | Matching gateway mode; secret and webhook secret stored privately |
| `MEDIA_STORAGE` | `azure` |
| `AZURE_STORAGE_CONNECTION_STRING` | Secret; current backend Blob adapter uses this credential |
| `AZURE_MEDIA_CONTAINER` | Provisioned media container name |
| `AZURE_MEDIA_PUBLIC_BASE_URL` | Public HTTPS image delivery URL including the container; no SAS secrets |

Configure Razorpay's webhook to `https://<store-domain>/api/payments/razorpay/webhook` with the matching signing secret. Configure MongoDB network access for Azure's actual egress addresses/private network. Do not broaden access to the whole internet just to complete deployment. Configure Bquile's website allowlist for the real store domain.

Container Apps' local filesystem is ephemeral. The local Compose volume is **not** transferred to Azure. Use the existing Azure Blob upload adapter and migrate existing `/media/` uploads before release. Old MongoDB image URLs starting `/media/` continue to use backend local storage even after switching `MEDIA_STORAGE`; either migrate those references to validated Blob URLs or mount persistent Azure Files at `/app/storage` until migration is complete. Keep existing campaign paths under `/campaigns/` as-is: those are image assets bundled with both frontend images. Verify Blob images are publicly deliverable without exposing the connection string.

### Health, release and rollback

Azure does not use a Dockerfile `HEALTHCHECK` as its deployment probe configuration. Set Container Apps probes explicitly:

- Frontends: HTTP startup/readiness/liveness on `/api/health`, port 3000 or 3001.
- Backend: TCP startup/liveness on 8000; HTTP readiness on `/health`, port 8000. A database outage should remove readiness, rather than repeatedly restarting the process. Allow up to 120 seconds for initial database/index startup and use at least a 15-second backend readiness timeout.

Use single revision mode for the first deployment. For later releases, deploy a new image tag/revision, wait for readiness, and verify storefront catalog, add/remove cart, delivery lookup, WhatsApp OTP, staff login, uploads, enquiries and an end-to-end Razorpay **test-mode** payment/webhook before enabling live payments. Test signed-in flows over HTTPS, not only probe URLs. Keep the previous working revision/image digest for rollback. When secrets change, restart the revision or deploy a new revision; updating an Azure secret alone does not refresh an existing process.

References: [ACR remote builds](https://learn.microsoft.com/en-us/azure/container-registry/container-registry-quickstart-task-cli), [managed identity image pulls](https://learn.microsoft.com/en-us/azure/container-apps/managed-identity-image-pull), [ingress](https://learn.microsoft.com/en-us/azure/container-apps/ingress-how-to), [secrets](https://learn.microsoft.com/en-us/azure/container-apps/manage-secrets), [health probes](https://learn.microsoft.com/en-us/azure/container-apps/health-probes), [storage lifecycle](https://learn.microsoft.com/en-us/azure/container-apps/storage-mounts?pivots=azure-portal).
