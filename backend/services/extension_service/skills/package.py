"""验证单包并计算规范文件树摘要。上传内容只解析，绝不在服务进程执行。"""

import base64
import hashlib
import re
import stat
import zipfile
import zlib
from dataclasses import dataclass
from io import BytesIO
from pathlib import PurePosixPath

import yaml

MAX_BYTES = 8 * 1024 * 1024
MAX_FILES = 128
MANIFEST = "SKILL.md"
SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def check_path(path: str) -> None:
    if not path or len(path) > 512 or any(c in path for c in "\\:\0") or not path.isprintable():
        raise ValueError("无效的 Skill 文件路径")
    parts = path.split("/")
    if len(parts) > 16 or any(p in {"", ".", ".."} or len(p.encode()) > 255 for p in parts):
        raise ValueError("文件只能使用包内相对路径")


def _read_zip(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(BytesIO(data)) as archive:
        if len(archive.infolist()) > MAX_FILES * 2:
            raise ValueError("压缩包条目过多")
        files = {}
        size = 0
        for item in archive.infolist():
            name = item.filename
            check_path(name.removesuffix("/"))
            mode = stat.S_IFMT(item.external_attr >> 16)
            if item.orig_filename != name or mode not in (0, stat.S_IFREG, stat.S_IFDIR) or item.flag_bits & 1:
                raise ValueError("不支持链接、特殊文件或加密文件")
            if item.is_dir():
                continue
            if name in files or item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise ValueError("文件重复或压缩格式不支持")
            size += item.file_size
            if size > MAX_BYTES or len(files) >= MAX_FILES:
                raise ValueError("解压后最多 128 个文件、8 MiB")
            files[name] = archive.read(item)
    manifests = [p for p in files if PurePosixPath(p).name == MANIFEST]
    if len(manifests) != 1:
        raise ValueError("一个压缩包须包含一个 SKILL.md")
    prefix = manifests[0].removesuffix(MANIFEST)
    if any(not p.startswith(prefix) for p in files):
        raise ValueError("所有文件必须位于同一 Skill 目录")
    return {p.removeprefix(prefix): data for p, data in files.items()}


@dataclass(frozen=True, slots=True)
class SkillDependencies:
    tools: tuple[str, ...] = ()
    mcps: tuple[str, ...] = ()
    skills: tuple[str, ...] = ()

    @classmethod
    def parse(cls, header: dict) -> "SkillDependencies":
        def names(key: str) -> tuple[str, ...]:
            values = header.get(key, [])
            if not isinstance(values, list) or any(
                not isinstance(value, str) or not value or value != value.strip() or not value.isprintable()
                for value in values
            ):
                raise ValueError(f"{key} 须为非空名称组成的列表")
            if len(set(values)) != len(values):
                raise ValueError(f"{key} 含重复名称")
            return tuple(values)

        skills = names("skill_dependencies")
        if any(len(slug) > 64 or not SLUG.fullmatch(slug) for slug in skills):
            raise ValueError("skill_dependencies 含无效技能名")
        return cls(names("tool_dependencies"), names("mcp_dependencies"), skills)


@dataclass(frozen=True)
class SkillPackage:
    slug: str
    description: str
    version: str | None
    content: str
    assets: dict[str, str]
    content_hash: str
    dependencies: SkillDependencies

    @classmethod
    def upload(cls, filename: str, data: bytes):
        if len(data) > MAX_BYTES:
            raise ValueError("文件不能超过 8 MiB")
        if filename.lower().endswith(".zip"):
            try:
                files = _read_zip(data)
            except (zipfile.BadZipFile, RuntimeError, EOFError, zlib.error) as exc:
                raise ValueError("无效的 ZIP 包") from exc
        elif filename.lower().endswith(".md"):
            files = {MANIFEST: data}
        else:
            raise ValueError("请上传 SKILL.md 或 ZIP 包")
        content = files.pop(MANIFEST).decode("utf-8-sig").replace("\r\n", "\n")
        return cls.parse(content, {k: base64.b64encode(v).decode("ascii") for k, v in files.items()})

    @classmethod
    def parse(cls, content: str, assets: dict[str, str]):
        if len(content.encode()) > 256 * 1024 or "\0" in content or len(assets) >= MAX_FILES:
            raise ValueError("SKILL.md 须为 256 KiB 以内的 UTF-8 文本，每包最多 128 个文件")
        match = re.match(r"^---[ \t]*\n(.+?)\n---[ \t]*\n", content, re.DOTALL)
        if not match or len(match[1]) > 16384 or not content[match.end() :].strip():
            raise ValueError("SKILL.md 须包含 YAML 头和正文")
        try:
            if any(isinstance(token, yaml.tokens.AliasToken) for token in yaml.scan(match[1])):
                raise ValueError("YAML 头不支持引用")
            header = yaml.safe_load(match[1])
        except (yaml.YAMLError, RecursionError) as exc:
            raise ValueError("无法解析 YAML 头") from exc
        if not isinstance(header, dict):
            raise ValueError("无效的 YAML 头")
        slug, description = header.get("name"), header.get("description")
        if not isinstance(slug, str) or len(slug) > 64 or not SLUG.fullmatch(slug):
            raise ValueError("name 需为 1–64 位小写英文字母或数字，单词间可用单个连字符")
        if not isinstance(description, str) or not 1 <= len(description.strip()) <= 1024 or "\0" in description:
            raise ValueError("description 须为 1–1024 字符")
        metadata = header.get("metadata", {})
        if not isinstance(metadata, dict):
            raise ValueError("metadata 须为映射")
        version = metadata.get("version", header.get("version"))
        if version is not None and (
            not isinstance(version, (str, int, float)) or len(str(version)) > 64 or "\0" in str(version)
        ):
            raise ValueError("无效的版本号")
        if any(PurePosixPath(path).name == MANIFEST for path in assets):
            raise ValueError("仅支持一份 SKILL.md，请通过 content 修改")
        digest = hashlib.sha256()
        size = 0
        for name in sorted([MANIFEST, *assets]):
            check_path(name)
            if any(str(p) in assets or str(p) == MANIFEST for p in PurePosixPath(name).parents):
                raise ValueError("文件与目录同名")
            data = content.encode() if name == MANIFEST else base64.b64decode(assets[name], validate=True)
            size += len(data)
            if size > MAX_BYTES:
                raise ValueError("Skill 内容超过 8 MiB")
            digest.update(name.encode() + b"\0" + hashlib.sha256(data).digest())
        return cls(
            slug,
            description.strip(),
            str(version) if version is not None else None,
            content,
            assets,
            digest.hexdigest(),
            SkillDependencies.parse(header),
        )

    def files(self) -> dict[str, bytes]:
        return {
            MANIFEST: self.content.encode(),
            **{k: base64.b64decode(v, validate=True) for k, v in self.assets.items()},
        }

    def archive(self) -> bytes:
        buffer = BytesIO()
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for path, data in self.files().items():
                archive.writestr(f"{self.slug}/{path}", data)
        return buffer.getvalue()
