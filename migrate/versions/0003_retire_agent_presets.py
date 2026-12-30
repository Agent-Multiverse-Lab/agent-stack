"""移除从未改动且没有绑定关系的引用校验、图像处理预设。"""

from alembic import op

revision = "0003_retire_agent_presets"
down_revision = "0002_agent_input"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 角色表没有预设来源列。摘要取自原始 agent_config 的 PostgreSQL jsonb 文本，
    # 避免把同名自建角色或调整过提示词、模型和 MCP 的记录当成预设。
    op.execute("""
        DELETE FROM agent AS a
        USING (VALUES
            ('citation_agent', '引用校验', '校验声明与所提供检索证据的对应关系',
             '4f9a7ca75d912832f42c1ad4bdd40974854b3887ba4720e57c51e13045ca7ddb'),
            ('image_processing_agent', '图像处理', '通过 MCP 处理已有图像并返回产物引用',
             '5ddad086fe86b0bdce4aef87979a10d32c6b67e93202d8337d827638376e2230')
        ) AS preset(slug, name, description, config_hash)
        WHERE a.slug = preset.slug AND a.name = preset.name AND a.description = preset.description
          AND a.backend_id = 'SubAgentGraph' AND a.internal_only AND a.enabled
          AND a.created_at = a.updated_at
          AND encode(sha256(convert_to(a.agent_config::jsonb::text, 'UTF8')), 'hex') = preset.config_hash
          AND NOT EXISTS (SELECT 1 FROM agent_session WHERE agent_id = a.slug)
          AND NOT EXISTS (SELECT 1 FROM agent_run WHERE agent_id = a.slug)
          AND NOT EXISTS (SELECT 1 FROM agent_input WHERE agent_id = a.slug)
          AND NOT EXISTS (SELECT 1 FROM agent_schedule WHERE agent_id = a.slug)
          AND NOT EXISTS (SELECT 1 FROM api_application WHERE agent_id = a.slug)
          AND NOT EXISTS (SELECT 1 FROM skill_agent WHERE agent_id = a.id)
    """)


def downgrade() -> None:
    # 旧版本 app-init 会按原预设补齐缺失的角色，保留管理员随后创建的同名配置。
    pass
