"""带完整行号的阅读和查找窗口。"""

import json
from typing import Any, Literal

import regex as re
from pydantic import BaseModel, Field


class FindWindowSchema(BaseModel):
    # find_kb_document 返回的单个上下文窗口
    start_line: int = Field(description="窗口起始行号，1-based")
    end_line: int = Field(description="窗口结束行号，1-based")
    matched_lines: list[int] = Field(default_factory=list, description="该窗口内匹配到的行号")
    content: str = Field(description="带行号的窗口内容")


class FindOutputSchema(BaseModel):
    # find_kb_document 的结构化输出
    kb_id: str = Field(description="知识库资源 ID，也就是 kb_id")
    file_id: str = Field(description="文件 ID")
    semantic: bool = Field(default=False, description="是否为语义查找")
    match_mode: Literal["keyword", "regex"] = Field(description="匹配模式")
    total_matches: int = Field(description="匹配到的行数")
    windows: list[FindWindowSchema] = Field(default_factory=list, description="上下文窗口")


def build_open_file_window(content: str, *, offset: int = 0, limit: int = 800) -> dict[str, Any]:
    """按行窗口渲染带行号的内容。"""
    lines = content.splitlines()
    total_lines = len(lines)
    start = min(max(int(offset), 0), total_lines)
    window_size = min(max(int(limit), 1), 2000)
    # 预算包含行号、JSON 转义和窗口元数据，不能截断单行正文。
    byte_budget = 64 * 1024
    selected = [f"{start + index + 1:6d}\t{line}" for index, line in enumerate(lines[start : start + window_size])]

    def render(count: int) -> dict[str, Any]:
        """统一装配指定完整行前缀的响应。"""
        end = start + count
        return {
            "start_line": start + 1 if count else 0,
            "end_line": end,
            "total_lines": total_lines,
            "offset": start,
            "window_size": window_size,
            "has_more_before": start > 0,
            "has_more_after": end < total_lines,
            "next_offset": end if end < total_lines else None,
            "content": "\n".join(selected[:count]),
        }

    result = render(0)
    low, high = 1, len(selected)
    while low <= high:
        count = (low + high) // 2
        candidate = render(count)
        # MCP 同时携带文本和结构化结果；留出外层 JSON-RPC 标头空间。
        wire = {"content": [{"type": "text", "text": json.dumps(candidate, ensure_ascii=False)}], "structuredContent": candidate}
        if len(json.dumps(wire, ensure_ascii=True).encode("utf-8")) > byte_budget - 1024:
            high = count - 1
        else:
            result = candidate
            low = count + 1
    if selected and result["end_line"] == start:
        raise ValueError("文档单行超过读取窗口字节上限")
    return result


def build_find_file_windows(
    content: str,
    *,
    patterns: list[str],
    use_regex: bool = False,
    case_sensitive: bool = False,
    max_windows: int = 5,
    window_size: int = 80,
) -> dict[str, Any]:
    """按匹配行生成带上下文的查找窗口。"""
    patterns = [pattern for pattern in patterns if pattern]
    if not patterns:
        raise ValueError("请提供至少一个 pattern")

    lines = content.splitlines()
    flags = 0 if case_sensitive else re.IGNORECASE
    if use_regex:
        try:
            matchers = [re.compile(pattern, flags) for pattern in patterns]
        except re.error as exc:
            raise ValueError(f"无效正则表达式: {exc}") from exc

        def line_matches(line: str) -> bool:
            return any(matcher.search(line, timeout=0.05) for matcher in matchers)

    else:
        normalized_patterns = patterns if case_sensitive else [pattern.lower() for pattern in patterns]

        def line_matches(line: str) -> bool:
            haystack = line if case_sensitive else line.lower()
            return any(pattern in haystack for pattern in normalized_patterns)

    matched_indexes = [index for index, line in enumerate(lines) if line_matches(line)]
    windows: list[FindWindowSchema] = []
    covered_until = -1
    normalized_window_size = min(max(int(window_size), 1), 200)
    half_window = normalized_window_size // 2

    for matched_index in matched_indexes:
        if matched_index < covered_until:
            continue
        start = max(matched_index - half_window, 0)
        end = min(start + normalized_window_size, len(lines))
        # 窗口右缘触底时整体左移，保证窗口仍是完整 window_size 行。
        start = max(end - normalized_window_size, 0)
        matched_lines = [index + 1 for index in matched_indexes if start <= index < end]
        selected = lines[start:end]
        windows.append(
            FindWindowSchema(
                start_line=start + 1 if selected else 0,
                end_line=end,
                matched_lines=matched_lines,
                content="\n".join(f"{start + idx + 1:6d}\t{line}" for idx, line in enumerate(selected)),
            )
        )
        covered_until = end
        if len(windows) >= max_windows:
            break

    return FindOutputSchema(
        kb_id="",
        file_id="",
        semantic=False,
        match_mode="regex" if use_regex else "keyword",
        total_matches=len(matched_indexes),
        windows=windows,
    ).model_dump(exclude={"kb_id", "file_id"})
