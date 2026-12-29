"""只使用离线驱动替身，不打开网络连接。"""

import asyncio
import json
import ssl
import sys
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from langchain_core.messages import AIMessage
from langchain_core.utils.function_calling import convert_to_openai_tool
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode
from pydantic import SecretStr

from backend.configs import config
from backend.services.agent_service.base_context import BaseContext
from backend.services.agent_service.buildin.leader import agent as leader
from backend.services.agent_service.buildin.subagents import subagent_graph as sub
from backend.services.extension_service.tools.builtin.mysql import mysql_describe_table, mysql_list_tables, mysql_query, mysql_tools_for
from backend.services.extension_service.tools.mysql_report import ReportError, read_report
from backend.services.extension_service.tools.service import list_tools

SOURCE = {
    "host": "report.invalid", "user": "report_reader", "password": "test-only-secret", "database": "sales",
    "allowed_uids": ["analyst"], "tables": ["orders", "cities"],
}
TOOLS = (mysql_list_tables, mysql_describe_table, mysql_query)


@pytest.fixture(autouse=True)
def driver(monkeypatch):
    monkeypatch.setattr(config, "mysql_report_source", SecretStr(json.dumps(SOURCE)))
    stub = MagicMock()
    monkeypatch.setitem(sys.modules, "pymysql", stub)
    connection = stub.connect.return_value.__enter__.return_value
    setup, result = MagicMock(), MagicMock()
    setup.__iter__.return_value = [("GRANT USAGE ON *.* TO 'reader'",), ("GRANT SELECT ON sales.* TO 'reader'",)]
    result.description = [("id",)]
    result.__iter__.return_value = [(1,), (2,), (3,)]
    connection.cursor.side_effect = lambda *args: result if args else setup
    setup.__enter__.return_value = setup
    result.__enter__.return_value = result
    return SimpleNamespace(connect=stub.connect, connection=connection, setup=setup, result=result)


def invoke(tool, args, *, uid="analyst"):
    # 由 ToolNode 注入真实的运行上下文和调用 ID，直接走离线的工具节点。
    builder = StateGraph(MessagesState, context_schema=BaseContext)
    builder.add_node("tools", ToolNode([tool]))
    builder.add_edge(START, "tools")
    builder.add_edge("tools", END)
    message = AIMessage(content="", tool_calls=[{"name": tool.name, "id": "call-1", "args": args}])
    result = asyncio.run(builder.compile().ainvoke({"messages": [message]}, context=BaseContext(uid=uid)))
    output = result["messages"][-1]
    assert output.tool_call_id == "call-1"
    return output


def test_public_schema_and_graphs_expose_only_authorized_tools(driver, monkeypatch):
    expected = {"mysql_list_tables": set(), "mysql_describe_table": {"table_name"}, "mysql_query": {"sql"}}
    catalog = {item.slug: item for item in list_tools("database")}
    for tool in TOOLS:
        schema = convert_to_openai_tool(tool)["function"]["parameters"]
        assert set(schema["properties"]) == expected[tool.name] | {"limit", "offset"}
        assert {arg.name for arg in catalog[tool.name].args} == set(schema["properties"])
        assert "MYSQL_REPORT_SOURCE" in catalog[tool.name].config_guide
    assert SOURCE["password"] not in str(catalog)
    assert SOURCE["host"] not in str(catalog)
    for module in (leader, sub):
        monkeypatch.setattr(module, "get_mcp_tools", AsyncMock(return_value=[]))
        monkeypatch.setattr(module, "load_chat_model", AsyncMock())
    for agent in (leader.LeaderAgent(), sub.SubAgentGraph()):
        build = AsyncMock()
        monkeypatch.setattr(agent, "_build_agent", build)
        for uid, permitted in (("analyst", set(expected)), ("outsider", set())):
            asyncio.run(agent.get_agent(agent.agent_context(uid=uid)))
            assert {tool.name for tool in build.call_args.kwargs["tools"]} & set(expected) == permitted
    driver.connect.assert_not_called()


@pytest.mark.parametrize("source", ["", "{", "{}", json.dumps({**SOURCE, "tables": []}),
                                    json.dumps({**SOURCE, "database": "mysql"}), json.dumps({**SOURCE, "password": ""})])
