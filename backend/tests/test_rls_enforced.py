"""Row-Level Security, tested the way production runs it.

test_tenant_isolation.py proves the application's own school filters hold with RLS switched off. This file proves
the second wall: a database built by the real migrations, with sql/enable_rls.sql applied on top, and every query
run as the restricted ledgr_app role that APP_DATABASE_URL uses in production.

It builds its own database next to TEST_DATABASE_URL (same server, name + "_rls"), so it never touches the tables
the rest of the suite truncates. The login in TEST_DATABASE_URL must be able to create databases and roles and to
switch to ledgr_app: a superuser, as in CI and the docker test container. App connections use SET ROLE instead of
logging in as ledgr_app, so no password is ever set on the role; RLS and grants are checked against current_user
either way.

If a test here fails after a schema change, the new table or column almost certainly needs a policy in
sql/enable_rls.sql (and in the migration that creates it).
"""

import os
import subprocess
import sys
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from tests.conftest import TEST_DB_URL, needs_db

pytestmark = [needs_db, pytest.mark.rls]

BACKEND = Path(__file__).resolve().parents[1]
APP_ROLE = "ledgr_app"
INSUFFICIENT_PRIVILEGE = "42501"  # Postgres uses it for both "permission denied" and "violates row-level security"

# enable_rls.sql turns RLS on for these with no policy at all, so ledgr_app can never see or write a row.
NO_POLICY = {"alembic_version", "refresh_tokens", "school_mpesa_accounts", "subscription_payments"}
# ...and takes the table grant away from these two as well, so even naming them is refused.
NO_GRANT = {"school_mpesa_accounts", "subscription_payments"}


# --------------------------------------------------------------------------------------------------------------------
# Database: migrations, then enable_rls.sql, then two schools
# --------------------------------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def engines():
    base = make_url(TEST_DB_URL)
    url = base.set(database=f"{base.database}_rls")
    url_text = url.render_as_string(hide_password=False)

    server = create_engine(base, poolclass=NullPool, isolation_level="AUTOCOMMIT")
    with server.connect() as conn:
        conn.exec_driver_sql(f'DROP DATABASE IF EXISTS "{url.database}" WITH (FORCE)')
        conn.exec_driver_sql(f'CREATE DATABASE "{url.database}"')

    # The same command a deploy runs. A subprocess, because alembic/env.py reads DATABASE_URL from settings.
    env = {**os.environ, "DATABASE_URL": url_text, "APP_DATABASE_URL": url_text}
    migrated = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"], check=False, cwd=BACKEND, env=env, capture_output=True, text=True,
    )
    assert migrated.returncode == 0, f"alembic upgrade head failed:\n{migrated.stderr[-4000:]}"

    owner = create_engine(url, poolclass=NullPool)
    raw = owner.raw_connection()
    try:
        cur = raw.cursor()
        # Straight to the driver with no parameters: the script contains "%" (a RAISE format string).
        cur.execute((BACKEND / "sql" / "enable_rls.sql").read_text(encoding="utf-8"))
        cur.close()
        raw.commit()
    finally:
        raw.close()

    app = create_engine(url, poolclass=NullPool)

    @event.listens_for(app, "connect")
    def _become_app_role(dbapi_conn, _record):
        cur = dbapi_conn.cursor()
        cur.execute(f"SET ROLE {APP_ROLE}")
        cur.close()
        dbapi_conn.commit()  # SET is transactional: commit so a later rollback can't undo it

    yield owner, app

    owner.dispose()
    app.dispose()
    with server.connect() as conn:
        conn.exec_driver_sql(f'DROP DATABASE IF EXISTS "{url.database}" WITH (FORCE)')
    server.dispose()


@pytest.fixture(scope="module")
def owner(engines):
    return engines[0]


@pytest.fixture(scope="module")
def app_engine(engines):
    return engines[1]


