"""What counts as overdue: an open invoice with money owing, a whole day or more past its due date.

The stored status is only refreshed when a payment changes, so every screen has to work from the due date."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.models.enums import GuardianLinkStatus, InvoiceStatus
from app.models.student import StudentGuardian
from app.services import document_style, parent_data_service
from app.services.aging_service import get_aging_report
from app.services.analytics_service import get_overdue_invoices, get_summary_stats
from app.services.invoice_service import recalculate_invoice_status
from tests.conftest import needs_db

pytestmark = needs_db

CASES = [
    # stored status, paid, hours past due, overdue?
    (InvoiceStatus.ISSUED, "0", 48, True),
    (InvoiceStatus.PARTIALLY_PAID, "4000", 48, True),
    (InvoiceStatus.OVERDUE, "0", 48, True),
    (InvoiceStatus.ISSUED, "0", 12, False),  # still the due date itself
    (InvoiceStatus.OVERDUE, "0", -72, False),  # the due date was moved later after it went overdue
    (InvoiceStatus.PAID, "10000", 48, False),
    (InvoiceStatus.CANCELLED, "0", 48, False),
    (InvoiceStatus.DRAFT, "0", 48, False),
]


@pytest.mark.parametrize("status,paid,hours,overdue", CASES)
def test_every_screen_agrees_on_what_is_overdue(db, world, status, paid, hours, overdue):
    inv = world.invoice
    inv.status, inv.amount_paid = status, Decimal(paid)
    inv.due_date = datetime.now(timezone.utc) - timedelta(hours=hours)
    db.add(StudentGuardian(student_id=world.student.id, user_id=world.parent.id, relationship_type="mother",
                           status=GuardianLinkStatus.APPROVED))
    db.commit()

    assert get_summary_stats(db, world.school.id).overdue_count == int(overdue)
    assert len(get_overdue_invoices(db, world.school.id)) == int(overdue)
    assert parent_data_service.get_children_overview(db, world.parent.id)[0]["overdue_invoice_count"] == int(overdue)
    late = [b for b in get_aging_report(db, world.school.id).buckets if b.key != "current"]
    assert sum(b.count for b in late) == int(overdue)


@pytest.mark.parametrize("hours,expected", [(12, InvoiceStatus.ISSUED), (48, InvoiceStatus.OVERDUE)])
def test_recalculating_does_not_mark_an_invoice_overdue_on_its_due_date(db, world, hours, expected):
    world.invoice.due_date = datetime.now(timezone.utc) - timedelta(hours=hours)
    db.commit()
    assert recalculate_invoice_status(db, world.invoice.id).status == expected


def test_documents_do_not_say_overdue_on_the_due_date():
    due = datetime.now(timezone.utc) - timedelta(hours=12)
    assert document_style.invoice_status_label("ISSUED", due, Decimal("10")) == "Unpaid"
