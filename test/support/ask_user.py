"""共享提问工具，避免导入完整应用。"""

import runpy

from test import PROJECT_ROOT

# 单独加载工具定义，避免导入 LeaderAgent 时加载模型、数据库和其他服务。
ask_user = runpy.run_path(str(PROJECT_ROOT / "backend/services/extension_service/tools/builtin/ask_user.py"))["ask_user"]

QUESTIONS = [
    {"question_id": "database", "question": "请选择数据库", "options": [
        {"label": "PostgreSQL", "value": "postgresql"}, {"label": "SQLite", "value": "sqlite"}]},
    {"question_id": "environment", "question": "请选择环境", "options": [
        {"label": "本地部署", "value": "local"}, {"label": "云端部署", "value": "cloud"}]},
]
ANSWERS = {"database": "postgresql", "environment": "local"}
