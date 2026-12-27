"""为入库保留 Markdown 的行坐标。重复段落、合成标题和换行按源位置处理。"""

from markdown_it import MarkdownIt

from backend.services.knowledge_service.flow.types import DocumentBlock, ParsedDocument


def index_document(content: bytes) -> ParsedDocument:
    markdown = content.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    lines = markdown.split("\n")
    blocks = []
    # MarkdownIt 的 map 是从零开始、右侧开区间。表格只消费父节点一次。
    consumed = 0
    for token in MarkdownIt("commonmark").enable("table").parse(markdown):
        if not token.map or token.map[0] < consumed:
            continue
        start, end = token.map
        if token.type == "table_open":
            blocks.append(DocumentBlock(
                text="\n".join(lines[start:end]), kind="table",
                metadata={"start_line": start + 1, "end_line": end},
            ))
        elif token.type == "heading_open":
            blocks.append(DocumentBlock(
                text="\n".join(lines[start:end]), kind="title", heading_level=int(token.tag[1:]),
                metadata={"start_line": start + 1, "end_line": end},
            ))
        elif token.type in {"paragraph_open", "code_block", "fence", "html_block"}:
            for line in range(start, end):
                if lines[line].strip():
                    blocks.append(DocumentBlock(text=lines[line], metadata={"start_line": line + 1, "end_line": line + 1}))
        else:
            continue
        consumed = end
    return ParsedDocument(name="document.md", suffix=".md", markdown=markdown, blocks=blocks, metadata={"parser": "markdown"})