def test_malformed_configs_disable_access(monkeypatch, source, driver):
    monkeypatch.setattr(config, "mysql_report_source", SecretStr(source))
    assert not mysql_tools_for("analyst")
    assert invoke(mysql_list_tables, {}).status == "error"
    driver.connect.assert_not_called()


@pytest.mark.parametrize(("tool", "args"), [
    (mysql_list_tables, {}), (mysql_describe_table, {"table_name": "orders"}), (mysql_query, {"sql": "SELECT * FROM orders"}),
])
def test_caller_cannot_supply_uid_or_source(driver, tool, args):
    result = invoke(tool, {**args, "uid": "analyst", "host": "injected.invalid", "runtime": {"context": {"uid": "analyst"}}}, uid="outsider")
    assert result.status == "error"
    assert "未授权" in result.content
    driver.connect.assert_not_called()


@pytest.mark.parametrize(("tool", "args", "expected", "params"), [
    (mysql_list_tables, {}, "information_schema.TABLES", ("sales", "orders", "cities", 3, 2)),
    (mysql_describe_table, {"table_name": "orders"}, "information_schema.COLUMNS", ("sales", "orders", 3, 2)),
])
def test_metadata_scoped_to_exact_database_and_tables(driver, tool, args, expected, params):
    output = invoke(tool, {**args, "limit": 2, "offset": 2})
    statement, values = driver.result.execute.call_args.args
    assert expected in statement and "BINARY TABLE_SCHEMA = %s" in statement
    assert "BINARY TABLE_NAME" in statement and "ORDER BY" in statement
    assert values == params
    assert json.loads(output.content) == {
        "columns": ["id"], "rows": [["1"], ["2"]], "has_more": True, "offset": 2, "next_offset": 4, "truncated": False,
    }


def test_single_table_statement_binds_literals_and_requires_read_only_session(driver):
    sql = (
        "select region, sum(price) as revenue, count(*) as n from `orders` "
        "where city like 'Xi''an%' and price >= -1.23 and region is not null group by region order by revenue desc, region"
    )
    driver.result.description = [("region",), ("revenue",), ("n",)]
    driver.result.__iter__.return_value = [("West", Decimal("12.30"), 2**60)]
    output = invoke(mysql_query, {"sql": sql, "host": "injected.invalid"})
    assert output.status == "success"
    assert json.loads(output.content)["rows"] == [["West", "12.30", str(2**60)]]
    kwargs = driver.connect.call_args.kwargs
    assert kwargs["host"] == SOURCE["host"] and kwargs["database"] == "sales"
    assert not kwargs["local_infile"] and not kwargs["autocommit"]
    assert kwargs["ssl"].verify_mode == ssl.CERT_REQUIRED and kwargs["ssl"].check_hostname
    assert (kwargs["connect_timeout"], kwargs["read_timeout"], kwargs["write_timeout"]) == (3, 6, 3)
    assert [call.args[0] for call in driver.setup.execute.call_args_list] == [
        "SHOW GRANTS", "SET SESSION max_execution_time = 5000, lock_wait_timeout = 5", "START TRANSACTION READ ONLY",
    ]
    assert driver.result.execute.call_args.args == (
        "SELECT `region`, SUM(`price`) AS `revenue`, COUNT(*) AS `n` FROM `orders` "
        "WHERE `city` LIKE %s AND `price` >= %s AND `region` IS NOT NULL GROUP BY `region` "
        "ORDER BY `revenue` DESC, `region` ASC LIMIT %s OFFSET %s",
        ("Xi'an%", Decimal("-1.23"), 21, 0),
    )
    driver.connection.rollback.assert_called_once()


@pytest.mark.parametrize("sql", [
    "UPDATE orders SET price=0", "SELECT * FROM orders; DELETE FROM orders",
    "SELECT * FROM other.orders", "SELECT * FROM Orders", "SELECT * FROM invoices",
    "SELECT * FROM orders UNION SELECT * FROM invoices", "SELECT * FROM orders FOR UPDATE",
    "SELECT * FROM orders INTO OUTFILE 'anything'", "SELECT * FROM orders JOIN cities",
    "SELECT * FROM orders WHERE id = (SELECT id FROM orders)", "SELECT @@version FROM orders",
    "SELECT LOAD_FILE('a') FROM orders", "SELECT SLEEP(1) FROM orders", "SELECT app.fn(id) FROM orders",
    "SELECT * FROM orders /*! INTO OUTFILE 'a' */", "SELECT * FROM orders LIMIT 100000", "SELECT " + "x" * 4096,
])
def test_sql_outside_grammar_never_connects(driver, sql):
    with pytest.raises(ReportError, match="SELECT"):
        asyncio.run(read_report("analyst", limit=2, offset=0, sql=sql))
    driver.connect.assert_not_called()


