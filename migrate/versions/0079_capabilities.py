"""汇合知识库授权、工具、集成、登录与用户设置的独立迁移。"""

import sqlalchemy as sa
from alembic import op

revision = "0079_capabilities"
down_revision = (
    "0063_knowledge_mcp",
    "0064_skill_tool_receipts",
    "0065_personal_mcp",
    "0066_api_apps",
    "0067_personal_api_keys",
    "0070_agent_env",
    "0071_departments",
    "0072_sandbox_settings",
    "0073_web_search_settings",
    "0078_user_memory",
)
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    # 各分支可独立升级。已组合使用的密钥、回执、偏好如有数据，不做隐式清空。
    db = op.get_bind()
    for name in (
        "knowledge_mcp_key", "skill_tool_receipt", "personal_mcp", "api_application", "personal_api_key",
        "agent_environment", "sandbox_operation", "sandbox_settings",
        "web_search_settings", "user_memory",
    ):
        if db.scalar(sa.select(sa.literal(1)).select_from(sa.table(name)).limit(1)):
            raise RuntimeError(f"请先备份并处理 {name} 中的数据，再降级。")
