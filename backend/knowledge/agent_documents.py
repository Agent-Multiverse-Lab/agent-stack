"""会话内原文阅读使用 1 起始的行列号，输出有界的纯文本窗口。"""

import re
from io import StringIO

MAX_MARKDOWN_BYTES = 4 * 1024 * 1024
MAX_OUTPUT_CHARS = 8000


def validate_window(start_line: int, start_column: int, limit: int, query: str | None) -> None:
    if any(type(number) is not int or not 1 <= number <= MAX_MARKDOWN_BYTES for number in (start_line, start_column)):
        raise ValueError("请提供有效的起始行列号，从 1 开始")
    maximum = 80 if query is None else 20
    if type(limit) is not int or not 1 <= limit <= maximum:
        raise ValueError(f"返回条数必须在 1 到 {maximum} 之间")
    if query is not None and (not query.strip() or len(query) > 128 or "\n" in query or "\r" in query):
        raise ValueError("请提供最多 128 个字符的单行关键词")


def document_window(markdown: str, *, start_line: int, start_column: int, limit: int, query: str | None) -> dict:
    """按行查找字面关键词，每个命中行展示一个附近片段。读取时支持从超长行中间继续。"""
    keyword = re.compile(re.escape(query), re.IGNORECASE) if query is not None else None
    lines = []
    remaining = MAX_OUTPUT_CHARS
    result = {"lines": lines, "has_more": False}
    for number, raw in enumerate(StringIO(markdown, newline=None), start=1):
        if number < start_line:
            continue
        line = raw.removesuffix("\n")
        if keyword:
            match = keyword.search(line)
            if not match:
                continue
            offset = max(0, match.start() - 120)
        else:
            offset = start_column - 1 if number == start_line else 0
            if offset > len(line):
                raise ValueError("起始列超出本行范围")
        if len(lines) == limit or remaining == 0:
            result.update(has_more=True, next_line=number, next_column=1)
            break
        length = min(400, remaining) if keyword else remaining
        text = line[offset:offset + length]
        truncated = offset + len(text) < len(line)
        lines.append({"line": number, "column": offset + 1, "text": text, "truncated": truncated})
        remaining -= len(text)
        if truncated and not keyword:
            result.update(has_more=True, next_line=number, next_column=offset + len(text) + 1)
            break
    return result
