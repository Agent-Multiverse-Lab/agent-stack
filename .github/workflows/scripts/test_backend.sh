#!/usr/bin/env bash
# 默认运行不使用外部模型的套件。需要真实模型的 e2e 单独指定。
set -euo pipefail
cd "$(dirname "$0")/../../.."

suite=${1:-}
if [[ -e .env && "$suite" != unit && "$suite" != offline && "$suite" != e2e ]]; then
  echo '请使用无 .env 的独立测试目录' >&2
  exit 2
fi
unset UV_ENV_FILE
export UV_NO_ENV_FILE=1
if [[ -f test/.env.test && "${AGENT_STACK_TEST_ENV_LOADED:-}" != 1 ]]; then
  exec uv run --no-sync python -m test.support.suite_environment test_backend.sh "$@"
fi
args=(-q -rs --tb=short --durations=15 --durations-min=1)
target=()
python=(uv run --no-sync python)
runner=(-m pytest)

case "$suite" in
  unit)
    target=(test/unit)
    ;;
  offline)
    export COVERAGE_FILE="${RUNNER_TEMP:-.pytest_cache}/.coverage"
    mkdir -p "$(dirname "$COVERAGE_FILE")"
    runner=(-m coverage run --source=backend -m pytest)
    target=(test --ignore=test/integration/services --ignore=test/e2e)
    ;;
  integration|services|storage|e2e-api|performance|browser|provider)
    : "${SANDBOX_TEST_POSTGRES_URL:?Set an isolated PostgreSQL URL}"
    : "${SANDBOX_TEST_REDIS_URL:?Set an isolated Redis URL}"
    ;;
  e2e)
    : "${AGENT_STACK_SMOKE_BASE_URL:?Set an explicit deployed test API URL}"
    : "${AGENT_STACK_SMOKE_TOKEN:?Set a test account token}"
    : "${AGENT_STACK_SMOKE_MODEL_SPEC:?Set the provider_id:model_id of an enabled test model}"
    target=(test/e2e --ignore=test/e2e/api)
    ;;
  *)
    echo "Usage: bash $0 unit|offline|integration|services|storage|e2e-api|performance|browser|provider|e2e" >&2
    exit 2
    ;;
esac

storage_suite=test/integration/services/test_knowledge_storage.py::LocalKnowledgeStorageTests
roundtrip=test/integration/services/test_knowledge_workbench.py::WorkbenchTests::test_local_storage_roundtrip
case "$suite" in
  provider)
    : "${TEST_PROVIDER_API_KEY:?Set a dedicated test key}"
    : "${TEST_PROVIDER_BASE_URL:?Set the provider test endpoint}"
    : "${TEST_PROVIDER_MODEL:?Set the provider test model}"
    args+=(--show-capture=no)
    target=(test/e2e/api/provider.py)
    ;;
  e2e-api) target=(test/e2e/api --ignore=test/e2e/api/test_knowledge.py) ;;
  performance|browser) target=("test/e2e/api/$suite.py") ;;
  storage)
    export RUN_KNOWLEDGE_STORAGE_TEST=1
    target=("$storage_suite" "$roundtrip" test/e2e/api/test_knowledge.py)
    ;;
  integration|services)
    target=(test/integration)
    if [[ "$suite" == services ]]; then target=(test/integration/services); fi
    ;;
esac

if [[ "$suite" == integration || "$suite" == services || "$suite" == storage ]]; then
  if [[ "${RUN_KNOWLEDGE_STORAGE_TEST:-}" != 1 ]]; then
    args+=("--deselect=$storage_suite::" "--deselect=$roundtrip")
  else
    : "${MILVUS_URI:?Set an isolated Milvus URI}"
    : "${NEO4J_URI:?Set an isolated Neo4j URI}"
    : "${MINIO_ENDPOINT:?Set an isolated RustFS endpoint}"
    if [[ -z "${KNOWLEDGE_TEST_EMBEDDING_URL:-}" ]]; then args+=("--deselect=$storage_suite::test_embedding_"); fi
    if [[ -z "${KNOWLEDGE_TEST_CHAT_URL:-}" ]]; then args+=("--deselect=$storage_suite::test_chat_"); fi
  fi
fi

# 原始 XML 可能包含凭据和用户输入，只保留脱敏的结果、耗时和显式排除项。
report=$(mktemp)
trap 'rm -f "$report"' EXIT
rc=0
AGENT_STACK_TEST_SUITE="$suite" "${python[@]}" "${runner[@]}" "${args[@]}" --junitxml="$report" "${target[@]}" || rc=$?
if [[ -s "$report" ]]; then
  "${python[@]}" .github/workflows/scripts/test_results.py "$suite" "$report" "${args[@]}" "${target[@]}"
elif [[ "$rc" == 0 ]]; then
  echo "Missing pytest report" >&2
  exit 1
fi
if [[ "$rc" != 0 ]]; then exit "$rc"; fi
if [[ "$suite" == offline ]]; then
  "${python[@]}" -m coverage report --skip-empty
  if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
    echo "后端离线测试行覆盖率 $("${python[@]}" -m coverage report --format=total)%" >> "$GITHUB_STEP_SUMMARY"
  fi
fi
