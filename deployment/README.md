# Complete workspace Docker setup

Each application owns its Dockerfile. These integration files are versioned here because the DM workspace itself is not a Git repository.

Use the checkout layout `DM/backend`, `DM/apps/storefront`, `DM/apps/warehouse`. From the DM root, copy this folder's `compose.yaml` to `DM/compose.yaml`, then follow [Docker and Azure](docker-azure.md). Keep the three existing private environment files locally; they are never committed.

Alternatively, from the DM root run:

```powershell
docker compose --project-directory . -f backend/deployment/compose.yaml build
docker compose --project-directory . -f backend/deployment/compose.yaml up -d
python backend/deployment/verify_docker.py
```

The verifier uses disposable containers and generated credentials, without reading local environment files. It requires built `:local` images and Docker access to `mongo:7.0`. The Azure guide's build commands run from the DM root. No Azure resources are deployed by these files.
