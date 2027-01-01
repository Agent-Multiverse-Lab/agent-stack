"""统一会话、输入和执行段的 Agent 配置。"""

from alembic import op

revision = "0004_agent_config_snapshot"
down_revision = "0003_retire_agent_presets"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 只为缺失快照的会话读取角色。显式空快照与 SQL NULL 的含义不同。
    op.execute("""
        WITH source AS (
            SELECT s.id, s.agent_session_metadata::jsonb AS meta,
                   coalesce(nullif(s.config_snapshot::jsonb, 'null'::jsonb),
                            nullif(a.agent_config::jsonb, 'null'::jsonb), '{}'::jsonb) AS cfg,
                   coalesce(s.agent_session_metadata->>'backend_id', a.backend_id) AS backend
            FROM agent_session s LEFT JOIN agent a ON a.slug = s.agent_id
        )
        UPDATE agent_session s SET
            agent_session_metadata = (src.meta - 'model_spec' - 'backend_id')::json,
            config_snapshot = (
                '{"system_prompt": "", "tools": [], "mcps": [], "summary_threshold": 100, "summary_keep_messages": 10,
                  "summary_prompt": "", "summary_tool_result_token_limit": 300, "skill_root": null,
                  "model_spec": null, "skills": null, "preload_skills": []}'::jsonb
                || CASE src.backend
                    WHEN 'SubAgentGraph' THEN '{"require_mcp_tools": false}'::jsonb
                    WHEN 'LeaderAgent' THEN '{"sub_model": "dashscope:qwen3.5-plus",
                                              "image_model": "dashscope:qwen-image-2.0-pro-2026-04-22"}'::jsonb
                    ELSE '{}'::jsonb END
                || src.cfg
                || jsonb_build_object('backend_id', src.backend, 'tool_approval_mode', 'default')
                || CASE WHEN src.meta ? 'model_spec' THEN jsonb_build_object('model_spec', src.meta->'model_spec')
                        ELSE '{}'::jsonb END
            )::json
        FROM source src WHERE s.id = src.id
    """)
    op.alter_column("agent_session", "config_snapshot", nullable=False)

    # 已冻结的模型和能力优先。只有顶层选项的记录按原会话补齐，保留其他调度和审计数据。
    # 只有技能证据的旧 Run 保留在清单中。没有完整指纹时，Worker 拒绝覆盖和重试。
    for table, key, column, join in (
        ("agent_input", "request_id", "agent_request_config", "s.thread_id = r.thread_id"),
        ("agent_run", "id", "run_metadata", "s.id = r.agent_session_id"),
    ):
        op.execute(f"""
            WITH source AS (
                SELECT r.{key} AS id, r.{column}::jsonb AS meta, s.config_snapshot::jsonb AS cfg
                FROM {table} r JOIN agent_session s ON {join}
                WHERE r.{column}::jsonb ?| ARRAY['context_snapshot', 'model_spec', 'skills', 'preload_skills',
                                                'tool_approval_mode', 'skill_snapshot', 'config_snapshot']
            )
            UPDATE {table} r SET {column} = (
                (src.meta - ARRAY['context_snapshot', 'model_spec', 'skills', 'preload_skills',
                                  'tool_approval_mode', 'skill_snapshot'])
                || jsonb_build_object('config_snapshot',
                    src.cfg
                    || CASE
                        WHEN src.meta->'config_snapshot' ? 'model_spec' THEN src.meta->'config_snapshot'
                        WHEN src.meta->'context_snapshot' ? 'model_spec' THEN src.meta->'context_snapshot'
                        ELSE coalesce(nullif(src.meta->'context_snapshot', 'null'::jsonb), '{{}}'::jsonb)
                            || coalesce((SELECT jsonb_object_agg(k, v) FROM jsonb_each(src.meta) AS x(k, v)
                                         WHERE k IN ('model_spec', 'skills', 'preload_skills', 'tool_approval_mode')),
                                        '{{}}'::jsonb)
                    END)
                || CASE WHEN src.meta ? 'skill_snapshot' AND NOT (src.meta ? 'manifest') THEN
                    jsonb_build_object('manifest', jsonb_build_object('resources',
                        jsonb_build_object('skills', src.meta->'skill_snapshot')))
                    ELSE '{{}}'::jsonb END
            )::json
            FROM source src WHERE r.{key} = src.id
        """)


def downgrade() -> None:
    raise RuntimeError("配置合并后无法还原重复字段，回退请恢复迁移前备份")
