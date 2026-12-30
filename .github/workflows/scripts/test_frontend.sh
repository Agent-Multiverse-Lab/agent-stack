#!/usr/bin/env bash
# 将浏览器和组件测试的原始报告保存在临时文件中，上传前移除日志及失败详情。
set -euo pipefail
cd "$(dirname "$0")/../../../frontend"
: "${TEST_REPORT_DIR:?Specify a test report directory}"
report=$(mktemp)
trap 'rm -f "$report"' EXIT
rc=0
case "${1:-}" in
  vitest)
    npm test -- --reporter=default --reporter=junit --outputFile.junit="$report" || rc=$?
    ;;
  playwright)
    PLAYWRIGHT_JUNIT_OUTPUT_FILE="$report" npm run test:browser -- --reporter=list,junit || rc=$?
    ;;
  *) exit 2 ;;
esac
if [[ -s "$report" ]]; then
  python3 ../.github/workflows/scripts/test_results.py "$1" "$report"
else
  echo "Missing $1 report" >&2
  exit 1
fi
exit "$rc"
