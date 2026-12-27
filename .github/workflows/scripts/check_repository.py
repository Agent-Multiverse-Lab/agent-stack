"""Repository contracts that previously lived in agent-facing Markdown."""

from __future__ import annotations

import argparse
import ast
import re
import subprocess
from html.parser import HTMLParser
from importlib.util import resolve_name
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[3]
APPLICATION_MODULES = (
    "backend.api", "backend.worker", "backend.sandbox", "backend.infrastructure.queue",
    "backend.services.agent_service", "backend.services.extension_service",
    "backend.services.identity_service", "backend.services.workspace_service",
)
IMPORT_BOUNDARIES = {
    "backend/services/": ("backend.api", "fastapi", "starlette"),
    "backend/services/model_service/": (*APPLICATION_MODULES, "backend.services.knowledge_service"),
    "backend/services/knowledge_service/file_parser/": (
        *APPLICATION_MODULES,
        "backend.infrastructure.database", "backend.infrastructure.storage", "backend.services.model_service",
        "backend.services.knowledge_service.store", "backend.services.knowledge_service.repositories",
        "backend.services.knowledge_service.operations", "backend.services.knowledge_service.tasks",
        "backend.services.knowledge_service.task_execution", "backend.services.knowledge_service.search", "backend.services.knowledge_service.agent_search",
        "backend.services.knowledge_service.catalog", "backend.services.knowledge_service.cleanup",
        "backend.services.knowledge_service.workspace", "backend.services.knowledge_service.embedding",
        "backend.services.knowledge_service.flow.chunker",
        "sqlalchemy", "redis", "arq", "pymilvus", "neo4j", "PyPDF2", "pyPdf",
    ),
}


def imports(path: str, source: str):
    package = path.removesuffix(".py").split("/")[:-1]
    if path.endswith("/__init__.py"):
        package = path.removesuffix("/__init__.py").split("/")
    tree = ast.parse(source, filename=path)
    importlib_names = {"importlib"}
    loaders = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            importlib_names.update(alias.asname or alias.name for alias in node.names if alias.name == "importlib")
        elif isinstance(node, ast.ImportFrom) and node.module == "importlib":
            loaders.update(alias.asname or alias.name for alias in node.names if alias.name == "import_module")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom):
            prefix = package[:len(package) - node.level + 1] if node.level else []
            module = ".".join([*prefix, *([node.module] if node.module else [])])
            yield node.lineno, module
            for alias in node.names:
                yield node.lineno, f"{module}.{alias.name}".lstrip(".")
        elif isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
            target = node.func
            is_loader = isinstance(target, ast.Name) and target.id in loaders | {"__import__"}
            is_loader |= isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id in importlib_names and target.attr == "import_module"
            if is_loader:
                module = node.args[0].value
                if module.startswith("."):
                    parent = next((kw.value for kw in node.keywords if kw.arg == "package"), node.args[1] if len(node.args) > 1 else None)
                    if not isinstance(parent, ast.Constant) or not isinstance(parent.value, str):
                        continue
                    module = resolve_name(module, parent.value)
                yield node.lineno, module


def check_imports(path: str, source: str) -> list[str]:
    forbidden = tuple(item for prefix, items in IMPORT_BOUNDARIES.items() if path.startswith(prefix) for item in items)

    def disallowed(name: str) -> bool:
        if any(name == item or name.startswith(item + ".") for item in forbidden):
            return True
        if path.startswith("backend/services/") and name.startswith("backend.services."):
            # 业务服务通过对方的公开操作访问数据，仓储留在所属服务内部。
            _, _, service, *parts = name.split(".")
            return service != path.split("/")[2] and bool({"repositories", "repository"}.intersection(parts))
        return False

    return sorted({f"{path}:{line}: forbidden dependency {name}" for line, name in imports(path, source) if disallowed(name)})


