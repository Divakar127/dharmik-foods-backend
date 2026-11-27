"""Staff-only MCP tools for the warehouse pantry's existing API routes."""
from typing import Annotated

from mcp.types import ToolAnnotations
from pydantic import Field

from app.delivery import DeliverySettings
from app.experience import Homepage


def register_pantry_tools(server, api, *, enable_writes: bool):
    read = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True)
    replace = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False)

    @server.tool(annotations=read)
    async def get_pantry_dashboard() -> dict:
        """Read seven-day pantry metrics in IST. Prepared bills are distinct from paid revenue."""
        return await api.request("GET", "/api/v1/warehouse/dashboard", staff=True)

    @server.tool(annotations=read)
    async def search_pantry_customers(
        q: Annotated[str, Field(max_length=120)] = "",
        page: Annotated[int, Field(ge=1)] = 1,
    ) -> dict:
        """Find customers by name, email or phone; returns 20 per page. Contains private staff-only contact data."""
        return await api.request("GET", "/api/v1/warehouse/customers", staff=True,
                                 params={"q": q, "page": page})

    @server.tool(annotations=read)
    async def get_pantry_homepage() -> dict:
        """Read all banner slides, including hidden slides, dimensions, rotation interval and current version."""
        return await api.request("GET", "/api/v1/warehouse/homepage", staff=True)

    @server.tool(annotations=read)
    async def get_pantry_delivery() -> dict:
        """Read delivery status, enabled/disabled PIN code areas and current version."""
        return await api.request("GET", "/api/v1/warehouse/delivery", staff=True)

    @server.tool(annotations=read)
    async def get_pantry_delivery_preset() -> dict:
        """Read the Coimbatore delivery preset for review. Does not apply it or replace existing coverage."""
        return await api.request("GET", "/api/v1/warehouse/delivery/preset", staff=True)

    @server.tool(annotations=read)
    async def get_pantry_media_config() -> dict:
        """Read image upload storage type, byte limit and configuration status. No credentials are returned."""
        return await api.request("GET", "/api/v1/warehouse/media/config", staff=True)

    if enable_writes:
        @server.tool(annotations=replace)
        async def update_pantry_homepage(homepage: Homepage) -> dict:
            """Replace homepage settings using the current version from get_pantry_homepage.

            Send the complete slide list in the desired order, including hidden slides to keep.
            Preserve dimensions and interval unless changing them. Use existing uploaded image URLs
            or valid HTTPS image URLs. At least one slide must stay enabled. On HTTP 409, reload
            and review concurrent edits before retrying. Confirm the intended changes before calling.
            """
            return await api.request("PUT", "/api/v1/warehouse/homepage", staff=True,
                                     body=homepage.model_dump(mode="json"))

        @server.tool(annotations=replace)
        async def update_pantry_delivery(delivery: DeliverySettings) -> dict:
            """Replace delivery settings using the current version from get_pantry_delivery.

            Send all areas to keep, including disabled areas. Removing an area removes its coverage.
            Setting enabled=false pauses delivery globally. Enabling requires an enabled area.
            Reading the preset never applies it automatically. On HTTP 409, reload and review
            concurrent edits before retrying. Confirm the intended changes before calling.
            """
            return await api.request("PUT", "/api/v1/warehouse/delivery", staff=True,
                                     body=delivery.model_dump(mode="json"))
