"""知识库共享配置必须先通过范围校验，写入者仅自动获得读取范围。"""

import pytest

from backend.infrastructure.database.models import KnowledgeBase
from backend.services.knowledge_service.access import Principal, normalize_share_config, permission


def test_department_membership_is_canonical_and_does_not_expand_management():
    actor = Principal("editor", "admin", 3)
    raw = {
        "version": 2,
        "read_scope": {"access_level": "department", "department_ids": ["8", 4, 8]},
        "manage_scope": {"access_level": "department", "department_ids": ["4"]},
    }

    share = normalize_share_config(raw, actor)
    base = KnowledgeBase(uid="owner", settings={"_share": share, "_managed": True})

    assert share["read_scope"]["department_ids"] == [3, 4, 8]
    assert share["manage_scope"]["department_ids"] == [4]
    assert raw["read_scope"]["department_ids"] == ["8", 4, 8]
    assert permission(actor, base) == "read"
    assert permission(Principal("peer", "admin", 4), base) == "manage"
    assert permission(Principal("peer", "user", 4), base) == "read"
    assert permission(Principal("peer", "admin", None), base) is None


@pytest.mark.parametrize(
    ("read", "manage"),
    [
        ({"access_level": "user", "user_uids": ["u"]}, {"access_level": "user", "user_uids": ["u", "extra"]}),
        ({"access_level": "department", "department_ids": [2]}, {"access_level": "department", "department_ids": [3]}),
        ({"access_level": "department", "department_ids": [2]}, {"access_level": "user", "user_uids": ["u"]}),
        ({"access_level": "user", "user_uids": ["u"]}, {"access_level": "global"}),
    ],
)
def test_manage_scope_must_already_be_contained_before_adding_editor(read, manage):
    config = {"version": 2, "read_scope": read, "manage_scope": manage}
    with pytest.raises(ValueError, match="管理范围必须包含在读取范围内"):
        normalize_share_config(config, Principal("extra", "admin", 3))
    base = KnowledgeBase(uid="owner", settings={"_share": config})
    assert permission(Principal("u", "admin", 2), base) is None


def test_demoted_owner_retains_personal_control_but_needs_explicit_managed_access():
    owner = Principal("u", "user", None)
    base = KnowledgeBase(uid="u", settings={})
    assert permission(owner, base) == "manage"

    base.settings = {"_managed": True}
    assert permission(owner, base) is None
    base.settings["_share"] = {"version": 2, "read_scope": {"access_level": "user", "user_uids": [" u "]}}
    assert permission(owner, base) == "read"