def _seed_school(s, tag):
    from app.models.enums import (
        FeeCategory,
        GuardianLinkStatus,
        InvoiceStatus,
        MpesaTransactionStatus,
        PaymentMethod,
        PaymentStatus,
        UserRole,
    )
    from app.models.invoice import FeeStructure, Invoice, InvoiceItem
    from app.models.mpesa_transaction import MpesaTransaction
    from app.models.payment import AuditLog, Payment
    from app.models.refresh_token import RefreshToken
    from app.models.school import School, User
    from app.models.student import SchoolClass, Student, StudentGuardian, Term

    now = datetime.now(timezone.utc)
    school = School(name=f"School {tag}", country="KE", contact_email=f"office@{tag}.test.example")
    s.add(school)
    s.flush()
    bursar = User(school_id=school.id, email=f"bursar@{tag}.test.example", password_hash="x", role=UserRole.BURSAR, full_name="Bursar")
    parent = User(school_id=school.id, email=f"parent@{tag}.test.example", password_hash="x", role=UserRole.PARENT, full_name="Parent")
    term = Term(school_id=school.id, name="Term 1", start_date=now, end_date=now + timedelta(days=90))
    klass = SchoolClass(school_id=school.id, name="Grade 1")
    s.add_all([bursar, parent, term, klass])
    s.flush()
    student = Student(school_id=school.id, class_id=klass.id, admission_number=f"{tag}-1", full_name=f"Kid {tag}")
    fee = FeeStructure(school_id=school.id, term_id=term.id, category=FeeCategory.TUITION, name="Tuition", amount=Decimal("5000"))
    s.add_all([student, fee])
    s.flush()
    invoice = Invoice(
        school_id=school.id, student_id=student.id, term_id=term.id, total_amount=Decimal("5000"),
        due_date=now + timedelta(days=30), status=InvoiceStatus.ISSUED,
    )
    s.add_all([invoice, StudentGuardian(student_id=student.id, user_id=parent.id, relationship_type="mother", status=GuardianLinkStatus.APPROVED)])
    s.flush()
    payment = Payment(
        school_id=school.id, student_id=student.id, invoice_id=invoice.id, amount=Decimal("1000"),
        method=PaymentMethod.CASH, status=PaymentStatus.CONFIRMED, paid_at=now,
    )
    s.add_all([
        payment,
        InvoiceItem(invoice_id=invoice.id, fee_structure_id=fee.id, amount=Decimal("5000")),
        AuditLog(school_id=school.id, user_id=bursar.id, action="SEEDED", entity_type="School", entity_id=school.id),
        MpesaTransaction(trans_id=f"MP{tag}{uuid.uuid4().hex[:8]}", amount=Decimal("1000"), school_id=school.id, status=MpesaTransactionStatus.MATCHED),
        RefreshToken(
            user_id=bursar.id, family_id=uuid.uuid4().hex, token_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            expires_at=now + timedelta(days=30), absolute_expires_at=now + timedelta(days=60),
        ),
    ])
    s.flush()
    return {"school": school.id, "student": student.id, "invoice": invoice.id, "fee": fee.id, "bursar": bursar.id}


@pytest.fixture(scope="module")
def schools(owner):
    """Two unrelated schools with a row in every core table, plus one M-Pesa payment nobody has claimed yet."""
    from app.models.enums import MpesaTransactionStatus
    from app.models.mpesa_transaction import MpesaTransaction

    with Session(owner) as s:
        a, b = _seed_school(s, "a"), _seed_school(s, "b")
        s.add(MpesaTransaction(trans_id="MPUNCLAIMED1", amount=Decimal("700"), school_id=None, status=MpesaTransactionStatus.UNMATCHED))
        s.commit()
    return a, b


# --------------------------------------------------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------------------------------------------------


def _public_tables(conn):
    return set(conn.execute(text(
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')"
    )).scalars())


def _tables_with_school_id(conn):
    return set(conn.execute(text(
        "SELECT table_name FROM information_schema.columns WHERE table_schema = 'public' AND column_name = 'school_id'"
    )).scalars())


def _as_school(conn, school_id):
    conn.execute(text("SELECT set_config('app.current_school_id', :s, true)"), {"s": school_id})


