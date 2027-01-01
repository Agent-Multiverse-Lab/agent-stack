"""让浏览器使用与 API E2E 相同的临时账号和服务边界。"""

import os
import subprocess


def test_browser_session_roundtrip(api_url):
    # 前端只通过临时 HTTP 端口访问 API，不需要数据库、对象存储和模型的凭据。
    allowed = (
        "PATH",
        "HOME",
        "LANG",
        "LC_ALL",
        "TMPDIR",
        "CI",
        "PLAYWRIGHT_BROWSERS_PATH",
        "PLAYWRIGHT_JUNIT_OUTPUT_FILE",
    )
    env = {key: os.environ[key] for key in allowed if key in os.environ}
    subprocess.run(
        ["npm", "run", "test:browser:api"],
        cwd="frontend",
        env={**env, "BROWSER_TEST_API_URL": api_url},
        check=True,
        timeout=180,
    )
