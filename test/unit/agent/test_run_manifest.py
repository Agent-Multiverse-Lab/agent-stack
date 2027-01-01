"""运行清单的稳定性和配置快照边界。"""

import json
from types import SimpleNamespace

import pytest

from backend.services.agent_service.buildin.leader.context import LeaderAgentContext
from backend.services.agent_service.execution.input_config import input_snapshot, pop_config_snapshot, read_config_snapshot, session_config
from backend.services.agent_service.execution.manifest import build_manifest, fingerprint
from backend.services.extension_service.skills.runtime import SkillRuntime


def test_session_freezes_schema_and_input_owns_selection():
    agent = SimpleNamespace(backend_id="LeaderAgent", agent_config={"mcps": ["docs"]})
    session = SimpleNamespace(config_snapshot=session_config(agent))
    agent.agent_config["mcps"].append("new")
    selection = {"skills": [], "preload_skills": [], "tool_approval_mode": "always_trust"}
    snapshot = input_snapshot(session.config_snapshot, "provider:chosen", selection)
    session.config_snapshot["mcps"].clear()
    selection["skills"].append("later")
    assert snapshot["mcps"] == ["docs"]
    assert snapshot["image_model"] == LeaderAgentContext().image_model
    assert snapshot["skills"] == []
    assert snapshot["tool_approval_mode"] == "always_trust"
    assert not {"uid", "worker_id", "run_id", "thread_id", "request_id", "workdir_path"} & snapshot.keys()
    assert snapshot["backend_id"] == "LeaderAgent"
    metadata = {"config_snapshot": snapshot, "request_id": "current"}
    options = pop_config_snapshot(metadata)
    assert options == snapshot
    assert metadata == {"request_id": "current"}
    options["skills"].append("later")
    assert snapshot["skills"] == []


def test_only_nested_snapshots_supply_runtime_configuration():
    metadata = {"model_spec": "provider:other", "skills": [], "tool_approval_mode": "always_trust"}
    assert read_config_snapshot(metadata) == {}
    for invalid in (metadata, {"config_snapshot": {}}, {"config_snapshot": []}):
        with pytest.raises(ValueError, match="运行配置快照"):
            pop_config_snapshot(invalid)


def test_manifest_tracks_resolved_resources_without_body_or_runtime_identity(monkeypatch):
    monkeypatch.setenv("AGENT_STACK_CODE_REVISION", "commit-a")
    context = LeaderAgentContext(provider_id="provider", model="model", system_prompt="secret prompt")
    context.skill_runtime = SkillRuntime("/private/root")
    tools = [
        SimpleNamespace(name="docs_search", metadata={"mcp_server": "docs", "token": "private token"}),
        SimpleNamespace(name="calculate"),
    ]

    def prepare():
        return build_manifest(
            run_type="chat", agent_slug="leader", backend_id="LeaderAgent", context=context, tools=tools,
            mcp_names={"docs_search"}, skills=None, preload_skills=[], model_retry_times=3,
        )

    manifest = prepare()
    assert manifest["resources"] == {
        "tools": ["calculate", "docs_search"], "mcps": ["docs"], "mcp_tools": ["docs_search"], "skills": [],
    }
    assert manifest["limits"]["model_retry_times"] == 3
    assert manifest["code_revision"] == "commit-a"
    assert not any(secret in json.dumps(manifest) for secret in ("secret prompt", "private token", "/private/root"))
    original = fingerprint(manifest)
    assert len(original) == 64
    assert fingerprint(dict(reversed(list(manifest.items())))) == original
    context.worker_id = "another-worker"
    context.run_id = "another-run"
    tools.reverse()
    assert fingerprint(prepare()) == original
    context.skill_runtime = SkillRuntime("/private/root", gated_tools=frozenset({"calculate"}))
    assert fingerprint(prepare()) != original
    context.skill_runtime = SkillRuntime("/private/root")
    tools[1].metadata["mcp_server"] = "other"
    assert fingerprint(prepare()) != original
    tools[1].metadata["mcp_server"] = "docs"
    context.model = "replacement"
    assert fingerprint(prepare()) != original
