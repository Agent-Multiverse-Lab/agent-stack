"""个人库分类与共享目录的字段隔离。"""

from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from backend.api.dependencies.knowledge import require_admin
from backend.api.router.knowledge import bases, management
from backend.services.knowledge_service.access import Principal


class CatalogTests(IsolatedAsyncioTestCase):
    async def test_owner_list_marks_managed_bases_without_exposing_settings(self):
        common = dict(name="docs", description="", status="active")
        rows = [
            SimpleNamespace(kb_id="personal", settings={}, **common),
            SimpleNamespace(kb_id="managed", settings={"_managed": True, "_connection": "secret"}, **common),
        ]
        user = SimpleNamespace(uid="u")
        with patch.object(bases.knowledge_service, "list_knowledge_bases", AsyncMock(return_value=rows)) as listing:
            result = await bases.list_knowledge_bases(user, None)
        listing.assert_awaited_once_with(None, uid="u")
        assert [(row.kb_id, row.is_managed) for row in result] == [("personal", False), ("managed", True)]
        assert all(row.settings == {} for row in result)

    async def test_member_catalog_never_grants_management_from_system_role(self):
        user = SimpleNamespace(uid="u", is_admin=True)
        with patch("backend.api.dependencies.knowledge.principal", AsyncMock(return_value=Principal("u", "user", None))):
            with self.assertRaises(HTTPException) as denied:
                await require_admin(user, None)
            assert denied.exception.status_code == 403
        row = {"kb_id": "shared", "name": "Docs", "share_config": {"version": 2}, "can_manage": True, "stats": {}}
        with patch.object(management.catalog, "accessible", AsyncMock(return_value=[row])):
            result = await management.accessible(user, None)
        assert result == {"knowledge_bases": [{"kb_id": "shared", "name": "Docs"}]}
