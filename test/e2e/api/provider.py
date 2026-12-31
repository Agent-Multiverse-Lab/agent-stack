"""显式运行一次 OpenAI 兼容接口探针。常规 pytest 收集只使用本地回放。"""

import os
from urllib.parse import urlsplit

import httpx
import pytest
from httpx_sse import connect_sse

from test.e2e.api.sessions import SESSIONS, create_session, event, login, message


def _required(name):
    value = os.environ.get(name, "").strip()
    if not value:
        raise ValueError(f"缺少独立探针配置 {name}")
    return value


def _provider():
    url = _required("TEST_PROVIDER_BASE_URL")
    try:
        parts = urlsplit(url)
        local = parts.scheme == "http" and parts.hostname in {"localhost", "127.0.0.1", "::1"}
        valid = (
            (parts.scheme == "https" or local) and parts.hostname and parts.port != 0
            and parts.username is None and not parts.query and not parts.fragment
        )
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("TEST_PROVIDER_BASE_URL 需为无凭据的 HTTPS 地址，本机回放允许 HTTP")
    return {
        "provider_id": "probe", "name": "Provider probe", "protocol": "openai_compatible",
        "base_url": url, "is_enabled": True,
        "models": [{"model_id": _required("TEST_PROVIDER_MODEL"), "category": "chat"}],
        "api_key": _required("TEST_PROVIDER_API_KEY"),
    }


def _stream_text(owner, thread, run):
    with connect_sse(owner, "GET", run["stream_url"]) as source:
        source.response.raise_for_status()
        frames = list(source.iter_sse())
    assert frames and frames[0].event == "agent.session.turn.started"
    assert frames[-1].event == "agent.session.turn.completed" and frames[-1].json()["status"] == "completed"
    assert all(frame.json()["run_id"] == run["run_id"] and frame.json()["thread_id"] == thread for frame in frames)
    text = "".join(frame.json()["delta"] for frame in frames if frame.event == "agent.session.turn.output_text.delta")
    assert text.strip()
    return text


def test_provider_stream_matches_saved_turn(capfd, worker_stack):
    admin, worker = worker_stack
    try:
        provider = _provider()
    except ValueError as error:
        pytest.fail(str(error), pytrace=False)

    stage = "管理员配置供应商"
    try:
        admin.post("/api/models/providers", json=provider).raise_for_status()
        model = f"{provider['provider_id']}:{provider['models'][0]['model_id']}"
        stage = "普通用户提交消息"
        with httpx.Client(base_url=admin.base_url, timeout=180, trust_env=False) as owner:
            assert not login(owner)["is_admin"]
            thread = create_session(owner, config_snapshot={"model_spec": model})
            path = f"{SESSIONS}/{thread}"
            run = event(owner, thread, message("请只回复一句简短的问候，不使用工具。")).raise_for_status().json()
            stage = "Worker 流式回复"
            with worker:
                text = _stream_text(owner, thread, run)
            stage = "回读运行记录和会话"
            segment = owner.get(path + "/runs/" + run["run_id"]).raise_for_status().json()
            turn = owner.get(path + "/turns/" + run["turn_id"]).raise_for_status().json()
            detail = owner.get(path).raise_for_status().json()
            assert segment["model_spec"] == model
            assert segment["status"] == turn["status"] == "completed"
            assert segment["finished_at"] and turn["completed_at"]
            assert turn["result_run_id"] == run["run_id"] and turn["output"]["content"] == text
            assert detail["active_run"] is None
            assert [m["content"] for m in detail["messages"] if m["role"] == "assistant"] == [text]
    except Exception as error:
        pytest.fail(f"模型探针失败于{stage}（{type(error).__name__}）", pytrace=False)
    finally:
        # 供应商错误正文有时包含请求凭据，避免在 pytest 失败报告中附带子进程的输出。
        capfd.readouterr()