def _refused(conn, sql, params=None):
    """Run `sql` as ledgr_app and return the Postgres error code it failed with (None if it succeeded)."""
    try:
        with conn.begin_nested():
            conn.execute(text(sql), params or {})
    except DBAPIError as exc:
        return exc.orig.pgcode
    return None


# --------------------------------------------------------------------------------------------------------------------
# The role and the catalog
# --------------------------------------------------------------------------------------------------------------------


def test_app_connections_run_as_a_role_that_cannot_skip_rls(owner, app_engine):
    with app_engine.connect() as conn:
        row = conn.execute(text(
            "SELECT current_user, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb FROM pg_roles WHERE rolname = current_user"
        )).one()
    assert tuple(row) == (APP_ROLE, False, False, False, False)
    with owner.connect() as conn:
        owned = conn.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tableowner = :r"), {"r": APP_ROLE}).all()
    assert owned == []  # an owner is exempt from its own table's policies


def test_every_table_has_row_level_security_switched_on(owner):
    with owner.connect() as conn:
        off = conn.execute(text(
            "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND NOT c.relrowsecurity ORDER BY 1"
        )).scalars().all()
    assert off == [], f"RLS is off for {off}: add them to sql/enable_rls.sql and to the migration that creates them"


def test_every_table_has_a_policy_for_the_app_role_unless_it_is_locked_on_purpose(owner):
    with owner.connect() as conn:
        tables = _public_tables(conn)
        with_policy = set(conn.execute(text(
            "SELECT DISTINCT tablename FROM pg_policies WHERE schemaname = 'public' AND :r = ANY(roles)"
        ), {"r": APP_ROLE}).scalars())
    assert tables - with_policy == NO_POLICY


def test_owner_only_tables_have_no_grant_for_the_app_role(owner):
    with owner.connect() as conn:
        granted = conn.execute(text(
            "SELECT DISTINCT table_name FROM information_schema.role_table_grants "
            "WHERE grantee = :r AND table_schema = 'public' AND table_name = ANY(:t)"
        ), {"r": APP_ROLE, "t": sorted(NO_GRANT)}).scalars().all()
    assert granted == []


# --------------------------------------------------------------------------------------------------------------------
# Reading
# --------------------------------------------------------------------------------------------------------------------


def test_the_seed_is_not_empty(owner, schools):
    """The owner (no RLS) sees both schools' rows, so the "sees nothing" checks below are not passing vacuously."""
    with owner.connect() as conn:
        for table in ("users", "students", "student_guardians", "invoices", "invoice_items", "payments", "audit_logs", "refresh_tokens"):
            assert conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() >= 2, table


def test_with_no_school_set_nothing_is_visible(owner, app_engine, schools):
    with owner.connect() as conn:
        tables = _public_tables(conn)
    for table in sorted(tables):
        with app_engine.connect() as conn:
            if table in NO_GRANT:
                assert _refused(conn, f"SELECT count(*) FROM {table}") == INSUFFICIENT_PRIVILEGE, table
                continue
            visible = conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()
        # Unclaimed M-Pesa payments are deliberately visible to every school (enable_rls.sql section 5).
        expected = 1 if table == "mpesa_transactions" else 0
        assert visible == expected, f"{table}: {visible} rows visible with no school set"


def test_a_school_sees_none_of_another_schools_rows_in_any_table(owner, app_engine, schools):
    a, _ = schools
    with owner.connect() as conn:
        tables = _tables_with_school_id(conn) - NO_GRANT
    with app_engine.connect() as conn:
        _as_school(conn, a["school"])
        for table in sorted(tables):
            foreign = conn.execute(text(f"SELECT count(*) FROM {table} WHERE school_id IS DISTINCT FROM :a AND school_id IS NOT NULL"), {"a": a["school"]}).scalar_one()
            assert foreign == 0, f"school A can see {foreign} of another school's rows in {table}"
        assert conn.execute(text("SELECT id FROM schools")).scalars().all() == [a["school"]]
        # ...and it still sees its own, so the policy is not simply "deny everything".
        for table in ("users", "students", "invoices", "payments", "audit_logs"):
            assert conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() >= 1, table


