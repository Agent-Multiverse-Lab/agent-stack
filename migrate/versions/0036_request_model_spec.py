"""冻结请求配置，并统一会话、Run 与 Agent 的模型标识键。"""

import sqlalchemy as sa
from alembic import op

revision = "0036_request_model_spec"
down_revision = "0035_drop_satellite_tables"
branch_labels = None
depends_on = None


_MODEL_CONFIG_COLUMNS = (
    ("conversation", "conversation_metadata"),
    ("agent_run", "run_metadata"),
    ("agent", "agent_config"),
)


def _rename_model_key(source: str, target: str) -> None:
    for table, column in _MODEL_CONFIG_COLUMNS:
        op.execute(
            f"""
            UPDATE {table}
            SET {column} = (
                (CAST({column} AS jsonb) - '{source}')
                || jsonb_build_object(
                    '{target}',
                    COALESCE(
                        CAST({column} AS jsonb) -> '{target}',
                        CAST({column} AS jsonb) -> '{source}'
                    )
                )
            )::json
            WHERE CAST({column} AS jsonb) ? '{source}'
            """
        )


def upgrade() -> None:
    # 旧请求没有提交时配置，不能从当前会话反推；只取消尚未进入 Run 的排队输入。
    # 保留 Message、附件引用与 RustFS 对象，避免触碰既有执行历史。
    op.execute(
        """
        UPDATE message AS input
        SET status = 'cancelled'
        WHERE input.status = 'queued'
          AND input.agent_run_id IS NULL
          AND EXISTS (
              SELECT 1
              FROM agent_run_request AS request
              WHERE request.trigger_message_id = input.id
                AND request.status = 'queued'
                AND NOT EXISTS (
                    SELECT 1
                    FROM agent_run AS run
                    WHERE run.request_id = request.request_id
                       OR run.trigger_message_id = input.id
                       OR run.output_message_id = input.id
                )
          )
        """
    )
    op.execute("DELETE FROM agent_run_request")
    op.add_column(
        "agent_run_request",
        sa.Column(
            "agent_request_config", sa.JSON(), nullable=False,
            comment="首次提交时冻结的 Agent 请求配置",
        ),
    )
    _rename_model_key("model", "model_spec")


def downgrade() -> None:
    # 已清理的旧请求及其排队状态不重建。
    _rename_model_key("model_spec", "model")
    op.drop_column("agent_run_request", "agent_request_config")
