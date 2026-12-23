"""文件下载的 HTTP 响应。"""

from urllib.parse import quote

from fastapi import Response


def download_response(content: bytes, filename: str, *, media_type: str = "application/octet-stream") -> Response:
    return Response(
        content,
        media_type=media_type,
        headers={"Content-Disposition": "attachment; filename*=UTF-8''" + quote(filename, safe="")},
    )
