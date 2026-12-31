"""工具声明保留在模型消息中，执行结果仅由所属 Run 的工具审计持有。"""

import sqlalchemy as sa
from alembic import op

revision = "0005_tool_execution"
down_revision = "0004_agent_config_snapshot"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 只拒绝重复工具执行。历史模型用量按最新一条计数，允许同一操作保留多条记录。
    op.create_index(
        "uq_message_run_tool_operation", "message", ["agent_run_id", "operation_id"],
        unique=True, postgresql_where=sa.text("role = 'tool' AND operation_id IS NOT NULL"),
    )

    # 检查点旧表按全库调用编号回填过结果，不能用它推断状态或输出。
    # 仅补回原消息上的声明，保留模型记录的顺序和额外字段。缺编号的声明也要隔离正文。
    op.execute("""
        WITH declarations AS (
            SELECT c.message_id, min(c.id) AS first_id, jsonb_build_object(
                'id', c.tool_call_id, 'name', c.tool_name, 'args', c.tool_arguments
            ) AS declaration
            FROM tool_call c JOIN message m ON m.id = c.message_id
            WHERE m.role IN ('ai', 'assistant')
              AND NOT (coalesce((m.msg_metadata->'tool_calls')::jsonb, '[]'::jsonb)
                       @> jsonb_build_array(jsonb_build_object('id', c.tool_call_id, 'name', c.tool_name)))
            GROUP BY c.message_id, declaration
        ),
        missing AS (
            SELECT message_id, jsonb_agg(declaration ORDER BY first_id) AS calls
            FROM declarations GROUP BY message_id
        )
        UPDATE message m SET msg_metadata = jsonb_set(
            coalesce(nullif(m.msg_metadata::jsonb, 'null'::jsonb), '{}'::jsonb), '{tool_calls}',
            CASE WHEN json_typeof(m.msg_metadata->'tool_calls') = 'array'
                 THEN (m.msg_metadata->'tool_calls')::jsonb ELSE '[]'::jsonb END || missing.calls
        )::json
        FROM missing WHERE m.id = missing.message_id
    """)

    # 仅沿显式 resume 关系回溯。排除成环或声明有歧义的历史记录，不按时间或编号猜测。
    op.execute("""
        WITH RECURSIVE origins(run_id, source_run_id) AS (
            SELECT DISTINCT agent_run_id, agent_run_id FROM message
            WHERE message_type = 'tool_audit' AND agent_run_id IS NOT NULL
            UNION ALL
            SELECT o.run_id, parent.id
            FROM origins o JOIN agent_run child ON child.id = o.source_run_id
            JOIN agent_run parent ON parent.id = child.created_by_run_id
            WHERE child.run_type = 'resume' AND parent.agent_status = 'interrupted'
              AND child.turn_id = parent.turn_id AND child.agent_session_id = parent.agent_session_id
              AND child.uid = parent.uid AND child.thread_id = parent.thread_id AND child.agent_id = parent.agent_id
        ) CYCLE source_run_id SET is_cycle USING path,
        sources AS (
            SELECT t.id, min(m.id) AS source_id, min(m.operation_id) AS source_op
            FROM origins o JOIN agent_run r ON r.id = o.source_run_id
            JOIN message m ON m.agent_run_id = o.source_run_id AND m.agent_session_id = r.agent_session_id
            JOIN message t ON t.agent_run_id = o.run_id AND t.agent_session_id = r.agent_session_id
            CROSS JOIN LATERAL json_array_elements(
                CASE WHEN json_typeof(m.msg_metadata->'tool_calls') = 'array'
                     THEN m.msg_metadata->'tool_calls' ELSE '[]'::json END
            ) AS declaration
            WHERE m.role IN ('ai', 'assistant') AND t.role = 'tool' AND t.message_type = 'tool_audit'
              AND t.operation_id <> '' AND t.operation_id = declaration->>'id'
              AND (t.msg_metadata->>'tool_call_id' IS NULL OR t.msg_metadata->>'tool_call_id' = t.operation_id)
              AND NOT EXISTS (SELECT 1 FROM origins x WHERE x.run_id = o.run_id AND x.is_cycle)
            GROUP BY t.id HAVING count(*) = 1
                AND bool_and(json_typeof(declaration->'id') = 'string'
                             AND json_typeof(declaration->'name') = 'string' AND declaration->>'name' <> ''
                             AND (t.msg_metadata->>'tool_name' IS NULL OR t.msg_metadata->>'tool_name' = declaration->>'name'))
        ),
        audits AS (
            SELECT t.id, coalesce(nullif(t.msg_metadata::jsonb, 'null'::jsonb), '{}'::jsonb)
                - 'source_model_message_id' - 'source_model_operation_id'
                || CASE WHEN s.id IS NULL THEN '{}'::jsonb ELSE jsonb_build_object(
                    'source_model_message_id', s.source_id, 'source_model_operation_id', s.source_op
                ) END
                || CASE WHEN t.content <> '' AND t.msg_metadata->>'output' IS NULL
                        THEN jsonb_build_object('output', t.content) ELSE '{}'::jsonb END AS metadata
            FROM message t LEFT JOIN sources s ON s.id = t.id
            WHERE t.message_type = 'tool_audit'
        )
        UPDATE message t SET content = '', msg_metadata = audits.metadata::json
        FROM audits WHERE t.id = audits.id
    """)
    op.create_check_constraint("ck_message_tool_output_only", "message", "message_type != 'tool_audit' OR content = ''")
    op.drop_table("tool_call")


def downgrade() -> None:
    raise RuntimeError("旧工具表的结果没有可靠归属，回退请恢复迁移前备份")
