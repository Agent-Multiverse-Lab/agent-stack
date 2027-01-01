import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel, Field

from backend.api.dependencies.auth import get_current_user
from backend.api.router.extensions.tools import router
from backend.infrastructure.database import get_db
from backend.services.extension_service.tools import service
from backend.services.extension_service.tools.repository import ToolMetadata


class ToolCatalogTest(unittest.TestCase):
    def setUp(self):
        self.app = FastAPI()
        self.app.include_router(router, prefix="/api")
        self.app.dependency_overrides[get_db] = lambda: object()
        self.app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(uid="member", is_admin=False)
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)

    def test_catalog_and_options_require_login(self):
        self.app.dependency_overrides.pop(get_current_user)
        for path in ("/api/system/tools", "/api/system/tools/options"):
            self.assertEqual(self.client.get(path).status_code, 401)

    def test_member_can_inspect_registered_tools_and_filter_by_category(self):
        catalog = self.client.get("/api/system/tools").json()["data"]
        tools = {item["slug"]: item for item in catalog}
        self.assertEqual(tools["calculator"]["category"], "builtin")
        self.assertEqual(tools["list_agents"]["category"], "collaboration")
        self.assertIn("TAVILY_API_KEY", tools["web_search"]["config_guide"])
        self.assertIn("搜索", tools["web_search"]["tags"])
        args = {arg["name"]: arg for arg in tools["knowledge_search"]["args"]}
        self.assertNotIn("runtime", args)
        self.assertTrue(args["query"]["required"])
        self.assertFalse(args["kb_id"]["required"])
        self.assertIn("integer", args["limit"]["type"])

        filtered = self.client.get("/api/system/tools?category=knowledge").json()["data"]
        self.assertEqual(filtered, [tool for tool in catalog if tool["category"] == "knowledge"])
        self.assertIn(tools["web_search"], filtered)
        self.assertEqual(self.client.get("/api/system/tools?category=unknown").json()["data"], [])

    def test_runtime_metadata_and_schema_defaults_stay_private(self):
        class Input(BaseModel):
            query: str = Field(default="private-default", description="Search term")

        tool = SimpleNamespace(
            name="lookup",
            description="Look up a record",
            tool_call_schema=Input,
            metadata={"name": "private-name", "headers": {"Authorization": "private-token"}},
        )
        with (
            patch.object(service, "get_registered_tools", return_value=[tool]),
            patch.object(service, "get_tool_metadata", return_value=ToolMetadata()),
        ):
            response = self.client.get("/api/system/tools")
            options = self.client.get("/api/system/tools/options")

        self.assertNotIn("private-", response.text)
        (item,) = response.json()["data"]
        self.assertEqual(item["metadata"], {})
        self.assertEqual(item["category"], "builtin")
        self.assertEqual(item["name"], "lookup")
        self.assertEqual(item["args"], [{"name": "query", "type": "string", "description": "Search term", "required": False}])
        self.assertEqual(options.json()["data"], [{"label": "lookup", "value": "lookup"}])
