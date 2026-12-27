"""外部只读知识源。连接参数仅在请求远端服务时解密。"""

import json
from urllib.parse import urlsplit

from backend.infrastructure.database.credential_types import decrypt_credential, encrypt_credential

from .base import KnowledgeBaseConfig
from .dify import DifyKB
from .feishu import FeishuKB
from .notion import NotionKB

CONNECTORS = {cls.kb_type: cls for cls in (DifyKB, FeishuKB, NotionKB)}


def seal(kind, values):
    provider = CONNECTORS[kind]
    params = provider.validate_additional_params(values)
    if kind == "dify":
        url = urlsplit(params["dify_api_url"])
        if url.scheme != "https" or not url.hostname or url.username or url.query or url.fragment:
            raise ValueError("Dify 需要无认证信息的 HTTPS API 地址")
    keys = {item["key"] for item in provider.get_create_params_config()["options"]}
    return encrypt_credential(json.dumps({k: v for k, v in params.items() if k in keys}))


def connection(base):
    params = json.loads(decrypt_credential(base.settings["_connection"]))
    kind = base.settings["kb_type"]
    from backend.services.knowledge_service.factory import KnowledgeFactory

    return KnowledgeFactory.create(kind), KnowledgeBaseConfig(params, base.settings.get("_query", {}))


async def query(base, text, options):
    provider, config = connection(base)
    try:
        return await provider.aquery(text, base.kb_id, config=config, **options)
    except Exception as exc:
        raise ValueError("外部知识库查询失败，请检查连接配置和检索参数") from exc
