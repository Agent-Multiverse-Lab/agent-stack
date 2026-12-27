"""MCP 和内置图片工具共用的单帧校验。"""

from io import BytesIO

from PIL import Image


def verify_image(data: bytes, *, mime_type: str | None = None, formats: tuple[str, ...] | None = None) -> tuple[str, int, int]:
    """限制解码成本，分别检查文件结构和像素内容。"""
    with Image.open(BytesIO(data), formats=formats) as image:
        if image.width * image.height > 20_000_000:
            raise ValueError("图片超过 2000 万像素，需使用支持分块读取的远程校验工具")
        if getattr(image, "n_frames", 1) != 1:
            raise ValueError("多帧图片需要使用支持逐帧检查的远程校验工具")
        if mime_type and mime_type != Image.MIME.get(image.format):
            raise ValueError("声明的 MIME 类型与实际图片格式不一致")
        result = (str(image.format), image.width, image.height)
        image.verify()
    with Image.open(BytesIO(data), formats=formats) as image:
        image.load()
    return result
