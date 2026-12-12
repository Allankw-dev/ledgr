"""The status people see on an invoice follows its due date, whatever was last stored, and is the same on every
screen and document."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from reportlab import rl_config

from app.core.rate_limit import limiter
from app.core.security import create_access_token
from app.main import app
from app.models.enums import GuardianLinkStatus, InvoiceStatus
from app.models.student import StudentGuardian
from app.services import parent_data_service
from app.services.subscription_service import invalidate_school_state
from tests.conftest import needs_db
from tests.test_documents import pdf_text

pytestmark = needs_db

CASES = [
    # stored status, paid, days past due, shown, shown on documents
    ("ISSUED", "0", 2, "OVERDUE", "Overdue"),
    ("PARTIALLY_PAID", "4000", 2, "OVERDUE", "Overdue"),
    ("ISSUED", "0", 0.5, "ISSUED", "Unpaid"),  # still the due date itself
    ("OVERDUE", "0", -5, "ISSUED", "Unpaid"),  # the due date was moved later
    ("OVERDUE", "4000", -5, "PARTIALLY_PAID", "Partially paid"),
    ("PAID", "10000", 2, "PAID", "Paid"),
    ("CANCELLED", "0", 2, "CANCELLED", "Cancelled"),
]


@pytest.fixture()
def http(db, world, monkeypatch):
    monkeypatch.setattr(rl_config, "pageCompression", 0)  # so the words in a PDF can be read
    limiter.reset()
    invalidate_school_state(world.school.id)
    db.add(StudentGuardian(student_id=world.student.id, user_id=world.parent.id, relationship_type="mother",
                           status=GuardianLinkStatus.APPROVED))
    db.commit()
    yield TestClient(app)
    invalidate_school_state(world.school.id)
    limiter.reset()


def _as(user, role, w):
    return {"Authorization": "Bearer " + create_access_token(user.id, w.school.id, role)}


def _set(db, w, status, paid, days):
    w.invoice.status, w.invoice.amount_paid = InvoiceStatus(status), Decimal(paid)
    w.invoice.due_date = datetime.now(timezone.utc) - timedelta(days=days)
    db.commit()


@pytest.mark.parametrize("stored,paid,days,shown,label", CASES)
def test_every_screen_and_document_shows_the_same_status(db, world, http, stored, paid, days, shown, label):
    _set(db, world, stored, paid, days)
    bursar, parent = _as(world.bursar, "BURSAR", world), _as(world.parent, "PARENT", world)

    assert http.get("/api/invoices", headers=bursar).json()["items"][0]["status"] == shown
    assert http.get("/api/parent/students", headers=parent).json()[0]["invoices"][0]["status"] == shown
    assert parent_data_service.get_invoice_details(db, world.parent.id)[0]["status"] == shown
    assert parent_data_service.get_invoice_breakdown(db, world.parent.id)[0]["status"] == shown

    assert label in pdf_text(http.get(f"/api/invoices/{world.invoice.id}/pdf", headers=bursar).content)
    assert label in pdf_text(http.get(f"/api/students/{world.student.id}/statement", headers=bursar).content)
    if stored != "CANCELLED":  # the export leaves voided invoices out
        export = http.get(f"/api/reports/bursar-export?term_id={world.term.id}&format=csv", headers=bursar)
        assert label in export.text


@pytest.mark.parametrize("stored,paid,days,shown,label", CASES)
def test_filtering_the_list_by_status_matches_what_is_shown(db, world, http, stored, paid, days, shown, label):
    _set(db, world, stored, paid, days)
    found = [
        s.value for s in InvoiceStatus
        if http.get(f"/api/invoices?status={s.value}", headers=_as(world.bursar, "BURSAR", world)).json()["meta"]["total"]
    ]
    assert found == [shown]


def test_moving_the_due_date_returns_the_new_status(db, world, http):
    _set(db, world, "OVERDUE", "0", 10)
    later = (datetime.now(timezone.utc) + timedelta(days=10)).isoformat()
    res = http.patch(f"/api/invoices/{world.invoice.id}", json={"due_date": later}, headers=_as(world.bursar, "BURSAR", world))
    assert res.status_code == 200 and res.json()["status"] == "ISSUED"


def test_voiding_a_late_invoice_shows_it_cancelled(db, world, http):
    _set(db, world, "ISSUED", "0", 10)
    res = http.post(f"/api/invoices/{world.invoice.id}/void", headers=_as(world.bursar, "BURSAR", world))
    assert res.status_code == 200 and res.json()["status"] == "CANCELLED"
