"""Merge the session and task publication histories without rewriting deployed revisions."""

revision = "0044_session_tasks"
down_revision = ("0043_peer_agents", "0040_knowledge_publication")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
