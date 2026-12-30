#!/usr/bin/env bash
# 与 CI 的 service containers 对应，每次运行独占一个 Compose 项目。
set -euo pipefail
cd "$(dirname "$0")/../../.."
if [[ -e .env ]]; then echo '请使用无 .env 的独立测试目录' >&2; exit 2; fi
unset UV_ENV_FILE
export UV_NO_ENV_FILE=1
if [[ -f test/.env.test && "${AGENT_STACK_TEST_ENV_LOADED:-}" != 1 ]]; then
  exec uv run --no-sync python -m test.support.suite_environment test_isolated.sh "$@"
fi
suite=${1:-}
case "$suite" in
  services|integration|e2e-api|storage|performance|browser) ;;
  provider)
    : "${TEST_PROVIDER_API_KEY:?Set a dedicated test key}"
    : "${TEST_PROVIDER_MODEL:?Set the provider test model}"
    : "${TEST_PROVIDER_BASE_URL:?Set the provider test endpoint}"
    ;;
  *) echo "Usage: bash $0 services|integration|e2e-api|storage|performance|browser|provider" >&2; exit 2 ;;
esac

# 自动环境只使用本次启动的容器。显式自备服务走 test_backend.sh。
unset RUN_KNOWLEDGE_STORAGE_TEST SANDBOX_TEST_MINIO_PORT SANDBOX_TEST_MINIO_USER SANDBOX_TEST_MINIO_PASSWORD
unset KNOWLEDGE_TEST_CHAT_URL KNOWLEDGE_TEST_EMBEDDING_URL
TEST_POSTGRES_PASSWORD=$(openssl rand -hex 24)
project="agent-test-$(openssl rand -hex 10)"
export TEST_POSTGRES_PASSWORD
compose=(docker compose --env-file /dev/null -p "$project" -f test/support/compose.test.yml)
trap '"${compose[@]}" down --volumes' EXIT
"${compose[@]}" up -d --wait --wait-timeout 90
pg=$("${compose[@]}" port postgres 5432)
redis=$("${compose[@]}" port redis 6379)
export SANDBOX_TEST_POSTGRES_URL="postgresql+asyncpg://ci:$TEST_POSTGRES_PASSWORD@$pg/agent_test"
export SANDBOX_TEST_REDIS_URL="redis://$redis/1"
if [[ "$suite" == storage ]]; then
  bash .github/workflows/scripts/test_storage.sh
else
  bash .github/workflows/scripts/test_backend.sh "$suite"
fi
