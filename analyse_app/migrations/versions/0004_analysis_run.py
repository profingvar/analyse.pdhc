"""Phase 4 (F13): analysis_run — completed runs kept for aggregate export.

Additive: a new table, nothing existing is altered. Holds finalised,
disclosure-controlled aggregates only (see app/models/run.py).

Revision ID: 0004_analysis_run
Revises: 0003_disclosure_outbox
Create Date: 2026-12-30
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0004_analysis_run"
down_revision = "0003_disclosure_outbox"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "analysis_run",
        sa.Column("run_id", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("owner_user_guid", sa.String(length=128), nullable=True),
        sa.Column("mode", sa.String(length=16), nullable=False),
        sa.Column("spec_hash", sa.String(length=80), nullable=False),
        sa.Column("spec_json", postgresql.JSONB(astext_type=sa.Text()),
                  nullable=False),
        sa.Column("result_json", postgresql.JSONB(astext_type=sa.Text()),
                  nullable=False),
        sa.PrimaryKeyConstraint("run_id"),
    )
    op.create_index("ix_analysis_run_created_at", "analysis_run",
                    ["created_at"])
    op.create_index("ix_analysis_run_owner_user_guid", "analysis_run",
                    ["owner_user_guid"])
    op.create_index("ix_analysis_run_spec_hash", "analysis_run",
                    ["spec_hash"])


def downgrade():
    op.drop_index("ix_analysis_run_spec_hash", table_name="analysis_run")
    op.drop_index("ix_analysis_run_owner_user_guid", table_name="analysis_run")
    op.drop_index("ix_analysis_run_created_at", table_name="analysis_run")
    op.drop_table("analysis_run")
