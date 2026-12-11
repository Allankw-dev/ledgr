"""money CHECK constraints, an index on every foreign key, duplicate indexes removed, two advisor warnings fixed

Revision ID: e7b2c4d9a1f6
Revises: c1e5a9d3b7f2
Create Date: 2026-12-11 12:00:00.000000

1. CHECK constraints on money (the same ones the models declare, so tests built with create_all enforce them too):
   fees, invoice lines, installments and platform payments are positive; an invoice's total is not negative and its
   amount_paid stays between 0 and the total; a payment is positive unless it is a linked reversal row.
   mpesa_transactions is left alone on purpose: it records what Safaricom sent, and an unreadable amount is stored as
   0 for a person to review (mpesa_reconciliation_service).

2. Indexes (Supabase advisors 0001 unindexed_foreign_keys and 0009 duplicate_index):
   - one index for each of the 24 foreign key columns that had none;
   - seven indexes earlier raw-SQL migrations created but the models never declared are now declared there, and one
     the model declared but no migration created; all eight are created here only if missing (a no-op on a database
     that has them);
   - eight redundant indexes go: four plain copies created by early migrations next to the models' own, two unique
     constraints that duplicate the models' unique indexes, and two plain indexes on a column that already has a
     unique index. Each is dropped only once the index that replaces it is known to exist.

3. Advisor warnings: ledgr_audit_log_immutable() gets a fixed search_path (0011), and Supabase's own
   rls_auto_enable() event-trigger function stops being executable by anon/authenticated (0028/0029). Both are
   guarded so this is a no-op on a plain Postgres without them.

The data on the live project already satisfies every constraint (checked before this was written). If a database does
not, the migration stops with the constraint's name and nothing is changed.
"""

from alembic import op

revision = "e7b2c4d9a1f6"
down_revision = "c1e5a9d3b7f2"
branch_labels = None
depends_on = None


CHECKS = [
    ("fee_structures", "ck_fee_structures_amount_positive", "amount > 0"),
    ("invoice_items", "ck_invoice_items_amount_positive", "amount > 0"),
    ("invoices", "ck_invoices_total_amount_nonnegative", "total_amount >= 0"),
    ("invoices", "ck_invoices_amount_paid_range", "amount_paid >= 0 AND amount_paid <= total_amount"),
    ("payments", "ck_payments_amount_sign", "amount > 0 OR (amount < 0 AND reversal_of_id IS NOT NULL)"),
    ("payment_plan_installments", "ck_payment_plan_installments_amount_positive", "amount > 0"),
    ("subscription_payments", "ck_subscription_payments_amount_positive", "amount > 0"),
]

# (index name, table, columns) for foreign keys that had no index. Names follow SQLAlchemy's ix_<table>_<column>,
# which is what `index=True` on the model column produces.
NEW_FK_INDEXES = [
    ("ix_audit_logs_user_id", "audit_logs", "user_id"),
    ("ix_class_group_mentions_class_id", "class_group_mentions", "class_id"),
    ("ix_class_group_messages_sender_user_id", "class_group_messages", "sender_user_id"),
    ("ix_class_group_read_state_class_id", "class_group_read_state", "class_id"),
    ("ix_direct_messages_sender_user_id", "direct_messages", "sender_user_id"),
    ("ix_direct_reports_conversation_id", "direct_reports", "conversation_id"),
    ("ix_direct_reports_reported_user_id", "direct_reports", "reported_user_id"),
    ("ix_direct_reports_reporter_user_id", "direct_reports", "reporter_user_id"),
    ("ix_fee_structures_class_id", "fee_structures", "class_id"),
    ("ix_fee_structures_term_id", "fee_structures", "term_id"),
    ("ix_invoice_items_fee_structure_id", "invoice_items", "fee_structure_id"),
    ("ix_invoices_term_id", "invoices", "term_id"),
    ("ix_messages_sender_user_id", "messages", "sender_user_id"),
    ("ix_messages_student_id", "messages", "student_id"),
    ("ix_mpesa_transactions_matched_payment_id", "mpesa_transactions", "matched_payment_id"),
    ("ix_mpesa_transactions_matched_student_id", "mpesa_transactions", "matched_student_id"),
    ("ix_mpesa_transactions_resolved_by_user_id", "mpesa_transactions", "resolved_by_user_id"),
    ("ix_payment_plans_accepted_by_user_id", "payment_plans", "accepted_by_user_id"),
    ("ix_school_mpesa_accounts_updated_by_user_id", "school_mpesa_accounts", "updated_by_user_id"),
    ("ix_students_class_id", "students", "class_id"),
    ("ix_subscription_payments_recorded_by_user_id", "subscription_payments", "recorded_by_user_id"),
    ("ix_subscription_payments_voided_by_user_id", "subscription_payments", "voided_by_user_id"),
    ("ix_typing_status_parent_user_id", "typing_status", "parent_user_id"),
    ("ix_webauthn_challenges_user_id", "webauthn_challenges", "user_id"),
]

