"""Test setup.

Pure-logic tests (tokens, amount rules, crypto) run anywhere. Tests that touch
the database run only when TEST_DATABASE_URL points at a Postgres database whose
NAME CONTAINS "test" — they create and wipe tables, so they must never be pointed
at Supabase/production. Example (from backend/):

    createdb ledgr_test
    set TEST_DATABASE_URL=postgresql://postgres:password@localhost:5432/ledgr_test   (Windows)
    export TEST_DATABASE_URL=postgresql://postgres:password@localhost:5432/ledgr_test (Linux/macOS)
    pytest

The environment is overridden BEFORE the app is imported, so a developer's real
backend/.env (with its production-ish DATABASE_URL / APP_DATABASE_URL) can't leak in.
"""

import os
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

TEST_DB_URL = os.environ.get("TEST_DATABASE_URL")

if TEST_DB_URL:
    _db_name = TEST_DB_URL.rsplit("/", 1)[-1].split("?")[0]
    if "test" not in _db_name.lower():
        raise RuntimeError(
            f"Refusing to run: TEST_DATABASE_URL database name {_db_name!r} must contain 'test' "
            "(the suite drops and recreates tables)."
        )

# Never read backend/.env: it holds a developer's real M-Pesa, SMTP, SMS and AI credentials (app/core/config.py).
os.environ["LEDGR_ENV_FILE"] = ""
os.environ["DATABASE_URL"] = TEST_DB_URL or "postgresql://nobody:nothing@127.0.0.1:1/ledgr_test"
os.environ["APP_DATABASE_URL"] = os.environ["DATABASE_URL"]  # never fall through to a real .env value
os.environ["JWT_SECRET"] = "test-secret-test-secret-test-secret-123456"
os.environ["ENVIRONMENT"] = "development"
os.environ["REDIS_URL"] = ""
os.environ["SENTRY_DSN"] = ""
os.environ["MESSAGE_ENCRYPTION_KEYS"] = "1:" + "QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUE="

needs_db = pytest.mark.skipif(not TEST_DB_URL, reason="set TEST_DATABASE_URL to a Postgres database named *test* to run")


@pytest.fixture(scope="session")
def _schema():
    if not TEST_DB_URL:
        pytest.skip("no TEST_DATABASE_URL")
    import app.models  # noqa: F401 — registers every table on Base.metadata
    import app.models.ml  # noqa: F401 — not re-exported by app.models, so import it or its table is never created
    from app.core.database import Base, system_engine

    Base.metadata.drop_all(system_engine)
    Base.metadata.create_all(system_engine)
    yield
    Base.metadata.drop_all(system_engine)


@pytest.fixture()
def db(_schema):
    """A fresh session on an empty database for every test."""
    from sqlalchemy import text
    from app.core.database import Base, SystemSessionLocal, system_engine

    with system_engine.begin() as conn:
        tables = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
        conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    session = SystemSessionLocal()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


@pytest.fixture()
def world(db):
    """A school with a bursar, a parent, a student and one unpaid KES 10,000 invoice."""
    from app.models.invoice import Invoice
    from app.models.school import School, User
    from app.models.student import Student, Term
    from app.models.enums import InvoiceStatus, UserRole

    school = School(name="Test Academy", country="KE", contact_email="office@test.example")
    db.add(school)
    db.flush()
    bursar = User(
        school_id=school.id, email=f"b-{uuid.uuid4().hex[:6]}@test.example", password_hash="x",
        role=UserRole.BURSAR, full_name="Bursar",
    )
    parent = User(
        school_id=school.id, email=f"p-{uuid.uuid4().hex[:6]}@test.example", password_hash="x",
        role=UserRole.PARENT, full_name="Parent",
    )
    student = Student(school_id=school.id, admission_number="1001", full_name="Kid One")
    term = Term(
        school_id=school.id, name="Term 1", start_date=datetime.now(timezone.utc),
        end_date=datetime.now(timezone.utc) + timedelta(days=90),
    )
    db.add_all([bursar, parent, student, term])
    db.flush()
    invoice = Invoice(
        school_id=school.id, student_id=student.id, term_id=term.id, total_amount=Decimal("10000.00"),
        due_date=datetime.now(timezone.utc) + timedelta(days=30), status=InvoiceStatus.ISSUED,
    )
    db.add(invoice)
    db.commit()

    class W:
        pass

    w = W()
    w.school, w.bursar, w.parent, w.student, w.term, w.invoice = school, bursar, parent, student, term, invoice
    return w


PHONE_KEY_SQL = r"""
CREATE OR REPLACE FUNCTION ledgr_phone_key(p text) RETURNS text
LANGUAGE sql IMMUTABLE
SET search_path = pg_catalog, pg_temp
AS $$
  SELECT CASE
    WHEN d = '' THEN NULL
    WHEN d LIKE '00%' THEN substr(d, 3)
    WHEN d LIKE '0%' THEN '254' || substr(d, 2)
    WHEN d LIKE '254%' AND length(d) >= 12 THEN d
    WHEN length(d) IN (9, 10) AND left(d, 1) IN ('7', '1') THEN '254' || d
    ELSE d
  END
  FROM (SELECT regexp_replace(coalesce(p, ''), '\D', '', 'g') AS d) t
$$
"""


def install_phone_key_function(db) -> None:
    """The ledgr_phone_key() SQL function comes from an Alembic migration (a8f3c1d6e2b9), not from the models,
    so a schema built with create_all doesn't have it. Tests that go through phone matching install the same
    definition here so they exercise the real logic."""
    from sqlalchemy import text

    db.execute(text(PHONE_KEY_SQL))
    db.commit()


def fake_request():
    """A real starlette Request for tests that call a rate-limited route function directly instead of going
    through HTTP: slowapi insists on one. Also clears the limiter so call counts from other tests (all
    arriving from the same fake client address) can't leak in."""
    from starlette.requests import Request

    from app.core.rate_limit import limiter

    limiter.reset()
    return Request({"type": "http", "method": "POST", "path": "/", "headers": [], "query_string": b"", "client": ("203.0.113.9", 4321)})


def use_global_mpesa(db, school, monkeypatch, callback_url: str = "https://api.example/api/payments/mpesa/callback?token=s"):
    """Puts a school on the server-wide M-Pesa settings (mode GLOBAL), which is how a single-school install, and the
    first school after the upgrade migration, works. New schools start OFF, so tests that exercise the original
    STK / paybill flow call this first."""
    from app.core.config import settings

    school.mpesa_mode = "GLOBAL"
    db.commit()
    for name, value in (
        ("mpesa_consumer_key", "global-key"), ("mpesa_consumer_secret", "global-secret"),
        ("mpesa_shortcode", "174379"), ("mpesa_passkey", "global-passkey"), ("mpesa_callback_url", callback_url),
    ):
        monkeypatch.setattr(settings, name, value)


@pytest.fixture(autouse=True)
def _fresh_mpesa_token_cache():
    """Daraja tokens are remembered per process (see services/mpesa_service.py). Tests must start with none."""
    from app.services.mpesa_service import clear_token_cache

    clear_token_cache()
    yield
    clear_token_cache()
