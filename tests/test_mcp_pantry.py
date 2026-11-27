"""Offline permission, schema and HTTP boundary tests for pantry MCP tools."""
import json
import unittest

import httpx
from mcp.server.mcpserver.exceptions import ToolError

from app.experience import default_homepage
from app.mcp_server import MCPSettings, create_server


READ_TOOLS = {
    "get_pantry_dashboard": "/dashboard",
    "search_pantry_customers": "/customers",
    "get_pantry_homepage": "/homepage",
    "get_pantry_delivery": "/delivery",
    "get_pantry_delivery_preset": "/delivery/preset",
    "get_pantry_media_config": "/media/config",
}
WRITE_TOOLS = {"update_pantry_homepage", "update_pantry_delivery"}


def make_server(handler, *, staff=True, writes=False):
    cfg = MCPSettings(_env_file=None, mcp_enable_staff=staff, mcp_enable_writes=writes,
                      warehouse_api_key="test-pantry-key")
    return create_server(cfg, transport=httpx.MockTransport(handler))


class PantryMCPTests(unittest.IsolatedAsyncioTestCase):
    async def test_discovery_gates_and_annotations(self):
        for staff, writes in ((False, False), (True, False), (True, True)):
            server = make_server(lambda r: httpx.Response(200, json={}), staff=staff, writes=writes)
            tools = {t.name: t for t in await server.list_tools()}
            for name in READ_TOOLS:
                self.assertEqual(name in tools, staff)
                if staff:
                    self.assertTrue(tools[name].annotations.read_only_hint)
            for name in WRITE_TOOLS:
                self.assertEqual(name in tools, writes)
                if writes:
                    self.assertTrue(tools[name].annotations.destructive_hint)
                    self.assertFalse(tools[name].annotations.read_only_hint)

    async def test_reads_use_staff_routes_and_preserve_pagination(self):
        seen = []

        def handler(request):
            seen.append(request)
            return httpx.Response(200, json={"items": [], "version": 7})

        server = make_server(handler)
        for name, suffix in READ_TOOLS.items():
            args = {"q": "Meena + 91", "page": 3} if name == "search_pantry_customers" else {}
            result = await server.call_tool(name, args)
            self.assertFalse(result.is_error)
            self.assertEqual(seen[-1].url.path, "/api/v1/warehouse" + suffix)
            self.assertEqual(seen[-1].method, "GET")
            self.assertEqual(seen[-1].headers["x-warehouse-key"], "test-pantry-key")
            if args:
                self.assertEqual(seen[-1].url.params["q"], args["q"])
                self.assertEqual(seen[-1].url.params["page"], "3")

    async def test_invalid_inputs_never_reach_api(self):
        seen = []
        server = make_server(lambda r: seen.append(r), writes=True)
        home = default_homepage()
        cases = [
            ("search_pantry_customers", {"page": 0}),
            ("search_pantry_customers", {"q": "x" * 121}),
            ("update_pantry_homepage", {"homepage": {**home, "version": 0}}),
            ("update_pantry_homepage", {"homepage": {**home, "interval_seconds": 1}}),
            ("update_pantry_homepage", {"homepage": {**home, "slides": []}}),
            ("update_pantry_homepage", {"homepage": {**home, "slides": [home["slides"][0]] * 2}}),
            ("update_pantry_homepage", {"homepage": {**home, "slides": [
                {**home["slides"][0], "href": "https://example.com"}]}}),
            ("update_pantry_homepage", {"homepage": {**home, "slides": [
                {**home["slides"][0], "enabled": False}]}}),
            ("update_pantry_delivery", {"delivery": {"version": 1, "enabled": True, "areas": []}}),
            ("update_pantry_delivery", {"delivery": {"version": 1, "areas": [
                {"pincode": "000000", "label": "Invalid area"}]}}),
            ("update_pantry_delivery", {"delivery": {"version": 1, "areas": [
                {"pincode": "641001", "label": "Town"}] * 2}}),
        ]
        for name, args in cases:
            with self.subTest(name=name, args=args), self.assertRaises(ToolError):
                await server.call_tool(name, args)
        self.assertEqual(seen, [])

    async def test_replacements_preserve_version_order_and_hidden_entries(self):
        seen = []

        def handler(request):
            seen.append(request)
            return httpx.Response(200, json=json.loads(request.content))

        server = make_server(handler, writes=True)
        home = {**default_homepage(), "version": 9, "banner_width": 1200,
                "banner_height": 400, "interval_seconds": 12}
        home["slides"] = list(reversed(home["slides"]))
        home["slides"][0]["enabled"] = False
        coverage = {"version": 5, "enabled": False, "areas": [
            {"pincode": "641001", "label": "Town", "enabled": True},
            {"pincode": "641002", "label": "Paused area", "enabled": False}]}
        for name, argument, body, path in (
            ("update_pantry_homepage", "homepage", home, "/homepage"),
            ("update_pantry_delivery", "delivery", coverage, "/delivery"),
        ):
            self.assertFalse((await server.call_tool(name, {argument: body})).is_error)
            self.assertEqual(seen[-1].method, "PUT")
            self.assertEqual(seen[-1].url.path, "/api/v1/warehouse" + path)
            self.assertEqual(json.loads(seen[-1].content), body)

    async def test_errors_and_timeouts_hide_backend_details(self):
        for status in (401, 409, 422, 503):
            server = make_server(lambda r: httpx.Response(status, json={"detail": "private contact data"}), writes=True)
            for name, args in (("get_pantry_dashboard", {}),
                               ("update_pantry_delivery", {"delivery": {"version": 1, "enabled": False, "areas": []}})):
                with self.assertRaises(ToolError) as error:
                    await server.call_tool(name, args)
                self.assertIn(str(status), str(error.exception))
                self.assertNotIn("private contact data", str(error.exception))

        def timeout(request):
            raise httpx.ReadTimeout("private diagnostic", request=request)

        with self.assertRaisesRegex(ToolError, "unreachable or timed out"):
            await make_server(timeout).call_tool("get_pantry_dashboard", {})
