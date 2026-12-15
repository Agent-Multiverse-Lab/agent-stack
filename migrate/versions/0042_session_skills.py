"""Join independently deployed session and skill migrations."""

revision = "0042_session_skills"
down_revision = ("0041_drop_turn_parent", "0039_skill_installation")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
