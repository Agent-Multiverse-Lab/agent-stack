"""个人服务的公开投影、出站范围和写入语义。"""

import json
import re
from datetime import datetime
from typing import Annotated, Literal
from uuid import uuid4

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from backend.configs import config
from backend.infrastructure.database.credential_types import decrypt_credential, encrypt_credential

from .models import PersonalMcp
from .personal_repository import list_owned, require_owned, reserve_slot

Slug = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9-]{0,19}$")]
Revision = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")]
Key = Annotated[str, StringConstraints(pattern=r"^[A-Z][A-Z0-9_]{0,47}$")]
Header = Annotated[str, StringConstraints(pattern=r"^[xX]-[a-zA-Z0-9][a-zA-Z0-9-]{0,60}$")]


def server_name(slug: str) -> str:
    return f"pmcp-{slug}"


async def enabled_servers(db: AsyncSession, uid: str) -> list[PersonalMcp]:
    if not config.mcp_personal_endpoints:
        return []
    permitted = approved_endpoints()
    return [
        row for row in await list_owned(db, uid, enabled_only=True)
        if row.settings["transport"] in permitted.get(row.settings["url"], ())
        and (row.settings["auth_mode"] != "oauth" or "oauth" in permitted[row.settings["url"]])
        and server_name(row.slug) not in config.mcp_servers
    ]


class ConnectionFailed(Exception):
    """连接不可用，原始异常不能对外显示。"""


class NeedAuthorization(ConnectionFailed):
    """缺失凭据、授权过期或服务拒绝。"""


def validate_endpoint(url: str) -> httpx.URL:
    """仅接受部署中登记的标准 HTTPS 地址，无用户信息、查询串或片段。"""
    try:
        parsed = httpx.URL(url)
    except httpx.InvalidURL:
        raise ValueError from None
    if (
        parsed.scheme != "https" or not parsed.host or parsed.port is not None
        or parsed.userinfo or any(c in url for c in "?#@\\") or str(parsed) != url
        or "." not in parsed.host or parsed.host.endswith((".localhost", ".local", ".internal"))
        or not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", parsed.host)
    ):
        raise ValueError
    return parsed


def endpoint_policy(url: str, transport: str, auth_mode: str) -> dict[str, str]:
    origin = validate_endpoint(url)
    policy = config.mcp_personal_endpoints.get(url)
    if policy is None:
        raise ValueError
    if transport == "sse":
        if validate_endpoint(policy.get("sse_post_url", "")).host != origin.host:
            raise ValueError
    if auth_mode == "oauth":
        if transport != "streamable_http" or not policy.get("client_id"):
            raise ValueError
        for field in ("authorize_url", "token_url", "app_origin"):
            validate_endpoint(policy.get(field, ""))
        if httpx.URL(policy["app_origin"]).path != "/":
            raise ValueError
    return policy


def approved_endpoints() -> dict[str, list[str]]:
    """只公开可选地址和能力，配置错误时跳过对应选项。"""
    result = {}
    for url in config.mcp_personal_endpoints:
        for feature in ("streamable_http", "sse", "oauth"):
            try:
                endpoint_policy(url, "sse" if feature == "sse" else "streamable_http", feature)
            except ValueError:
                continue
            result.setdefault(url, []).append(feature)
    return result


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    name: str = Field(min_length=1, max_length=96, pattern=r"\S")
    description: str = Field(default="", max_length=400)
    url: str = Field(max_length=1024)
    transport: Literal["streamable_http", "sse"] = "streamable_http"
    auth_mode: Literal["none", "bearer", "api_key", "oauth"] = "none"
    api_key_header: Header | None = None
    variables: dict[Key, Header] = Field(default_factory=dict, max_length=16)

    @model_validator(mode="after")
    def validate_headers(self):
        if (self.auth_mode == "api_key") != bool(self.api_key_header):
            raise ValueError
        headers = [name.lower() for name in self.variables.values()]
        if self.api_key_header:
            headers.append(self.api_key_header.lower())
        if len(set(headers)) != len(headers) or any(
            h.startswith(("x-forwarded", "x-real-ip", "x-original", "x-rewrite", "x-http-method", "x-proxy"))
            for h in headers
        ):
            raise ValueError
        return self

    def binding(self):
        return self.url, self.transport, self.auth_mode, self.api_key_header


