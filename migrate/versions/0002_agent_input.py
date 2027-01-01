"""原始输入独立保存，消费时才写正式消息。"""

import sqlalchemy as sa
from alembic import op

revision = "0002_agent_input"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.rename_table("agent_run_request", "agent_input")
    for suffix in ("thread_id", "dispatched_run_id", "thread_queued"):
        op.execute(f"ALTER INDEX ix_agent_run_request_{suffix} RENAME TO ix_agent_input_{suffix}")
    op.execute("ALTER INDEX uq_agent_run_request_one_queued_steer_per_thread RENAME TO uq_agent_input_one_queued_steer_per_thread")
    op.execute("ALTER TABLE agent_input RENAME CONSTRAINT fk_agent_run_request_dispatched_run TO fk_agent_input_dispatched_run")
    op.create_foreign_key("fk_agent_input_session", "agent_input", "agent_session", ["thread_id"], ["thread_id"], ondelete="CASCADE")
    op.alter_column("agent_input", "status", server_default="queued")
    # 消息引用的输入标识与输入、执行段等长，避免接收成功后因截断而无法消费。
    op.alter_column("message", "request_id", type_=sa.String(128))
    op.add_column("agent_input", sa.Column("content", sa.Text()))
    op.add_column("agent_input", sa.Column("image_content", sa.Text()))
    op.add_column("agent_input", sa.Column("message_type", sa.String(30)))
    op.add_column("agent_input", sa.Column("msg_metadata", sa.JSON()))

    # 按用户和会话核对来源。缺失或跨会话引用会在设置 NOT NULL 时中止升级。
    op.execute("""
        UPDATE agent_input i SET content = m.content, image_content = m.image_content,
            message_type = COALESCE(m.message_type, 'text'), msg_metadata = m.msg_metadata
        FROM message m JOIN agent_session s ON s.id = m.agent_session_id
        WHERE m.id = i.trigger_message_id AND m.role = 'user'
          AND s.uid = i.uid AND s.thread_id = i.thread_id
    """)
    # 旧消息的附件关联已按首次出现去重，使用实际顺序回填待消费输入。
    op.execute("""
        UPDATE agent_input i SET msg_metadata = jsonb_set(
            i.msg_metadata::jsonb, '{attachment_file_ids}', files.ids
        )::json
        FROM (
            SELECT ma.message_id, jsonb_agg(a.file_id ORDER BY ma.position) AS ids
            FROM message_attachment ma JOIN attachment a ON a.id = ma.attachment_id
            GROUP BY ma.message_id
        ) files
        WHERE i.trigger_message_id = files.message_id AND i.status = 'queued'
    """)
    for column in ("content", "message_type", "msg_metadata"):
        op.alter_column("agent_input", column, nullable=False)

    # 先断开旧的级联外键，再清理可证明从未消费的占位行。保留已执行记录和附件原件。
    op.execute("""
        CREATE TEMP TABLE unconsumed_input_messages ON COMMIT DROP AS
        SELECT m.id FROM message m JOIN agent_input i ON i.trigger_message_id = m.id
        WHERE i.dispatched_run_id IS NULL AND i.status IN ('queued', 'cancelled', 'failed', 'rejected')
          AND m.role = 'user' AND m.agent_run_id IS NULL AND m.status = i.status
          AND NOT EXISTS (SELECT 1 FROM agent_run r WHERE r.trigger_message_id = m.id)
          AND NOT EXISTS (SELECT 1 FROM agent_run r WHERE r.output_message_id = m.id)
          AND NOT EXISTS (SELECT 1 FROM answer_feedback f WHERE f.message_id = m.id)
          AND NOT EXISTS (SELECT 1 FROM tool_call t WHERE t.message_id = m.id)
          AND NOT EXISTS (SELECT 1 FROM agent_input other WHERE other.trigger_message_id = m.id AND other.request_id <> i.request_id)
    """)
    op.drop_column("agent_input", "trigger_message_id")
    op.execute("DELETE FROM message USING unconsumed_input_messages u WHERE message.id = u.id")


def downgrade() -> None:
    raise RuntimeError("未消费输入没有正式消息，无法恢复旧版必填消息引用，请从升级前备份恢复")