def test_child_tables_follow_their_parents_school(app_engine, schools):
    a, _ = schools
    with app_engine.connect() as conn:
        _as_school(conn, a["school"])
        assert conn.execute(text("SELECT DISTINCT invoice_id FROM invoice_items")).scalars().all() == [a["invoice"]]
        assert conn.execute(text("SELECT DISTINCT student_id FROM student_guardians")).scalars().all() == [a["student"]]


def test_unclaimed_mpesa_payments_are_shared_but_claimed_ones_are_not(app_engine, schools):
    a, _ = schools
    with app_engine.connect() as conn:
        _as_school(conn, a["school"])
        seen = conn.execute(text("SELECT school_id FROM mpesa_transactions ORDER BY school_id NULLS LAST")).scalars().all()
    assert seen == [a["school"], None]


def test_refresh_tokens_are_invisible_even_to_their_own_school(app_engine, schools):
    a, _ = schools
    with app_engine.connect() as conn:
        _as_school(conn, a["school"])
        assert conn.execute(text("SELECT count(*) FROM refresh_tokens")).scalar_one() == 0


# --------------------------------------------------------------------------------------------------------------------
# Writing
# --------------------------------------------------------------------------------------------------------------------


def test_a_school_cannot_insert_rows_for_another_school(app_engine, schools):
    a, b = schools
    with app_engine.connect() as conn:
        _as_school(conn, a["school"])
        assert _refused(
            conn, "INSERT INTO students (id, school_id, admission_number, full_name) VALUES (:id, :b, 'X-1', 'Planted')",
            {"id": str(uuid.uuid4()), "b": b["school"]},
        ) == INSUFFICIENT_PRIVILEGE
        # A child row is judged by its parent: an item hung on school B's invoice is refused too.
        assert _refused(
            conn, "INSERT INTO invoice_items (id, invoice_id, fee_structure_id, amount) VALUES (:id, :inv, :fee, 10)",
            {"id": str(uuid.uuid4()), "inv": b["invoice"], "fee": a["fee"]},
        ) == INSUFFICIENT_PRIVILEGE
        assert _refused(
            conn, "INSERT INTO audit_logs (id, school_id, action, entity_type, entity_id) VALUES (:id, :b, 'X', 'X', 'X')",
            {"id": str(uuid.uuid4()), "b": b["school"]},
        ) == INSUFFICIENT_PRIVILEGE


def test_a_school_cannot_change_or_delete_another_schools_rows(owner, app_engine, schools):
    a, b = schools
    with app_engine.connect() as conn:
        _as_school(conn, a["school"])
        with conn.begin_nested():
            assert conn.execute(text("UPDATE students SET full_name = 'Renamed' WHERE id = :id"), {"id": b["student"]}).rowcount == 0
            assert conn.execute(text("DELETE FROM invoice_items WHERE invoice_id = :id"), {"id": b["invoice"]}).rowcount == 0
            assert conn.execute(text("UPDATE schools SET name = 'Taken' WHERE id = :id"), {"id": b["school"]}).rowcount == 0
        # Moving one of its own rows into school B is refused, not silently allowed.
        assert _refused(conn, "UPDATE students SET school_id = :b WHERE id = :id", {"b": b["school"], "id": a["student"]}) == INSUFFICIENT_PRIVILEGE
        conn.rollback()
    with owner.connect() as conn:
        assert conn.execute(text("SELECT full_name FROM students WHERE id = :id"), {"id": b["student"]}).scalar_one() == "Kid b"
        assert conn.execute(text("SELECT count(*) FROM invoice_items WHERE invoice_id = :id"), {"id": b["invoice"]}).scalar_one() == 1


def test_owner_only_tables_refuse_the_app_role_entirely(app_engine, schools):
    a, _ = schools
    with app_engine.connect() as conn:
        _as_school(conn, a["school"])
        for table in sorted(NO_GRANT):
            assert _refused(conn, f"SELECT * FROM {table}") == INSUFFICIENT_PRIVILEGE, table
        assert _refused(
            conn,
            "INSERT INTO refresh_tokens (id, user_id, family_id, token_hash, expires_at, absolute_expires_at) "
            "VALUES (:id, :u, 'f', :h, now(), now())",
            {"id": str(uuid.uuid4()), "u": a["bursar"], "h": uuid.uuid4().hex},
        ) == INSUFFICIENT_PRIVILEGE


