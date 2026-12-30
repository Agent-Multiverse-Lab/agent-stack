"""隔离配置，直接验证身份服务的凭据绑定和管理员判定。"""

import pytest

from backend.configs import config
from backend.infrastructure.database import User
from backend.services.identity_service.auth import create_access_token, decode_access_token, is_admin_user, token_matches_user


@pytest.fixture
def account(monkeypatch):
    monkeypatch.setattr(config, "jwt_secret", "unit-test-only-secret")
    monkeypatch.setattr(config, "jwt_expire_minutes", 10)
    return User(id=11, uid="u-11", email="owner@example.org", password_hash="stored-password-version")


def test_password_change_invalidates_previously_issued_token(account):
    token = create_access_token(account.id, account.uid, account.email, password_hash=account.password_hash)
    payload = decode_access_token(token)
    assert token_matches_user(payload, account)
    assert account.password_hash not in payload.values()

    account.password_hash = "new-password-version"
    assert not token_matches_user(payload, account)


@pytest.mark.parametrize("changed", [{"sub": "12"}, {"uid": "u-12"}, {"pwdv": None}, {"pwdv": 1}, {"pwdv": "旧版"}])
def test_incomplete_or_mismatched_claims_are_not_a_session(account, changed):
    token = create_access_token(account.id, account.uid, account.email, password_hash=account.password_hash)
    claims = decode_access_token(token)
    assert not token_matches_user({**claims, **changed}, account)


@pytest.mark.parametrize(("email", "expected"), [("OWNER@example.org", True), ("team@example.org", True), ("co-owner@example.org", False), ("owner@example.org.cn", False), ("", False)])
def test_admin_allowlist_compares_whole_addresses(account, monkeypatch, email, expected):
    monkeypatch.setattr(config, "admin_emails", "  owner@EXAMPLE.ORG , ,team@example.org,")
    account.email = email
    assert is_admin_user(account) is expected
