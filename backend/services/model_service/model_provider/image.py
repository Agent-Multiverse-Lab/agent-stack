"""受信图片模型的同步生成和编辑协议，不将密钥或临时下载地址交给 Agent。"""

import asyncio
import base64
import json
from typing import Any

import httpx

from backend.configs import config
from backend.services.model_service.image_models import trusted_image_model
from backend.services.model_service.presets import get_builtin_api_key_env
from backend.services.model_service.repository import fetch_model_config
from backend.services.model_service.utils import resolve_provider_api_key

MAX_IMAGE_BYTES = 10 * 1024 * 1024
_DASHSCOPE_API = "https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation"
_DASHSCOPE_HOSTS = frozenset({
    "dashscope-result-bj.oss-cn-beijing.aliyuncs.com",
    "dashscope-result-sh.oss-cn-shanghai.aliyuncs.com",
    "dashscope-result-hz.oss-cn-hangzhou.aliyuncs.com",
    "dashscope-result-wlcb.oss-cn-wulanchabu.aliyuncs.com",
})


class ImageError(Exception):
    """可直接作为工具错误返回的固定说明。"""


async def request_image(*, model_ref: str, prompt: str, size: str, source_png: bytes | None) -> bytes:
    """按部署声明与实时启用清单的交集只调用一次，不回退或重试计费请求。"""
    if not model_ref or model_ref != config.image_model:
        raise ImageError("未启用指定的图片模型，请检查 IMAGE_MODEL。")
    try:
        provider, _ = await fetch_model_config(model_ref, category="image")
    except (ValueError, LookupError):
        raise ImageError("请在模型设置中启用供应商，并勾选部署指定的图片模型。") from None
    model = trusted_image_model(provider.provider_id, provider.base_url, provider.protocol, model_ref)
    if not model:
        raise ImageError("图片模型仅支持内置供应商的指定型号、官方地址和协议。")
    key = resolve_provider_api_key(provider.api_key, get_builtin_api_key_env(provider.provider_id))
    if not key.strip():
        raise ImageError("图片供应商缺少密钥，请检查服务端配置。")
    headers = {"Authorization": f"Bearer {key}"}
    try:
        async with asyncio.timeout(180), httpx.AsyncClient(
            timeout=150, trust_env=False, follow_redirects=False, headers={"Accept-Encoding": "identity"},
        ) as client:
            if provider.provider_id == "dashscope":
                return await _dashscope(client, headers, model, prompt, size, source_png)
            if provider.provider_id == "openai":
                return await _openai(client, headers, model, prompt, size, source_png)
            raise ImageError("未配置该供应商的图片协议。")
    except (TimeoutError, httpx.TimeoutException):
        raise ImageError("图片请求超时，可能已计费，请先确认供应商处理状态。") from None
    except httpx.HTTPStatusError as error:
        raise ImageError(f"图片服务返回 HTTP {error.response.status_code}，未交付文件。") from None
    except httpx.HTTPError:
        raise ImageError("无法连接图片服务或下载结果。") from None
    except (LookupError, TypeError, ValueError, AttributeError, RecursionError, httpx.InvalidURL):
        raise ImageError("图片服务未返回有效图片。") from None


async def _dashscope(client, headers, model, prompt, size, source_png):
    """千问使用图文消息，签名下载只允许固定的结果桶。"""
    content = []
    if source_png is not None:
        encoded = base64.b64encode(source_png).decode("ascii")
        content.append({"image": f"data:image/png;base64,{encoded}"})
    content.append({"text": prompt})
    parameters: dict[str, Any] = {"n": 1}
    if size != "auto":
        parameters["size"] = size.replace("x", "*")
    payload = {
        "model": model,
        "input": {"messages": [{"role": "user", "content": content}]},
        "parameters": parameters,
    }
    async with client.stream("POST", _DASHSCOPE_API, headers=headers, json=payload) as response:
        result = json.loads(await _read(response, 128 * 1024))
    blocks = result["output"]["choices"][0]["message"]["content"]
    link, = [block["image"] for block in blocks if "image" in block]
    if not isinstance(link, str) or len(link) > 8192:
        raise ImageError("图片下载地址无效。")
    url = httpx.URL(link)
    if url.scheme != "https" or url.host not in _DASHSCOPE_HOSTS or url.port is not None or url.userinfo or url.fragment:
        raise ImageError("图片下载地址不在受信任范围内。")
    # 下载只依赖供应商签名，不复用请求凭据、额外请求头或 cookie。
    client.cookies.clear()
    async with client.stream("GET", url) as response:
        return await _read(response, MAX_IMAGE_BYTES)


async def _openai(client, headers, model, prompt, size, source_png):
    """文生图发送 JSON，编辑发送本地清洗过的 PNG，结果只接收内嵌编码。"""
    payload = {"model": model, "prompt": prompt, "size": size}
    if source_png is None:
        request = client.stream("POST", "https://api.openai.com/v1/images/generations", headers=headers, json=payload)
    else:
        request = client.stream(
            "POST", "https://api.openai.com/v1/images/edits", headers=headers,
            data=payload, files={"image": ("source.png", source_png, "image/png")},
        )
    async with request as response:
        result = json.loads(await _read(response, 4 * ((MAX_IMAGE_BYTES + 2) // 3) + 64 * 1024))
    item, = result["data"]
    data = base64.b64decode(item["b64_json"], validate=True)
    if len(data) > MAX_IMAGE_BYTES:
        raise ImageError("图片超过 10 MiB，无法交付。")
    return data


async def _read(response: httpx.Response, limit: int) -> bytes:
    """限定实际接收字节，拒绝跳转、压缩响应和空结果。"""
    response.raise_for_status()
    if response.headers.get("content-encoding", "identity").lower() != "identity":
        raise ImageError("图片服务返回不支持的压缩数据。")
    data = bytearray()
    async for chunk in response.aiter_bytes():
        if len(data) + len(chunk) > limit:
            raise ImageError("图片服务返回的数据超过大小限制。")
        data.extend(chunk)
    if not data:
        raise ImageError("图片服务返回空结果。")
    return bytes(data)
