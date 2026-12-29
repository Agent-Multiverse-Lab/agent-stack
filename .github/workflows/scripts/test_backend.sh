#!/usr/bin/env bash
# 按目录选择测试。CI 运行 offline、services 和 e2e-api，本机知识库存储按需启用。
set -euo pipefail
cd "$(dirname "$0")/../../.."

suite=${1:-}
args=(-q -rs --tb=short)
if [[ "$suite" != e2e && "$suite" != e2e-api ]]; then
  export TAVILY_API_KEY=offline-test HF_HUB_OFFLINE=1
fi

case "$suite" in
  unit|offline)
    export REDIS_URL=redis://127.0.0.1:6379/0
    if [[ "$suite" == unit ]]; then
      exec uv run --no-sync python -m pytest "${args[@]}" test/unit
    fi
    export COVERAGE_FILE="${RUNNER_TEMP:-.pytest_cache}/.coverage"
    mkdir -p "$(dirname "$COVERAGE_FILE")"
    uv run --no-sync coverage run --source=backend -m pytest "${args[@]}" \
      test --ignore=test/integration/services --ignore=test/e2e
    uv run --no-sync coverage report --skip-empty
    if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
      echo "后端离线测试行覆盖率 $(uv run --no-sync coverage report --format=total)%" >> "$GITHUB_STEP_SUMMARY"
    fi
    exit 0
    ;;
  integration|services)
    : "${SANDBOX_TEST_POSTGRES_URL:?Set an isolated postgresql+asyncpg URL}"
    : "${SANDBOX_TEST_REDIS_URL:?Set an isolated Redis URL}"
    export RUN_DOCKER_SANDBOX_TEST=1 RUN_MIGRATION_TEST=1 RUN_REQUEST_DISPATCH_TEST=1
    export DATABASE_URL="$SANDBOX_TEST_POSTGRES_URL" REDIS_URL="$SANDBOX_TEST_REDIS_URL"
    export AGENT_STACK_SCHEMA_TEST_POSTGRES_URL="${DATABASE_URL/postgresql+asyncpg:/postgresql+psycopg:}"
    target=test/integration
    if [[ "$suite" == services ]]; then
      target=test/integration/services
    fi
    # 本机存储、向量模型和聊天模型按各自的配置选入。
    storage_suite=test/integration/services/test_knowledge_storage.py::LocalKnowledgeStorageTests
    # 其余用例（包括 Office 预览）仍必须实际执行，跳过即失败。
    if [[ "${RUN_KNOWLEDGE_STORAGE_TEST:-}" != 1 ]]; then
      args+=(
        "--deselect=$storage_suite::"
        --deselect=test/integration/services/test_knowledge_workbench.py::WorkbenchTests::test_local_storage_roundtrip
      )
    else
      if [[ -z "${KNOWLEDGE_TEST_EMBEDDING_URL:-}" ]]; then
        args+=("--deselect=$storage_suite::test_embedding_")
      fi
      if [[ -z "${KNOWLEDGE_TEST_CHAT_URL:-}" ]]; then
        args+=("--deselect=$storage_suite::test_chat_")
      fi
    fi
    ;;
  e2e-api)
    : "${SANDBOX_TEST_POSTGRES_URL:?Set an isolated PostgreSQL URL with CREATEDB permission}"
    : "${SANDBOX_TEST_REDIS_URL:?Set an isolated Redis URL}"
    export HF_HUB_OFFLINE=1
    target=test/e2e/api
    ;;
  e2e)
    : "${AGENT_STACK_SMOKE_TOKEN:?Set a test account token}"
    : "${AGENT_STACK_SMOKE_MODEL_SPEC:?Set the provider_id:model_id of an enabled test model}"
    target=test/e2e
    args+=(--ignore=test/e2e/api)
    ;;
  *)
    echo "Usage: bash $0 unit|integration|e2e-api|e2e|offline|services" >&2
    exit 2
    ;;
esac

# 真实服务和 E2E 必须实际运行。pytest 默认允许跳过用例且仍返回成功。
report=$(mktemp)
trap 'rm -f "$report"' EXIT
uv run --no-sync python -m pytest "${args[@]}" --junitxml="$report" "$target"
uv run --no-sync python - "$report" <<'PY'
import sys
from xml.etree import ElementTree

skipped = [case.get("name") for case in ElementTree.parse(sys.argv[1]).iter("testcase") if case.find("skipped") is not None]
if skipped:
    sys.exit(f"Skipped tests: {skipped}")
PY