class PersonalWrite(Settings):
    slug: Slug
    values: dict[Key, SecretStr] = Field(default_factory=dict, max_length=16)
    credential: SecretStr | None = None


class PersonalUpdate(PersonalWrite):
    revision: Revision


class PersonalView(Settings):
    slug: str
    revision: str
    enabled: bool
    credential_set: bool
    status: str
    checked_at: datetime | None
    tools: list[str]


def view(row: PersonalMcp) -> PersonalView:
    return PersonalView(
        **row.settings, slug=row.slug, revision=row.revision, enabled=row.enabled,
        credential_set=row.credential_set, status=row.status, checked_at=row.checked_at, tools=row.tools,
    )


def header_value(value: str) -> str:
    if value != value.strip() or not re.fullmatch(r"[\x20-\x7e]{1,8192}", value):
        raise ValueError
    return value


def read_secrets(row: PersonalMcp) -> dict:
    return json.loads(decrypt_credential(row.encrypted)) if row.encrypted else {}


def store_secrets(row: PersonalMcp, data: dict) -> None:
    row.encrypted = encrypt_credential(json.dumps(data)) if data else ""
    row.credential_set = bool(data.get("token"))


def reset(row: PersonalMcp) -> None:
    row.revision = uuid4().hex
    row.enabled = False
    row.checked_at = None
    row.tools = []
    row.status = "untested"


async def save(db: AsyncSession, uid: str, data: PersonalWrite) -> PersonalView:
    endpoint_policy(data.url, data.transport, data.auth_mode)
    if server_name(data.slug) in config.mcp_servers:
        raise ValueError
    old = {}
    previous_headers = {}
    if isinstance(data, PersonalUpdate):
        row = await require_owned(db, uid, data.slug, data.revision)
        previous = Settings.model_validate(row.settings)
        if data.binding() == previous.binding():
            old = read_secrets(row)
            previous_headers = previous.variables
    else:
        await reserve_slot(db, uid)
        row = PersonalMcp(uid=uid, slug=data.slug)
        db.add(row)

    # 修改端点、认证或变量映射后不得把旧值带到新的接收方。
    if data.values.keys() - data.variables.keys():
        raise ValueError
    values = {}
    for key, header in data.variables.items():
        if key in data.values:
            values[key] = header_value(data.values[key].get_secret_value())
        elif previous_headers.get(key) == header and key in old.get("values", {}):
            values[key] = old["values"][key]
        else:
            raise ValueError
    secrets = {key: value for key, value in old.items() if key not in ("values", "attempt")}
    if values:
        secrets["values"] = values
    if data.credential is not None:
        if data.auth_mode not in ("bearer", "api_key"):
            raise ValueError
        secrets["token"] = header_value(data.credential.get_secret_value())
    row.settings = data.model_dump(include=set(Settings.model_fields))
    store_secrets(row, secrets)
    reset(row)
    await db.flush()
    return view(row)


async def control(
    db: AsyncSession, uid: str, slug: str, revision: str, action: str,
) -> PersonalView:
    row = await require_owned(db, uid, slug, revision)
    if action == "disconnect":
        reset(row)
        store_secrets(row, {})
        row.settings = {**row.settings, "variables": {}}
    elif action in ("enable", "disable"):
        if action == "enable":
            settings = Settings.model_validate(row.settings)
            endpoint_policy(settings.url, settings.transport, settings.auth_mode)
            if row.status != "connected":
                raise ValueError
        row.enabled = action == "enable"
        row.revision = uuid4().hex
    else:
        raise ValueError
    await db.flush()
    return view(row)
