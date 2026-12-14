#!/usr/bin/env bash
# 默认发现所有后端测试。使用真实服务的文件只在 integration 中运行。
set -euo pipefail
cd "$(dirname "$0")/../../.."
integration=(
  test/test_sandbox_docker.py
  test/test_agent_run_execution_schema.py
  test/test_agent_run_request_dispatch.py
  test/test_agent_run_created_by_migration.py
  test/integration/test_skill_postgres.py
)
export TAVILY_API_KEY=offline-test HF_HUB_OFFLINE=1

case "${1:-}" in
  offline)
    # #19 仅排除清单中的知识库用例，保留同文件内的其他测试。
    export REDIS_URL=redis://127.0.0.1:6379/0
    export COVERAGE_FILE="${RUNNER_TEMP:-.pytest_cache}/.coverage"
    mkdir -p "$(dirname "$COVERAGE_FILE")"
    uv run --no-sync coverage run --source=backend -m pytest -q -rs --tb=short test \
      "${integration[@]/#/--ignore=}" @.github/workflows/scripts/known-failures.txt
    uv run --no-sync coverage report --skip-empty
    if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
      echo "后端离线测试行覆盖率 $(uv run --no-sync coverage report --format=total)%" >> "$GITHUB_STEP_SUMMARY"
    fi
    ;;
  integration)
    : "${SANDBOX_TEST_POSTGRES_URL:?Set an isolated postgresql+asyncpg URL}"
    : "${SANDBOX_TEST_REDIS_URL:?Set an isolated Redis URL}"
    export RUN_DOCKER_SANDBOX_TEST=1 RUN_MIGRATION_TEST=1 RUN_REQUEST_DISPATCH_TEST=1
    export DATABASE_URL="$SANDBOX_TEST_POSTGRES_URL" REDIS_URL="$SANDBOX_TEST_REDIS_URL"
    export AGENT_STACK_SCHEMA_TEST_POSTGRES_URL="${DATABASE_URL/postgresql+asyncpg:/postgresql+psycopg:}"
    report=$(mktemp)
    trap 'rm -f "$report"' EXIT
    uv run --no-sync python -m pytest -q -rs --tb=short --junitxml="$report" "${integration[@]}"
    # 即使 pytest 对 skip 返回成功，集成检查也必须实际启动服务并运行全部用例。
    uv run --no-sync python - "$report" <<'PY'
import sys
from xml.etree import ElementTree

skipped = [case.get("name") for case in ElementTree.parse(sys.argv[1]).iter("testcase") if case.find("skipped") is not None]
if skipped:
    sys.exit(f"Skipped integration tests: {skipped}")
PY
    ;;
  *)
    echo "Usage: bash $0 offline|integration" >&2
    exit 2
    ;;
esac