def test_audit_log_is_append_only_for_the_app_role(app_engine, schools):
    a, _ = schools
    with app_engine.connect() as conn:
        _as_school(conn, a["school"])
        assert _refused(conn, "UPDATE audit_logs SET action = 'EDITED'") == INSUFFICIENT_PRIVILEGE
        assert _refused(conn, "DELETE FROM audit_logs") == INSUFFICIENT_PRIVILEGE
        assert _refused(conn, "TRUNCATE audit_logs") == INSUFFICIENT_PRIVILEGE
        assert _refused(
            conn, "INSERT INTO audit_logs (id, school_id, action, entity_type, entity_id) VALUES (:id, :a, 'OK', 'X', 'X')",
            {"id": str(uuid.uuid4()), "a": a["school"]},
        ) is None
        conn.rollback()


def test_the_app_role_cannot_change_the_schema_or_the_policies(app_engine):
    with app_engine.connect() as conn:
        for sql in (
            "ALTER TABLE students DISABLE ROW LEVEL SECURITY",
            "DROP POLICY tenant_isolation ON students",
            "ALTER TABLE students ADD COLUMN planted text",
            "CREATE TABLE planted (id int)",
            "DROP TABLE invoice_items",
        ):
            assert _refused(conn, sql) == INSUFFICIENT_PRIVILEGE, sql


# --------------------------------------------------------------------------------------------------------------------
# The application's own tenant hook (core/database.py _reapply_tenant_context)
# --------------------------------------------------------------------------------------------------------------------


def test_the_session_hook_keeps_the_school_across_commits(app_engine, schools):
    from app.models.student import Student

    a, _ = schools
    with Session(app_engine) as s:
        s.info["school_id"] = a["school"]  # what get_school_scope stores for a signed-in request
        assert {st.school_id for st in s.scalars(select(Student))} == {a["school"]}
        s.commit()  # the next query starts a new transaction, where set_config(..., true) has expired
        assert {st.school_id for st in s.scalars(select(Student))} == {a["school"]}


def test_a_session_without_a_school_sees_no_students(app_engine, schools):
    from app.models.student import Student

    with Session(app_engine) as s:
        assert s.scalars(select(Student)).all() == []


def test_the_student_import_works_as_the_restricted_role(app_engine, schools):
    """It inserts into seven tables in bulk, so a missing policy would stop every school's import in production."""
    from datetime import date

    from app.models.student import StudentGuardian
    from app.services.student_import_file import ParsedFile, StudentRow
    from app.services.student_import_service import import_students, preview

    a, _ = schools
    rows = [
        StudentRow(row=2, admission_number="IMP-1", full_name="Linked Kid", class_name="New Grade", parent_name="Parent",
                   parent_phone="+254700000001", parent_email="parent@a.test.example", opening_balance=Decimal("100")),
        # Taken at the other school, whose rows this one can't see: both are free to use here.
        StudentRow(row=3, admission_number="b-1", full_name="Invited Kid", parent_name="New Parent",
                   parent_phone="+254700000002", parent_email="parent@b.test.example"),
    ]
    parsed = ParsedFile(rows=rows, row_count=2)
    with Session(app_engine, autoflush=False) as s:
        s.info["school_id"] = a["school"]
        assert preview(s, a["school"], parsed).can_import
        result = import_students(
            s, a["school"], a["bursar"], parsed, balances_due=date.today() + timedelta(days=7), create_grades=True
        )
        assert (result.students_added, result.parents_linked, result.parents_invited, result.grades_added) == (2, 1, 1, 1)
        assert len(s.scalars(select(StudentGuardian)).all()) == 2  # the seeded link and the new one
        s.rollback()  # the other tests count this school's rows
