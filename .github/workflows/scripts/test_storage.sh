#!/usr/bin/env bash
# 每次使用新项目名和随机端口，仅清理该项目的临时容器与匿名卷。
set -euo pipefail
cd "$(dirname "$0")/../../.."
if [[ -e .env ]]; then echo '请使用无 .env 的独立测试目录' >&2; exit 2; fi
unset UV_ENV_FILE
export UV_NO_ENV_FILE=1
if [[ -f test/.env.test && "${AGENT_STACK_TEST_ENV_LOADED:-}" != 1 ]]; then
  exec uv run --no-sync python -m test.support.suite_environment test_storage.sh "$@"
fi
: "${SANDBOX_TEST_POSTGRES_URL:?Set an isolated PostgreSQL URL}"
: "${SANDBOX_TEST_REDIS_URL:?Set an isolated Redis URL}"
# 自动启动模式只使用本次的存储与指定的测试数据库，忽略本地单独运行时的覆盖参数。
unset SANDBOX_TEST_MINIO_PORT SANDBOX_TEST_MINIO_USER SANDBOX_TEST_MINIO_PASSWORD
unset TASK_TEST_POSTGRES_URL MILVUS_DB_NAME MILVUS NEO4J
STORAGE_TEST_SECRET=$(openssl rand -hex 16)
export STORAGE_TEST_SECRET
compose=(docker compose --env-file /dev/null -p "storage-$(openssl rand -hex 8)"
         -f test/support/compose.milvus.yml -f test/support/compose.storage.yml)
trap '"${compose[@]}" down --volumes' EXIT
"${compose[@]}" up -d --wait --wait-timeout 150
MILVUS_URI="http://$("${compose[@]}" port milvus 19530)"
NEO4J_URI="bolt://$("${compose[@]}" port neo4j 7687)"
MINIO_ENDPOINT=$("${compose[@]}" port rustfs 9000)
export MILVUS_URI NEO4J_URI MINIO_ENDPOINT MILVUS_TOKEN="" NEO4J_USER=neo4j NEO4J_PASSWORD="$STORAGE_TEST_SECRET"
export MINIO_ACCESS_KEY=teststorage MINIO_SECRET_KEY="$STORAGE_TEST_SECRET" MINIO_SECURE=false
# 真模型仅由显式配置本机模型的 storage 入口运行。
unset KNOWLEDGE_TEST_CHAT_URL KNOWLEDGE_TEST_EMBEDDING_URL
curl --noproxy "*" --retry 20 --retry-delay 1 --retry-connrefused --max-time 3 -fsS "http://$MINIO_ENDPOINT/health"
bash .github/workflows/scripts/test_backend.sh storage