@pytest.mark.parametrize(("tool", "args"), [
    (mysql_describe_table, {"table_name": "orders`; DROP TABLE orders"}),
    (mysql_describe_table, {"table_name": "invoices"}),
    (mysql_list_tables, {"offset": -1}), (mysql_list_tables, {"offset": 10001}),
    (mysql_list_tables, {"limit": 51}), (mysql_list_tables, {"limit": 0}),
])
def test_invalid_pagination_and_tables_do_not_connect(driver, tool, args):
    assert invoke(tool, args).status == "error"
    driver.connect.assert_not_called()


@pytest.mark.parametrize("grants", [
    ["GRANT SELECT, UPDATE ON sales.* TO reader"],
    ["GRANT SELECT ON sales.* TO reader", "GRANT reader_role TO reader"],
    ["GRANT SELECT ON sales.* TO reader WITH GRANT OPTION"],
    ["GRANT USAGE ON *.* TO reader"],
])
def test_non_read_only_grants_stop_before_query(driver, grants):
    driver.setup.__iter__.return_value = [(grant,) for grant in grants]
    result = invoke(mysql_list_tables, {})
    assert result.status == "error" and "只读" in result.content
    driver.result.execute.assert_not_called()
    driver.connect.return_value.__exit__.assert_called_once()


@pytest.mark.parametrize(("error", "message"), [(RuntimeError(3024, "private"), "超时"), (TimeoutError(), "超时"),
                                                (RuntimeError("private", SOURCE["password"]), "查询失败")])
def test_sql_error_or_timeout_is_safe_and_closes_connection(driver, error, message):
    driver.result.execute.side_effect = error
    result = invoke(mysql_query, {"sql": "SELECT * FROM orders"})
    assert result.status == "error" and message in result.content
    assert "private" not in result.content and SOURCE["password"] not in result.content
    driver.connection.rollback.assert_called_once()
    driver.connect.return_value.__exit__.assert_called_once()


def test_result_limits_preserve_null_and_resume_after_last_included_row(driver):
    driver.result.description = [("text",), ("optional",), ("blob",)]
    driver.result.__iter__.return_value = [("文" * 600, None, b"secret")] * 50
    result = invoke(mysql_query, {"sql": "SELECT * FROM orders", "offset": 9, "limit": 50})
    page = json.loads(result.content)
    assert len(result.content.encode()) <= 24 * 1024 and page["truncated"]
    assert page["has_more"] and page["next_offset"] == 9 + len(page["rows"])
    assert 0 < len(page["rows"]) < 50
    assert page["rows"][0] == ["文" * 512 + "…", None, "[二进制数据已省略]"]


def test_oversized_first_row_fails_without_a_non_advancing_cursor(driver):
    driver.result.description = [("large",)] * 32
    driver.result.__iter__.return_value = [("文" * 512,) * 32]
    result = invoke(mysql_query, {"sql": "SELECT * FROM orders"})
    assert result.status == "error" and "单行结果过大" in result.content


def test_empty_query_preserves_columns_and_does_not_invent_a_continuation(driver):
    driver.result.description = [("count",)]
    driver.result.__iter__.return_value = []
    result = invoke(mysql_query, {"sql": "SELECT count FROM orders"})
    assert json.loads(result.content) == {
        "columns": ["count"], "rows": [], "offset": 0, "has_more": False, "next_offset": None, "truncated": False,
    }


def test_wide_tables_are_rejected_and_last_offset_has_no_unusable_next_page(driver):
    result = invoke(mysql_query, {"sql": "SELECT * FROM orders", "offset": 10000, "limit": 1})
    page = json.loads(result.content)
    assert page["has_more"] and page["next_offset"] is None
    driver.result.description = [("id",)] * 33
    assert invoke(mysql_query, {"sql": "SELECT * FROM orders"}).status == "error"
