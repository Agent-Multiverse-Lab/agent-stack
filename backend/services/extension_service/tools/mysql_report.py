"""部署方授权的 MySQL 报表数据源。"""

import asyncio
import json
import ssl
from time import monotonic
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from backend.configs import config
from backend.services.extension_service.tools.mysql_select import IDENTIFIER, InvalidSelect, compile_select

_Name = Annotated[str, Field(pattern=f"^{IDENTIFIER}$")]
_MAX_OFFSET = 10_000
_MAX_BYTES = 24 * 1024


class _Source(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    host: str = Field(min_length=1)
    port: int = Field(default=3306, ge=1, le=65535)
    database: _Name
    user: str = Field(min_length=1)
    password: SecretStr = Field(min_length=1)
    allowed_uids: list[Annotated[str, Field(min_length=1)]] = Field(min_length=1)
    tables: list[_Name] = Field(min_length=1, max_length=128)
    ca_file: str | None = None


class ReportError(Exception):
    """可直接展示的安全错误，不包含连接或驱动信息。"""


def source_for(uid: str) -> _Source | None:
    """仅信任服务端 Run 的 uid，缺省、无效配置和未授权统一关闭。"""
    raw = config.mysql_report_source.get_secret_value()
    if not raw or not uid:
        return None
    try:
        source = _Source.model_validate_json(raw)
    except ValidationError:
        return None
    if uid not in source.allowed_uids or source.database.lower() in {"mysql", "information_schema", "performance_schema", "sys"}:
        return None
    return source


async def read_report(
    uid: str, *, limit: int, offset: int, table_name: str | None = None, sql: str | None = None,
) -> str:
    """核验运行用户与查询范围，再把阻塞驱动调用交给工作线程。"""
    source = source_for(uid)
    if not source:
        raise ReportError("未授权或 MySQL 数据源不可用。")
    if not 1 <= limit <= 50 or not 0 <= offset <= _MAX_OFFSET:
        raise ReportError("limit 须为 1–50，offset 须为 0–10000。")

    if sql is not None:
        try:
            statement, params = compile_select(sql, source.tables)
        except InvalidSelect:
            raise ReportError("只支持授权表的单表 SELECT，分页请使用 limit 和 offset 参数。") from None
    elif table_name is not None:
        if table_name not in source.tables:
            raise ReportError("表不在授权范围内。")
        statement = (
            "SELECT COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, COLUMN_KEY, COLUMN_DEFAULT, EXTRA, COLUMN_COMMENT "
            "FROM information_schema.COLUMNS WHERE BINARY TABLE_SCHEMA = %s AND BINARY TABLE_NAME = %s "
            "ORDER BY ORDINAL_POSITION"
        )
        params = [source.database, table_name]
    else:
        placeholders = ", ".join(["%s"] * len(source.tables))
        statement = (
            "SELECT TABLE_NAME, TABLE_TYPE, TABLE_COMMENT FROM information_schema.TABLES "
            f"WHERE BINARY TABLE_SCHEMA = %s AND BINARY TABLE_NAME IN ({placeholders}) ORDER BY TABLE_NAME"
        )
        params = [source.database, *source.tables]

    statement += " LIMIT %s OFFSET %s"
    params.extend((limit + 1, offset))
    try:
        async with asyncio.timeout(10):
            return await asyncio.to_thread(_execute, source, statement, params, limit, offset, monotonic() + 10)
    except TimeoutError:
        raise ReportError("MySQL 查询超时。") from None
    except ReportError:
        raise
    except Exception as exc:
        # 驱动、证书和网络异常可能携带账号、路径或 SQL，不能转给模型或历史消息。
        if exc.args and exc.args[0] in (1205, 3024):
            raise ReportError("MySQL 查询超时。") from None
        raise ReportError("MySQL 查询失败，请检查表和字段，或联系管理员。") from None


def _execute(source: _Source, statement: str, params: list, limit: int, offset: int, deadline: float) -> str:
    import pymysql

    if monotonic() >= deadline:
        raise TimeoutError
    with pymysql.connect(
        host=source.host, port=source.port, database=source.database, user=source.user,
        password=source.password.get_secret_value(), charset="utf8mb4",
        ssl=ssl.create_default_context(cafile=source.ca_file), local_infile=False,
        connect_timeout=3, read_timeout=6, write_timeout=3, autocommit=False,
    ) as connection:
        with connection.cursor() as cursor:
            cursor.execute("SHOW GRANTS")
            grants = [row[0].upper() for row in cursor]
            if not any(grant.startswith("GRANT SELECT ON ") for grant in grants) or any(
                not grant.startswith(("GRANT USAGE ON ", "GRANT SELECT ON ")) or "WITH GRANT OPTION" in grant
                for grant in grants
            ):
                raise ReportError("数据源需要专用只读账号。")
            cursor.execute("SET SESSION max_execution_time = 5000, lock_wait_timeout = 5")
            cursor.execute("START TRANSACTION READ ONLY")

        try:
            with connection.cursor(pymysql.cursors.SSCursor) as cursor:
                if monotonic() >= deadline:
                    raise TimeoutError
                cursor.execute(statement, tuple(params))
                return _page(cursor, limit, offset, deadline)
        finally:
            connection.rollback()


def _page(cursor, limit: int, offset: int, deadline: float) -> str:
    """流式取数，限制列数、单元格及序列化大小。多读一行判断是否可续取。"""
    columns = [field[0] for field in cursor.description]
    if not 1 <= len(columns) <= 32:
        raise ReportError("请明确选择不超过 32 个字段。")
    # 预留分页字段、数组边界和标点的空间。每一行在纳入结果之前计费。
    remaining = _MAX_BYTES - 160 - len(json.dumps(columns, ensure_ascii=False).encode())
    rows = []
    more = clipped = False
    for record in cursor:
        if monotonic() >= deadline:
            raise TimeoutError
        if len(rows) == limit:
            more = True
            break
        row = []
        row_clipped = False
        for value in record:
            if value is None:
                row.append(None)
            elif isinstance(value, bytes):
                row_clipped = True
                row.append("[二进制数据已省略]")
            else:
                text = str(value)
                if len(text) > 512:
                    row_clipped = True
                    text = text[:512] + "…"
                row.append(text)
        remaining -= len(json.dumps(row, ensure_ascii=False).encode()) + 2
        if remaining < 0:
            if not rows:
                raise ReportError("单行结果过大，请减少字段。")
            more = True
            break
        rows.append(row)
        clipped |= row_clipped

    next_offset = offset + len(rows)
    return json.dumps({
        "columns": columns, "rows": rows, "offset": offset, "has_more": more,
        "next_offset": next_offset if more and next_offset <= _MAX_OFFSET else None,
        "truncated": clipped,
    }, ensure_ascii=False)
