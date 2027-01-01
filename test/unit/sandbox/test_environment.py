"""命令环境校验和输出脱敏无需启动容器。"""

import pytest

from backend.sandbox.environment import redact_environment, validate_environment


def test_environment_budget_counts_utf8_bytes_separators_and_terminators():
    # 三个单字符键各占 32768 字节，最后一个值恰好填满 128 KiB。
    env = {key: "界" * 10921 + "ab" for key in "ABC"}
    env["D"] = "x" * 32765
    validate_environment(env)
    env["D"] += "x"
    with pytest.raises(ValueError, match="128 KiB"):
        validate_environment(env)


@pytest.mark.parametrize("name", ["hOmE", "Https_Proxy", "pythonPath", "Git_Config_Count", "sandbox_region", "AGENT_stack_url"])
def test_reserved_names_and_prefixes_are_case_insensitive(name):
    with pytest.raises(ValueError, match="系统保留"):
        validate_environment({name: "hidden"})


def test_user_variables_keep_case_whitespace_and_empty_values():
    env = {"home_dir": "  report  ", "My_Path": "", "my_path": "a\nb", "GitHub": "org"}
    validate_environment(env)
    assert env == {"home_dir": "  report  ", "My_Path": "", "my_path": "a\nb", "GitHub": "org"}


def test_redaction_prefers_longest_literal_and_never_remasks_replacements():
    env = {"SHORT": "ab", "LONG": "ab.*[1]", "ALIAS": "ab", "EMPTY": "", "BULLET": "•"}
    output = "first=ab.*[1] second=ab third=abZZ1 done"
    assert redact_environment(output, env) == "first=•••• second=•••• third=••••ZZ1 done"
    assert redact_environment(output, {"EMPTY": ""}) == output