def markdown_body(source: str, *, strip_inline_code=False) -> str:
    result = []
    fence = None
    for line in source.splitlines():
        marker = re.match(r"^\s*(`{3,}|~{3,})", line)
        if marker:
            if fence is None:
                fence = marker[1][0]
            elif marker[1][0] == fence:
                fence = None
            result.append("")
        else:
            result.append(line if fence is None else "")
    body = "\n".join(result)
    if not strip_inline_code:
        return body
    # Preserve line numbers while excluding examples that render as inline code.
    return re.sub(r"(`+)(?!`)([\s\S]*?)(?<!`)\1(?!`)", lambda match: "".join("\n" if char == "\n" else " " for char in match[0]), body)


class LinkParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.code_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"pre", "code"}:
            self.code_depth += 1
        if not self.code_depth:
            self.links.extend((self.getpos()[0], value) for name, value in attrs if name in {"href", "src"} and value)

    def handle_endtag(self, tag):
        if tag in {"pre", "code"}:
            self.code_depth = max(0, self.code_depth - 1)


def anchors(source: str) -> set[str]:
    found = set(re.findall(r'\b(?:id|name)=["\']([^"\']+)["\']', source))
    counts = {}
    for heading in re.findall(r"(?m)^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$", markdown_body(source)):
        slug = re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-")
        number = counts.get(slug, 0)
        counts[slug] = number + 1
        found.add(slug if not number else f"{slug}-{number}")
    return found


def check_links(root: Path, path: str, source: str) -> list[str]:
    body = markdown_body(source, strip_inline_code=True)
    links = list(re.finditer(r"\]\(\s*(?:<([^>]+)>|([^\s)]+))(?:\s+['\"][^\n]*?['\"])?\s*\)", body))
    links += list(re.finditer(r"(?m)^\s*\[[^\]]+\]:\s*(?:<([^>]+)>|(\S+))", body))
    problems = []
    targets = [(body[:match.start()].count("\n") + 1, match[1] or match[2]) for match in links]
    html_links = LinkParser()
    html_links.feed(body)
    targets.extend(html_links.links)
    definitions = {" ".join(label.split()).casefold() for label in re.findall(r"(?m)^\s*\[([^\]]+)\]:", body)}
    for match in re.finditer(r"\[([^\]\n]+)\]\[([^\]\n]*)\]", body):
        label = " ".join((match[2] or match[1]).split()).casefold()
        if label not in definitions:
            line = body[:match.start()].count("\n") + 1
            problems.append(f"{path}:{line}: undefined link reference {label}")
    for line, href in targets:
        if href.startswith(("//", "data:")) or urlsplit(href).scheme:
            continue
        url = urlsplit(href)
        target = (root / unquote(url.path).lstrip("/")) if url.path.startswith("/") else (root / path).parent / unquote(url.path)
        if not url.path:
            target = root / path
        if not target.exists():
            problems.append(f"{path}:{line}: missing link target {href}")
        elif url.fragment and target.suffix.lower() == ".md" and unquote(url.fragment) not in anchors(target.read_text(encoding="utf-8")):
            problems.append(f"{path}:{line}: missing anchor {href}")
    return problems


def tracked_paths(root: Path):
    result = subprocess.check_output(["git", "-C", str(root), "ls-files", "--cached", "--others", "--exclude-standard", "-z"])
    return sorted(set(result.decode("utf-8").strip("\0").split("\0")))


def check(root: Path) -> list[str]:
    errors = []
    for path in tracked_paths(root):
        file = root / path
        if not file.is_file():
            continue
        if path.endswith(".py") and any(path.startswith(prefix) for prefix in IMPORT_BOUNDARIES):
            errors.extend(check_imports(path, file.read_text(encoding="utf-8")))
        if path.endswith(".md"):
            errors.extend(check_links(root, path, file.read_text(encoding="utf-8")))
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args()
    errors = check(args.root)
    for error in errors:
        print(error)
    print(f"Repository contracts: {len(errors)} violation(s)")
    return bool(errors)


if __name__ == "__main__":
    raise SystemExit(main())
