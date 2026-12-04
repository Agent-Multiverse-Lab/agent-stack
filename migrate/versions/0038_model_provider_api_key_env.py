"""分离供应商明文密钥与环境变量名，搬迁明确的内置旧配置。"""

import sqlalchemy as sa
from alembic import op

revision = "0038_model_provider_api_key_env"
down_revision = "0037_request_dispatch_lifecycle"
branch_labels = None
depends_on = None

_BUILTIN_ENV_NAMES = {
    "deepseek": "DEEPSEEK_API_KEY",
    "dashscope": "DASHSCOPE_API_KEY",
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "gemini": "GEMINI_API_KEY",
}


def upgrade() -> None:
    op.add_column(
        "model_provider",
        sa.Column(
            "api_key_env", sa.String(128), nullable=False, server_default="",
            comment="API 密钥环境变量名",
        ),
    )
    table = sa.table(
        "model_provider",
        sa.column("provider_id", sa.String()),
        sa.column("api_key", sa.String()),
        sa.column("api_key_env", sa.String(128)),
    )
    for provider_id, env_name in _BUILTIN_ENV_NAMES.items():
        op.get_bind().execute(
            table.update()
            .where(table.c.provider_id == provider_id, table.c.api_key == env_name)
            .values(api_key="", api_key_env=env_name)
        )
    if op.get_bind().dialect.name != "sqlite":
        op.alter_column("model_provider", "api_key", existing_type=sa.String(), comment="API 密钥")


def downgrade() -> None:
    table = sa.table(
        "model_provider",
        sa.column("api_key", sa.String()),
        sa.column("api_key_env", sa.String(128)),
    )
    connection = op.get_bind()
    conflicting = connection.execute(
        sa.select(sa.literal(1)).select_from(table).where(
            table.c.api_key != "", table.c.api_key_env != "",
            table.c.api_key != table.c.api_key_env,
        ).limit(1)
    ).first()
    if conflicting:
        raise RuntimeError("同一供应商同时配置了密钥和环境变量名，请先选择保留其中一个再降级")
    connection.execute(
        table.update().where(table.c.api_key == "").values(api_key=table.c.api_key_env)
    )
    op.drop_column("model_provider", "api_key_env")
    if connection.dialect.name != "sqlite":
        op.alter_column(
            "model_provider", "api_key", existing_type=sa.String(), comment="API 密钥或环境变量名"
        )
