"""Database-level guards on the ledger, and schema hygiene the Supabase advisors check.

The application already refuses bad amounts (Pydantic `gt=0`, the overpayment split in payment_service). These CHECK
constraints are the second wall: a bug, a script or a hand-written SQL fix cannot leave a negative fee, a zero
payment or an invoice paid past its total. Every other test in the suite runs with them in place, so a code path that
would break one fails loudly there too.

The metadata tests need no database: they keep the models (and so `create_all` and Alembic autogenerate) free of
unindexed foreign keys and of two indexes on the same columns.
"""

import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from tests.conftest import needs_db


def _all_tables():
    import app.models  # noqa: F401 — registers every table
    import app.models.ml  # noqa: F401 — not re-exported by app.models
    from app.core.database import Base

    return Base.metadata.sorted_tables


def _index_column_lists(table) -> list[tuple[str, ...]]:
    """Column lists of everything Postgres backs with an index: the primary key, unique constraints and indexes.

    A partial index (postgresql_where) only covers some rows, so its WHERE clause is part of its key: it is neither a
    duplicate of a full index on the same columns nor usable for every lookup on them."""
    from sqlalchemy import UniqueConstraint

    lists = [tuple(c.name for c in table.primary_key.columns)]
    lists += [tuple(c.name for c in con.columns) for con in table.constraints if isinstance(con, UniqueConstraint)]
    for ix in table.indexes:
        where = ix.dialect_options["postgresql"].get("where")
        cols = tuple(c.name for c in ix.columns)
        lists.append(cols + (f"WHERE {where}",) if where is not None else cols)
    return lists


def test_every_foreign_key_column_leads_some_index():
    """Without one, deleting or re-keying the parent row scans the whole child table, and joins on it can't use an
    index (Supabase advisor 0001_unindexed_foreign_keys)."""
    missing = []
    for table in _all_tables():
        leading = {cols[0] for cols in _index_column_lists(table) if cols}
        for fk in table.foreign_keys:
            if fk.parent.name not in leading:
                missing.append(f"{table.name}.{fk.parent.name}")
    assert not missing, f"Foreign key columns with no index starting with them: {sorted(missing)}"


def test_no_two_indexes_cover_exactly_the_same_columns():
    """A duplicate index costs a write on every insert and update and helps no read (advisor 0009_duplicate_index)."""
    dupes = []
    for table in _all_tables():
        seen: dict[tuple[str, ...], int] = {}
        for cols in _index_column_lists(table):
            seen[cols] = seen.get(cols, 0) + 1
        dupes += [f"{table.name}{cols}" for cols, n in seen.items() if n > 1]
    assert not dupes, f"Indexes on identical columns: {dupes}"


# --- CHECK constraints on money -------------------------------------------------------------------------------------


def _expect_rejected(db, sql: str, params: dict, constraint: str) -> None:
    with pytest.raises(IntegrityError) as exc:
        db.execute(text(sql), params)
        db.flush()
    db.rollback()
    assert constraint in str(exc.value)


def _payment_sql(**overrides) -> tuple[str, dict]:
    params = {
        "id": str(uuid.uuid4()), "school_id": None, "student_id": None, "invoice_id": None,
        "amount": Decimal("100"), "reversal_of_id": None,
    }
    params.update(overrides)
    sql = (
        "INSERT INTO payments (id, school_id, student_id, invoice_id, amount, method, status, reversal_of_id) "
        "VALUES (:id, :school_id, :student_id, :invoice_id, :amount, 'CASH', 'CONFIRMED', :reversal_of_id)"
    )
    return sql, params


@needs_db
def test_a_payment_of_zero_is_rejected(db, world):
    sql, params = _payment_sql(school_id=world.school.id, student_id=world.student.id, amount=Decimal("0"))
    _expect_rejected(db, sql, params, "ck_payments_amount_sign")


@needs_db
def test_a_negative_payment_that_reverses_nothing_is_rejected(db, world):
    sql, params = _payment_sql(school_id=world.school.id, student_id=world.student.id, amount=Decimal("-50"))
    _expect_rejected(db, sql, params, "ck_payments_amount_sign")


