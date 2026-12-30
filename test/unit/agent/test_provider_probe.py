"""探针只读取独立变量，配置检查不访问网络。"""

import pytest

from test.e2e.api.provider import _provider


@pytest.fixture(autouse=True)
def probe_env(monkeypatch):
    monkeypatch.setenv("TEST_PROVIDER_BASE_URL", "https://probe.example.com/v1")
    monkeypatch.setenv("TEST_PROVIDER_MODEL", "probe-chat")
    monkeypatch.setenv("TEST_PROVIDER_API_KEY", "probe-only")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://default.example.com/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "default-only")
    monkeypatch.setenv("DEFAULT_CHAT_MODEL", "default:chat")


def test_independent_probe_settings():
    config = _provider()
    assert config["base_url"] == "https://probe.example.com/v1"
    assert config["api_key"] == "probe-only"
    assert config["models"] == [{"model_id": "probe-chat", "category": "chat"}]


@pytest.mark.parametrize("name", ["TEST_PROVIDER_BASE_URL", "TEST_PROVIDER_MODEL", "TEST_PROVIDER_API_KEY"])
def test_required_settings_cannot_fall_back_to_application_defaults(monkeypatch, name):
    monkeypatch.delenv(name)
    with pytest.raises(ValueError, match=name):
        _provider()
    monkeypatch.setenv(name, "  ")
    with pytest.raises(ValueError, match=name):
        _provider()


@pytest.mark.parametrize("url", [
    "http://probe.example.com/v1",
    "https://user:embedded@probe.example.com/v1",
    "https://probe.example.com/v1?api_key=embedded",
    "https://probe.example.com:embedded/v1",
])
def test_invalid_endpoint_is_not_echoed(monkeypatch, url):
    monkeypatch.setenv("TEST_PROVIDER_BASE_URL", url)
    with pytest.raises(ValueError, match="TEST_PROVIDER_BASE_URL") as error:
        _provider()
    assert "embedded" not in str(error.value) and url not in str(error.value)


def test_explicit_local_replay_is_allowed(monkeypatch):
    monkeypatch.setenv("TEST_PROVIDER_BASE_URL", "http://127.0.0.1:43210/v1")
    assert _provider()["base_url"] == "http://127.0.0.1:43210/v1"
