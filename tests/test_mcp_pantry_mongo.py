"""Pantry MCP integration through the real API, using disposable QA Mongo collections."""
import json
import unittest
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient
from mcp.server.mcpserver.exceptions import ToolError

from app.mcp_server import MCPSettings, create_server


def payload(result):
    return json.loads(result.content[0].text)


class PantryMCPMongoTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        from app.core.config import settings
        from app import mongo_repository as db
        from app.main import app
        cls.settings, cls.db, cls.app = settings, db, app
        cls.old_prefix = settings.mongo_collection_prefix
        cls.prefix = "qa_" + uuid4().hex[:12] + "_"
        settings.mongo_collection_prefix = cls.prefix
        cls.addClassCleanup(cls.cleanup)
        cls.context = TestClient(app)
        cls.context.__enter__()
        cls.addClassCleanup(cls.context.__exit__, None, None, None)

    @classmethod
    def cleanup(cls):
        try:
            for name in cls.db.database().list_collection_names():
                if name.startswith(cls.prefix):
                    cls.db.database().drop_collection(name)
        finally:
            cls.settings.mongo_collection_prefix = cls.old_prefix
            cls.db.close()

    async def test_pantry_reads_replacements_and_conflicts(self):
        cfg = MCPSettings(_env_file=None, warehouse_api_key=self.settings.warehouse_api_key,
                          mcp_enable_staff=True, mcp_enable_writes=True)
        server = create_server(cfg, transport=httpx.ASGITransport(app=self.app))
        dashboard = payload(await server.call_tool("get_pantry_dashboard", {}))
        self.assertEqual(dashboard["timezone"], "Asia/Kolkata")
        self.assertEqual(len(dashboard["daily"]), 7)
        self.assertEqual(payload(await server.call_tool("search_pantry_customers", {"page": 2}))["page"], 2)
        self.assertTrue(payload(await server.call_tool("get_pantry_delivery_preset", {}))["areas"])
        self.assertIn("max_bytes", payload(await server.call_tool("get_pantry_media_config", {})))

        home = payload(await server.call_tool("get_pantry_homepage", {}))
        home["slides"].reverse()
        home["slides"][0]["enabled"] = False
        home["interval_seconds"] = 13
        updated = payload(await server.call_tool("update_pantry_homepage", {"homepage": home}))
        self.assertEqual(updated["version"], home["version"] + 1)
        self.assertEqual(updated["slides"], home["slides"])
        with self.assertRaisesRegex(ToolError, "409"):
            await server.call_tool("update_pantry_homepage", {"homepage": home})
        self.assertEqual(payload(await server.call_tool("get_pantry_homepage", {})), updated)

        delivery = payload(await server.call_tool("get_pantry_delivery", {}))
        delivery.update(enabled=True, areas=[
            {"pincode": "641001", "label": "Test town", "enabled": True},
            {"pincode": "641002", "label": "Paused area", "enabled": False}])
        updated = payload(await server.call_tool("update_pantry_delivery", {"delivery": delivery}))
        self.assertEqual(updated["version"], delivery["version"] + 1)
        self.assertTrue(payload(await server.call_tool("check_delivery", {"pincode": "641001"}))["available"])
        self.assertFalse(payload(await server.call_tool("check_delivery", {"pincode": "641002"}))["available"])
        with self.assertRaisesRegex(ToolError, "409"):
            await server.call_tool("update_pantry_delivery", {"delivery": delivery})
        updated["enabled"] = False
        await server.call_tool("update_pantry_delivery", {"delivery": updated})
        self.assertFalse(payload(await server.call_tool("check_delivery", {"pincode": "641001"}))["available"])

        bad = create_server(MCPSettings(_env_file=None, warehouse_api_key="invalid-staff-key",
                                       mcp_enable_staff=True, mcp_enable_writes=True),
                            transport=httpx.ASGITransport(app=self.app))
        for name, args in (("get_pantry_dashboard", {}),
                           ("search_pantry_customers", {}),
                           ("update_pantry_homepage", {"homepage": home}),
                           ("update_pantry_delivery", {"delivery": delivery})):
            with self.assertRaisesRegex(ToolError, "401"):
                await bad.call_tool(name, args)