@needs_db
def test_a_reversal_row_may_be_negative(db, world):
    """reverse_payment cancels a payment with a linked -x row: the constraint must allow exactly that."""
    from app.models.enums import PaymentMethod
    from app.services import payment_service

    original = payment_service.record_confirmed_payment(
        db, world.school.id, world.student.id, Decimal("400"), PaymentMethod.CASH, invoice_id=world.invoice.id,
    )
    payment_service.reverse_payment(db, world.school.id, original.id, "entered twice")
    db.commit()
    rows = db.execute(text("SELECT amount FROM payments WHERE reversal_of_id = :id"), {"id": original.id}).all()
    assert [r.amount for r in rows] == [Decimal("-400.00")]


@needs_db
def test_an_invoice_cannot_be_paid_past_its_total(db, world):
    _expect_rejected(
        db, "UPDATE invoices SET amount_paid = total_amount + 1 WHERE id = :id", {"id": world.invoice.id},
        "ck_invoices_amount_paid_range",
    )


@needs_db
def test_an_invoice_cannot_have_negative_paid(db, world):
    _expect_rejected(
        db, "UPDATE invoices SET amount_paid = -1 WHERE id = :id", {"id": world.invoice.id},
        "ck_invoices_amount_paid_range",
    )


@needs_db
def test_a_fee_must_be_positive(db, world):
    _expect_rejected(
        db,
        "INSERT INTO fee_structures (id, school_id, term_id, name, amount, category, is_mandatory) "
        "VALUES (:id, :school_id, :term_id, 'Tuition', 0, 'TUITION', true)",
        {"id": str(uuid.uuid4()), "school_id": world.school.id, "term_id": world.term.id},
        "ck_fee_structures_amount_positive",
    )


@needs_db
def test_an_invoice_line_must_be_positive(db, world):
    from app.models.enums import FeeCategory
    from app.models.invoice import FeeStructure

    fee = FeeStructure(
        school_id=world.school.id, term_id=world.term.id, category=FeeCategory.TUITION, name="Tuition",
        amount=Decimal("10000"),
    )
    db.add(fee)
    db.commit()
    _expect_rejected(
        db,
        "INSERT INTO invoice_items (id, invoice_id, fee_structure_id, amount) VALUES (:id, :invoice_id, :fee, -5)",
        {"id": str(uuid.uuid4()), "invoice_id": world.invoice.id, "fee": fee.id},
        "ck_invoice_items_amount_positive",
    )


@needs_db
def test_a_recommended_plan_never_has_a_zero_installment(db, world):
    """Balance 0.06 split four ways used to round to 0.02 + 0.02 + 0.02 + 0.00, which the installments constraint
    would now refuse when the parent accepts the plan."""
    from app.models.enums import PaymentMethod
    from app.services import payment_service
    from app.services.payment_plan_service import recommend_payment_plan

    world.invoice.total_amount = Decimal("0.08")
    db.commit()
    for _ in range(2):  # typical payment 0.01, so the plan wants as many parts as it is allowed (4)
        payment_service.record_confirmed_payment(
            db, world.school.id, world.student.id, Decimal("0.01"), PaymentMethod.CASH, invoice_id=world.invoice.id,
        )

    plan = recommend_payment_plan(db, world.student.id, world.invoice.id)

    amounts = [i.amount for i in plan.installments]
    assert len(amounts) == 4
    assert all(a > 0 for a in amounts), amounts
    assert sum(amounts) == Decimal("0.06")


# --- housekeeping ---------------------------------------------------------------------------------------------------


@needs_db
def test_the_daily_purge_removes_expired_webauthn_challenges_only(db, world):
    from app.core.jobs import purge_finished

    now = datetime.now(timezone.utc)
    for expires in (now - timedelta(minutes=10), now + timedelta(minutes=5)):
        db.execute(
            text(
                "INSERT INTO webauthn_challenges (id, user_id, challenge, purpose, expires_at) "
                "VALUES (:id, :uid, :c, 'login', :exp)"
            ),
            {"id": str(uuid.uuid4()), "uid": world.parent.id, "c": b"x", "exp": expires},
        )
    db.commit()

    purge_finished()

    remaining = db.execute(text("SELECT expires_at FROM webauthn_challenges")).scalars().all()
    assert len(remaining) == 1 and remaining[0] > now
