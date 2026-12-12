"""a voided invoice no longer blocks a new one for the same student and term

Revision ID: b5d8f2a6c3e9
Revises: e7b2c4d9a1f6
Create Date: 2026-12-13 12:00:00.000000

ux_invoices_student_term allowed one invoice per student and term, voided ones included, so a bill voided by mistake
or with the wrong fees could never be replaced. The new index makes the same promise for invoices that are not voided.
It is created before the old one goes, so there is no moment without a guard.

The code works against either index: until this has run, replacing a voided invoice is refused as it was before.

Downgrading fails if a voided invoice has been replaced by then, because the old rule can't hold both rows.
"""

import sqlalchemy as sa
from alembic import op

revision = "b5d8f2a6c3e9"
down_revision = "e7b2c4d9a1f6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ux_invoices_student_term_live", "invoices", ["student_id", "term_id"], unique=True,
        postgresql_where=sa.text("status <> 'CANCELLED'"),
    )
    op.drop_index("ux_invoices_student_term", table_name="invoices")


def downgrade() -> None:
    op.create_index("ux_invoices_student_term", "invoices", ["student_id", "term_id"], unique=True)
    op.drop_index("ux_invoices_student_term_live", table_name="invoices")
