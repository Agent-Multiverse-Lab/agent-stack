"""只从允许的文法生成 SQL。用户提供的 SQL 片段不直接提交给驱动。"""

import re
from decimal import Decimal

IDENTIFIER = r"[A-Za-z_][A-Za-z0-9_]{0,63}"
_TOKEN = re.compile(
    rf"\s+|{IDENTIFIER}|`{IDENTIFIER}`|'(?:[^'\\\x00]|'')*'|-?[0-9]+(?:\.[0-9]+)?|<=|>=|<>|!=|[=<>(),*]"
)


class InvalidSelect(ValueError):
    """不支持的查询或未授权的表。"""


def compile_select(sql: str, tables: list[str]) -> tuple[str, list]:
    """重建单表查询，分页由调用端统一添加。"""
    if not 1 <= len(sql) <= 4096:
        raise InvalidSelect
    tokens = []
    position = 0
    while position < len(sql):
        token = _TOKEN.match(sql, position)
        if not token:
            raise InvalidSelect
        if not token[0].isspace():
            tokens.append(token[0])
        position = token.end()

    index = 0

    def take() -> str:
        nonlocal index
        if index == len(tokens):
            raise InvalidSelect
        index += 1
        return tokens[index - 1]

    def accept(*choices: str) -> str:
        if index < len(tokens) and tokens[index].upper() in choices:
            return take().upper()
        return ""

    def expect(keyword: str) -> None:
        if not accept(keyword):
            raise InvalidSelect

    def identifier() -> str:
        name = take().strip("`")
        if not re.fullmatch(IDENTIFIER, name):
            raise InvalidSelect
        return f"`{name}`"

    def column() -> str:
        has_arguments = index + 1 < len(tokens) and tokens[index + 1] == "("
        if has_arguments and (aggregate := accept("COUNT", "MIN", "MAX", "SUM", "AVG")):
            expect("(")
            field = (accept("*") if aggregate == "COUNT" else "") or identifier()
            expect(")")
            expression = f"{aggregate}({field})"
        else:
            expression = identifier()
        if accept("AS"):
            expression += " AS " + identifier()
        return expression

    expect("SELECT")
    if accept("*"):
        columns = ["*"]
    else:
        columns = [column()]
        while accept(","):
            columns.append(column())
        if len(columns) > 32:
            raise InvalidSelect
    expect("FROM")
    table = identifier()
    if table[1:-1] not in tables:
        raise InvalidSelect
    statement = f"SELECT {', '.join(columns)} FROM {table}"
    params = []

    if accept("WHERE"):
        conditions = []
        while True:
            field = identifier()
            if accept("IS"):
                negate = bool(accept("NOT"))
                expect("NULL")
                conditions.append(field + (" IS NOT NULL" if negate else " IS NULL"))
            else:
                op = accept("=", "<>", "!=", "<", "<=", ">", ">=", "LIKE")
                value = take()
                if not op:
                    raise InvalidSelect
                if value.startswith("'"):
                    params.append(value[1:-1].replace("''", "'"))
                elif value[0] in "-0123456789" and len(value) <= 65:
                    params.append(Decimal(value))
                else:
                    raise InvalidSelect
                conditions.append(f"{field} {op} %s")
            if not accept("AND"):
                break
        statement += " WHERE " + " AND ".join(conditions)

    if accept("GROUP"):
        expect("BY")
        statement += " GROUP BY " + identifier()
        while accept(","):
            statement += ", " + identifier()
    if accept("ORDER"):
        expect("BY")
        order = []
        while True:
            field = identifier()
            direction = accept("ASC", "DESC") or "ASC"
            order.append(f"{field} {direction}")
            if not accept(","):
                break
        statement += " ORDER BY " + ", ".join(order)
    if index != len(tokens):
        raise InvalidSelect
    return statement, params
