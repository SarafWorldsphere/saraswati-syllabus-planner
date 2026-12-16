"""Add marking_correction: requests to change a period marked on an earlier day.

Created from the model so the columns match, then tenant isolation is
turned on the same way as every other school table.

Revision ID: 0003
Revises: 0002
"""

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    from alembic import op
    from sqlalchemy import text

    from app.models.marking_correction import MarkingCorrection

    bind = op.get_bind()
    MarkingCorrection.__table__.create(bind=bind, checkfirst=True)
    bind.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_marking_correction_slot "
        "ON marking_correction (tenant_id, class_id, log_date, period_no)"
    ))
    bind.execute(text("ALTER TABLE marking_correction ENABLE ROW LEVEL SECURITY"))
    bind.execute(text("ALTER TABLE marking_correction FORCE ROW LEVEL SECURITY"))
    bind.execute(text("DROP POLICY IF EXISTS tenant_isolation ON marking_correction"))
    bind.execute(text(
        """
        CREATE POLICY tenant_isolation ON marking_correction
            USING (tenant_id = (SELECT platform.current_tenant_id()))
            WITH CHECK (tenant_id = (SELECT platform.current_tenant_id()))
        """
    ))


def downgrade() -> None:
    from alembic import op
    from sqlalchemy import text

    op.get_bind().execute(text("DROP TABLE IF EXISTS marking_correction"))
