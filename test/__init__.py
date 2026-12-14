"""让测试间的 test.* 导入始终指向本仓库，避免与 Python 标准库测试包重名。"""

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
