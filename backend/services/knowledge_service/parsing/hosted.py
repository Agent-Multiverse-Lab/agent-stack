"""解析器只接收本次原件与服务端凭据，外部图片使用修订专属对象前缀。"""

import asyncio
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from backend.services.knowledge_service.parsing import IMAGE_FILE_EXTENSIONS, ParseOptions
from backend.services.knowledge_service.parsing.artifacts import replace_image_links
from backend.services.knowledge_service.parsing.engines import ENGINE_SPECS, get_engine
from backend.services.knowledge_service.parsing.io import await_io


def engine_kwargs(engine):
    if engine == "mineru_ocr":
        return {"server_url": os.getenv("MINERU_SERVER_URL")}
    if engine == "mineru_official":
        return {"api_key": os.getenv("MINERU_API_KEY"), "api_base": os.getenv("MINERU_API_BASE")}
    if engine == "deepseek_ocr":
        return {"api_key": os.getenv("DEEPSEEK_OCR_API_KEY"), "api_url": os.getenv("DEEPSEEK_OCR_API_URL")}
    if engine.startswith("paddleocr_"):
        return {"api_token": os.getenv("PADDLEOCR_API_TOKEN"), "api_url": os.getenv("PADDLEOCR_API_URL")}
    return {}


async def health():
    async def check(key):
        try:
            result = await asyncio.to_thread(lambda: get_engine(key, **engine_kwargs(key)).check_health())
            return result["status"]
        except Exception:
            return "unavailable"

    results = await asyncio.gather(*(check(key) for key in ENGINE_SPECS))
    return dict(zip(ENGINE_SPECS, results, strict=True))


def asset_prefix(uid, kb_id, file_id, group):
    return f"knowledge-files/{uid}/{kb_id}/{file_id}/assets/{group}/"


async def convert(content, filename, kb_id, file_id, params, upload):
    from backend.services.knowledge_service.parsing.parser import parse

    suffix = Path(filename).suffix.lower()
    use_ocr = suffix in IMAGE_FILE_EXTENSIONS or params.get("parser_method") == "ocr"
    engine = params.get("ocr_engine") or ("rapid_ocr" if use_ocr else "disable")
    options = ParseOptions(ocr_engine=engine, processor_kwargs=engine_kwargs(engine), params={key: params[key] for key in ("html_text_only", "ocr_mode", "tier", "page_range") if key in params})
    with TemporaryDirectory(prefix="knowledge-") as temp:
        root = Path(temp)
        source = root / ("source" + suffix)
        await await_io(asyncio.to_thread(source.write_bytes, content))
        result = await parse(source, root / "parsed", options)
        markdown = await await_io(asyncio.to_thread(result.markdown_path.read_text, encoding="utf-8"))
        mapping = {}
        for item in result.resources:
            data = await await_io(asyncio.to_thread((result.directory / item).read_bytes))
            token = uuid4().hex
            await upload(token, data)
            mapping[item] = f"/api/knowledge/knowledge-bases/{kb_id}/images/{file_id}/{token}"
        return replace_image_links(markdown, mapping)
