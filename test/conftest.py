"""pytest 直接运行时也应在收集测试、导入 backend 前隔离业务配置。"""

import os
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from test import PROJECT_ROOT
from test.support.suite_environment import SERVICE_SUITES, environment, load_backend_settings, with_test_defaults


def _selected_suite(args):
    suite = os.environ.get("AGENT_STACK_TEST_SUITE", "direct")
    if suite != "direct" or not args:
        return suite, suite
    tests = PROJECT_ROOT / "test"
    paths = [Path(arg.split("::")[0]).resolve() for arg in args]
    # 只有明确选中在线测试文件时才传入相应的测试密钥。
    if len(paths) == 1:
        selected = {
            tests / "e2e/api/provider.py": "provider",
            tests / "e2e/api/performance.py": "performance",
            tests / "e2e/api/browser.py": "browser",
            tests / "e2e/api/test_worker_replay.py": "e2e-api",
            tests / "e2e/api": "e2e-api",
            tests / "e2e/test_leader_agent_stream.py": "e2e",
            tests / "integration/extension/test_vision_mcp.py": "vision",
        }.get(paths[0])
        if selected:
            return selected, selected
    if all(p.is_relative_to(tests / "unit") for p in paths):
        return "unit", "unit"
    # 直接选服务用例可读取专用连接，仍由调用方决定是否启动迁移等任务。
    if all(p.is_relative_to(tests / "integration/services") for p in paths):
        return "direct", "services"
    if all(p.is_relative_to(tests / "e2e/api") for p in paths):
        return "direct", "e2e-api"
    return "direct", "direct"


def pytest_configure(config):
    suite, inputs = _selected_suite(config.args)
    if inputs in SERVICE_SUITES and (Path(".env").exists() or (PROJECT_ROOT / ".env").exists()):
        raise pytest.UsageError("请使用无 .env 的独立测试目录")

    temporary = TemporaryDirectory(prefix="agent-test-")
    config.add_cleanup(temporary.cleanup)
    original = dict(os.environ)
    isolated = environment(suite, with_test_defaults(inputs, original), temporary.name)

    def restore():
        os.environ.clear()
        os.environ.update(original)

    config.add_cleanup(restore)
    os.environ.clear()
    os.environ.update(isolated)
    load_backend_settings()
