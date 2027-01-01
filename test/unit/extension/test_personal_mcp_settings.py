"""个人 MCP 按登记地址公开可用能力，凭据与变量不能占用同一个请求头。"""

import pytest
from pydantic import ValidationError

from backend.configs import config
from backend.services.extension_service.mcp.personal import Settings, approved_endpoints, endpoint_policy

ENDPOINT = "https://docs.example.org/mcp"


@pytest.fixture
def policy(monkeypatch):
    policy = {
        "sse_post_url": "https://docs.example.org/messages",
        "client_id": "app",
        "authorize_url": "https://id.example.org/authorize",
        "token_url": "https://id.example.org/token",
        "app_origin": "https://app.example.org",
    }
    monkeypatch.setattr(config, "mcp_personal_endpoints", {ENDPOINT: policy, "http://local.invalid/mcp": {}})
    return policy


def test_oauth_is_offered_for_streamable_http_only(policy):
    assert approved_endpoints() == {ENDPOINT: ["streamable_http", "sse", "oauth"]}
    with pytest.raises(ValueError):
        endpoint_policy(ENDPOINT, "sse", "oauth")
    with pytest.raises(ValueError):
        endpoint_policy("https://docs.example.org/other", "streamable_http", "none")


@pytest.mark.parametrize(
    ("field", "value", "features"),
    [
        ("sse_post_url", "https://other.example.org/messages", ["streamable_http", "oauth"]),
        ("app_origin", "https://app.example.org/tenant", ["streamable_http", "sse"]),
        ("token_url", "https://id.example.org/token?q=1", ["streamable_http", "sse"]),
        ("client_id", "", ["streamable_http", "sse"]),
    ],
)
def test_broken_feature_does_not_hide_independent_transports(policy, field, value, features):
    policy[field] = value
    assert approved_endpoints() == {ENDPOINT: features}


@pytest.mark.parametrize(
    "overrides",
    [
        {"auth_mode": "api_key"},
        {"auth_mode": "bearer", "api_key_header": "X-Key"},
        {"auth_mode": "api_key", "api_key_header": "X-Key", "variables": {"TOKEN": "x-key"}},
        {"variables": {"FIRST": "X-Id", "SECOND": "x-ID"}},
        {"variables": {"TENANT": "X-Forwarded-Host"}},
    ],
)
def test_header_bindings_reject_conflicts_and_reserved_names(overrides):
    with pytest.raises(ValidationError):
        Settings(name="Docs", url=ENDPOINT, **overrides)


def test_custom_header_and_independent_variable_can_coexist():
    settings = Settings(name="Docs", url=ENDPOINT, auth_mode="api_key", api_key_header="X-Key", variables={"TENANT": "X-Tenant"})
    assert settings.binding() == (ENDPOINT, "streamable_http", "api_key", "X-Key")
    assert settings.variables == {"TENANT": "X-Tenant"}