# Already on the live database (raw-SQL migrations); now declared in the models. Created only if missing.
DECLARED_EXISTING = [
    "CREATE INDEX IF NOT EXISTS ix_terms_school ON terms (school_id)",
    "CREATE INDEX IF NOT EXISTS ix_school_classes_school ON school_classes (school_id)",
    "CREATE INDEX IF NOT EXISTS ix_users_school_role ON users (school_id, role)",
    "CREATE INDEX IF NOT EXISTS ix_direct_blocks_blocked ON direct_blocks (blocked_user_id)",
    "CREATE INDEX IF NOT EXISTS ix_class_group_mentions_message ON class_group_mentions (message_id)",
    "CREATE INDEX IF NOT EXISTS ix_student_guardians_student_status ON student_guardians (student_id, status)",
    "CREATE INDEX IF NOT EXISTS ix_student_guardians_user_status ON student_guardians (user_id, status)",
    # Declared by the model (index=True) and present on the live database, but no migration ever created it, so a
    # database rebuilt from the migrations alone lacked it.
    "CREATE INDEX IF NOT EXISTS ix_class_group_messages_school_id ON class_group_messages (school_id)",
]

# The index each redundant one is replaced by: make sure it exists first.
KEEPERS = [
    "CREATE INDEX IF NOT EXISTS ix_class_group_read_state_user_id ON class_group_read_state (user_id)",
    "CREATE INDEX IF NOT EXISTS ix_teacher_class_assignments_class_id ON teacher_class_assignments (class_id)",
    "CREATE INDEX IF NOT EXISTS ix_teacher_class_assignments_teacher_user_id ON teacher_class_assignments (teacher_user_id)",
    "CREATE UNIQUE INDEX IF NOT EXISTS ix_invoice_outcomes_invoice_id ON invoice_outcomes (invoice_id)",
    "CREATE UNIQUE INDEX IF NOT EXISTS ix_webauthn_credentials_credential_id ON webauthn_credentials (credential_id)",
]

# Plain indexes that are exact copies of a kept one.
DUPLICATE_PLAIN_INDEXES = [
    "ix_class_group_read_state_user",
    "ix_teacher_class_assignments_class",
    "ix_teacher_class_assignments_teacher",
]

# A unique constraint, or a plain index, made redundant by a unique index on the same column. Dropped only when that
# unique index really is there and really is unique, so uniqueness is never lost.
# (table, thing to drop, is it a constraint, the unique index that must exist)
REDUNDANT_BESIDE_UNIQUE = [
    ("invoice_outcomes", "invoice_outcomes_invoice_id_key", True, "ix_invoice_outcomes_invoice_id"),
    ("webauthn_credentials", "webauthn_credentials_credential_id_key", True, "ix_webauthn_credentials_credential_id"),
    ("mpesa_transactions", "ix_mpesa_transactions_trans_id", False, "uq_mpesa_transactions_trans_id"),
    ("school_mpesa_accounts", "ix_school_mpesa_accounts_school_id", False, "uq_school_mpesa_accounts_school"),
]


def _drop_if_unique_exists(table: str, name: str, is_constraint: bool, unique_index: str) -> str:
    drop = (
        f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {name}" if is_constraint else f"DROP INDEX IF EXISTS {name}"
    )
    return f"""
        DO $$
        BEGIN
          IF EXISTS (
            SELECT 1 FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid
            WHERE c.relname = '{unique_index}' AND c.relnamespace = 'public'::regnamespace AND i.indisunique
          ) THEN
            EXECUTE '{drop}';
          END IF;
        END
        $$;
    """


def upgrade() -> None:
    for table, name, expr in CHECKS:
        op.create_check_constraint(name, table, expr)

    for name, table, column in NEW_FK_INDEXES:
        op.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {table} ({column})")
    for sql in DECLARED_EXISTING + KEEPERS:
        op.execute(sql)

    for name in DUPLICATE_PLAIN_INDEXES:
        op.execute(f"DROP INDEX IF EXISTS {name}")
    for args in REDUNDANT_BESIDE_UNIQUE:
        op.execute(_drop_if_unique_exists(*args))

    op.execute(
        """
        DO $$
        BEGIN
          IF to_regprocedure('public.ledgr_audit_log_immutable()') IS NOT NULL THEN
            ALTER FUNCTION public.ledgr_audit_log_immutable() SET search_path = pg_catalog, pg_temp;
          END IF;
          IF to_regprocedure('public.rls_auto_enable()') IS NOT NULL THEN
            REVOKE EXECUTE ON FUNCTION public.rls_auto_enable() FROM PUBLIC;
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
              REVOKE EXECUTE ON FUNCTION public.rls_auto_enable() FROM anon;
            END IF;
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
              REVOKE EXECUTE ON FUNCTION public.rls_auto_enable() FROM authenticated;
            END IF;
          END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    # Put the redundant indexes and constraints back (harmless, just wasteful) and take away what upgrade added.
    # The two function hardenings are deliberately NOT undone.
    op.execute("CREATE INDEX IF NOT EXISTS ix_school_mpesa_accounts_school_id ON school_mpesa_accounts (school_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_mpesa_transactions_trans_id ON mpesa_transactions (trans_id)")
    op.execute(
        "ALTER TABLE webauthn_credentials ADD CONSTRAINT webauthn_credentials_credential_id_key UNIQUE (credential_id)"
    )
    op.execute("ALTER TABLE invoice_outcomes ADD CONSTRAINT invoice_outcomes_invoice_id_key UNIQUE (invoice_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_teacher_class_assignments_teacher ON teacher_class_assignments (teacher_user_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_teacher_class_assignments_class ON teacher_class_assignments (class_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_class_group_read_state_user ON class_group_read_state (user_id)")

    for name, _table, _column in NEW_FK_INDEXES:
        op.execute(f"DROP INDEX IF EXISTS {name}")
    for table, name, _expr in CHECKS:
        op.drop_constraint(name, table, type_="check")
