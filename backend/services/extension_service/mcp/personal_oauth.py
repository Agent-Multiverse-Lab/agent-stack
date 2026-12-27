"""仅使用部署预注册的公共客户端和固定回跳地址，授权码由当前登录用户提交。"""

import asyncio
import base64
import hashlib
import json
import secrets
import time
from urllib.parse import urlencode
from uuid import uuid4

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from backend.services.knowledge_service.url_fetcher import SSRFGuardTransport

from .models import PersonalMcp
from .personal import (
    ConnectionFailed,
    NeedAuthorization,
    PersonalView,
    endpoint_policy,
    header_value,
    read_secrets,
    reset,
    store_secrets,
    view,
)
from .personal_repository import require_owned


def _client(row: PersonalMcp) -> dict[str, str]:
    if row.settings["auth_mode"] != "oauth":
        raise ValueError
    return endpoint_policy(row.settings["url"], row.settings["transport"], "oauth")


def _binding(client: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps(client, sort_keys=True).encode()).hexdigest()


def _redirect(client: dict[str, str]) -> str:
    return client["app_origin"].rstrip("/") + "/agent?tab=mcp&personal=1"


async def begin(db: AsyncSession, uid: str, slug: str, revision: str) -> dict[str, str]:
    row = await require_owned(db, uid, slug, revision)
    client = _client(row)
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    row.revision = uuid4().hex
    data = read_secrets(row)
    data["attempt"] = {
        "revision": row.revision, "state": state, "verifier": verifier,
        "client": _binding(client), "until": time.time() + 300,
    }
    store_secrets(row, data)
    await db.flush()
    params = {
        "response_type": "code", "client_id": client["client_id"], "redirect_uri": _redirect(client),
        "resource": row.settings["url"], "state": state, "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    if client.get("scope"):
        params["scope"] = client["scope"]
    return {"authorization_url": client["authorize_url"] + "?" + urlencode(params), "revision": row.revision}


async def _exchange(row: PersonalMcp, data: dict, grant: dict[str, str]) -> None:
    client = _client(row)
    payload = {"client_id": client["client_id"], "resource": row.settings["url"], **grant}
    try:
        async with asyncio.timeout(10), httpx.AsyncClient(
            transport=SSRFGuardTransport(trust_env=False), trust_env=False, follow_redirects=False,
        ) as http:
            async with http.stream("POST", client["token_url"], data=payload) as response:
                if response.status_code in (400, 401, 403):
                    raise NeedAuthorization
                response.raise_for_status()
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > 65536:
                        raise ConnectionFailed
        result = json.loads(body)
        if result["token_type"].lower() != "bearer":
            raise ConnectionFailed
        data["token"] = header_value(result["access_token"])
        data["client"] = _binding(client)
        ttl = int(result["expires_in"]) if "expires_in" in result else None
        if ttl is not None and ttl <= 0:
            raise NeedAuthorization
        data["expires"] = time.time() + ttl if ttl is not None else None
        if "refresh_token" in result:
            data["refresh"] = header_value(result["refresh_token"])
    except NeedAuthorization:
        raise
    except Exception:
        raise ConnectionFailed from None


async def complete(
    db: AsyncSession, uid: str, slug: str, revision: str, state: str, code: str,
) -> PersonalView:
    row = await require_owned(db, uid, slug, revision)
    client = _client(row)
    old = read_secrets(row)
    attempt = old.get("attempt")
    if (
        not attempt or attempt["revision"] != revision or attempt["until"] < time.time()
        or attempt["client"] != _binding(client) or not secrets.compare_digest(state, attempt["state"])
    ):
        raise NeedAuthorization
    data = {"values": old.get("values", {})}
    await _exchange(row, data, {
        "grant_type": "authorization_code", "code": code, "code_verifier": attempt["verifier"],
        "redirect_uri": _redirect(client),
    })
    reset(row)
    store_secrets(row, data)
    await db.flush()
    return view(row)


async def ensure_current(row: PersonalMcp, data: dict) -> None:
    """调用者持有个人连接行锁，避免轮换同一 refresh token。"""
    if data.get("client") != _binding(_client(row)):
        raise NeedAuthorization
    if data.get("expires") is None or data["expires"] > time.time() + 15:
        return
    if not data.get("refresh"):
        raise NeedAuthorization
    await _exchange(row, data, {"grant_type": "refresh_token", "refresh_token": data["refresh"]})
    store_secrets(row, data)
