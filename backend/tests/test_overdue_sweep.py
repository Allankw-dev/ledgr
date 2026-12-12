"""The daily overdue sweep: who gets queued, never sent inline, never twice."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.models.enums import GuardianLinkStatus, InvoiceStatus, UserRole
from app.models.invoice import Invoice, InvoiceReminderLog
from app.models.job import Job
from app.models.payment_plan import PaymentPlan, PaymentPlanInstallment, PaymentPlanStatus
from app.models.school import User
from app.models.student import Student, StudentGuardian, Term
from app.services import notification_service, overdue_automation_service
from app.services.overdue_automation_service import CHUNK, run_overdue_reminder_sweep
from app.services.payment_plan_service import get_active_plan, get_installment_progress
from tests.conftest import needs_db

pytestmark = needs_db


@pytest.fixture(autouse=True)
def _no_inline_sending(monkeypatch):
    """The sweep must never call a provider itself — only the job worker does."""
    def boom(*a, **k):
        raise AssertionError("the sweep sent a message inline")
    monkeypatch.setattr(notification_service, "send_email", boom)
    monkeypatch.setattr(notification_service, "send_sms", boom)
    monkeypatch.setattr(notification_service, "send_message_to_guardian", boom)


def _overdue(db, w, days, link=GuardianLinkStatus.APPROVED):
    w.invoice.due_date = datetime.now(timezone.utc) - timedelta(days=days)
    if link:
        db.add(StudentGuardian(student_id=w.student.id, user_id=w.parent.id, relationship_type="mother", status=link))
    db.commit()


def _days_pass(db, w, days):
    """Moves the invoice and its reminder history back, as if this many days had gone by."""
    w.invoice.due_date -= timedelta(days=days)
    for log in db.execute(select(InvoiceReminderLog)).scalars():
        log.sent_at -= timedelta(days=days)
    db.commit()


def _kinds(db):
    return sorted(j.kind for j in db.execute(select(Job)).scalars())


def test_queues_email_and_sms_and_logs_the_tier(db, world):
    _overdue(db, world, days=2)
    result = run_overdue_reminder_sweep(db, world.school.id)
    assert (result.invoices_checked, result.reminders_sent, result.errors) == (1, 1, [])
    assert _kinds(db) == ["send_email", "send_sms"]
    assert db.execute(select(InvoiceReminderLog.tier)).scalar_one() == 1
    body = db.execute(select(Job).where(Job.kind == "send_sms")).scalar_one().payload["text"]
    assert "Kid One" in body or "Test Academy" in body


@pytest.mark.parametrize("status,paid", [(InvoiceStatus.ISSUED, "0"), (InvoiceStatus.PARTIALLY_PAID, "4000")])
def test_a_late_invoice_is_reminded_whatever_its_stored_status(db, world, status, paid):
    """Nothing flips the stored status when a due date passes, so the sweep has to go by the due date."""
    _overdue(db, world, days=2)
    world.invoice.status, world.invoice.amount_paid = status, Decimal(paid)
    db.commit()
    assert run_overdue_reminder_sweep(db, world.school.id).reminders_sent == 1
    assert _kinds(db) == ["send_email", "send_sms"]


def test_running_again_does_not_message_twice(db, world):
    _overdue(db, world, days=2)
    run_overdue_reminder_sweep(db, world.school.id)
    again = run_overdue_reminder_sweep(db, world.school.id)
    assert again.reminders_sent == 0
    assert len(_kinds(db)) == 2 and db.execute(select(func.count()).select_from(InvoiceReminderLog)).scalar_one() == 1


def test_escalates_tier_as_days_pass_but_never_repeats_a_tier(db, world):
    _overdue(db, world, days=2)
    run_overdue_reminder_sweep(db, world.school.id)  # tier 1
    _days_pass(db, world, 6)
    assert run_overdue_reminder_sweep(db, world.school.id).reminders_sent == 1  # tier 2
    _days_pass(db, world, 7)
    assert run_overdue_reminder_sweep(db, world.school.id).reminders_sent == 1  # tier 3
    _days_pass(db, world, 30)
    assert run_overdue_reminder_sweep(db, world.school.id).reminders_sent == 0  # capped at tier 3
    assert sorted(db.execute(select(InvoiceReminderLog.tier)).scalars()) == [1, 2, 3]


def test_a_long_overdue_invoice_starts_at_the_first_reminder(db, world):
    """Parents who were never reminded must not get a "Final notice" first, or three notices in three days."""
    _overdue(db, world, days=90)
    sent = []
    for _ in range(15):
        sent.append(run_overdue_reminder_sweep(db, world.school.id).reminders_sent)
        _days_pass(db, world, 1)
    assert [day for day, n in enumerate(sent) if n] == [0, 6, 13]
    assert sorted(db.execute(select(InvoiceReminderLog.tier)).scalars()) == [1, 2, 3]


def test_a_backlog_of_old_invoices_is_spread_over_several_runs(db, world, monkeypatch):
    monkeypatch.setattr(overdue_automation_service, "BACKLOG_PER_RUN", 2)
    _late_students(db, world, 3, days=60)
    _late_students(db, world, 4, days=2)  # newly late: never held back by the backlog
    _late_students(db, world, 3, days=61, linked=False)  # nobody to message: must not use up the allowance
    assert [run_overdue_reminder_sweep(db, world.school.id).reminders_sent for _ in range(3)] == [2 + 4, 1, 0]


def test_not_overdue_long_enough_is_left_alone(db, world):
    _overdue(db, world, days=0)  # due today: the first tier needs 1 day
    assert run_overdue_reminder_sweep(db, world.school.id).reminders_sent == 0
    assert _kinds(db) == []


def test_invoice_with_no_guardian_is_skipped_quietly(db, world):
    _overdue(db, world, days=5, link=None)
    result = run_overdue_reminder_sweep(db, world.school.id)
    assert (result.invoices_checked, result.reminders_sent, result.errors) == (1, 0, [])
    assert _kinds(db) == [] and db.execute(select(func.count()).select_from(InvoiceReminderLog)).scalar_one() == 0


def test_paid_invoices_are_not_chased(db, world):
    _overdue(db, world, days=5)
    world.invoice.amount_paid = world.invoice.total_amount
    db.commit()
    assert run_overdue_reminder_sweep(db, world.school.id).invoices_checked == 0


@pytest.mark.parametrize("status", [GuardianLinkStatus.PENDING, GuardianLinkStatus.REJECTED])
def test_unapproved_guardians_are_never_messaged(db, world, status):
    _overdue(db, world, days=5, link=status)
    assert run_overdue_reminder_sweep(db, world.school.id).reminders_sent == 0
    assert _kinds(db) == []


def test_every_approved_guardian_is_queued(db, world):
    _overdue(db, world, days=5)
    dad = User(school_id=world.school.id, email="dad@test.example", password_hash="x", role=UserRole.PARENT, full_name="Dad")
    db.add(dad)
    db.flush()
    db.add(StudentGuardian(student_id=world.student.id, user_id=dad.id, relationship_type="father", status=GuardianLinkStatus.APPROVED))
    db.commit()
    run_overdue_reminder_sweep(db, world.school.id)
    assert _kinds(db) == ["send_email", "send_email", "send_sms", "send_sms"]
    assert db.execute(select(func.count()).select_from(InvoiceReminderLog)).scalar_one() == 1  # one log per invoice


def _plan(db, w, *installments, status=PaymentPlanStatus.ACTIVE):
    """A payment plan on the world's invoice: (amount, days until due), negative days for already due."""
    now = datetime.now(timezone.utc)
    plan = PaymentPlan(invoice_id=w.invoice.id, student_id=w.student.id, school_id=w.school.id, status=status, rationale="r")
    plan.installments = [
        PaymentPlanInstallment(sequence=i, amount=Decimal(amount), due_date=now + timedelta(days=days))
        for i, (amount, days) in enumerate(installments)
    ]
    db.add(plan)
    db.commit()


@pytest.mark.parametrize("paid,installments,reminded", [
    ("0", [("5000", 3), ("5000", 10)], 0),  # nothing due yet
    ("5000", [("5000", -3), ("5000", 4)], 0),  # first one paid on time
    ("0", [("5000", -0.5), ("5000", 7)], 0),  # due today: not missed yet
    ("2000", [("5000", -3), ("5000", 4)], 1),  # first one only part paid
    ("0", [("5000", -10), ("5000", -3)], 1),  # plan abandoned
    ("4000", [("3000", -3), ("3000", 4)], 1),  # the 4000 came before the plan, so it doesn't cover an instalment
    ("7000", [("3000", -3), ("3000", 4)], 0),
])
def test_a_family_keeping_up_with_its_plan_is_not_chased(db, world, paid, installments, reminded):
    _overdue(db, world, days=30)
    world.invoice.amount_paid = Decimal(paid)
    _plan(db, world, *installments)
    assert run_overdue_reminder_sweep(db, world.school.id).reminders_sent == reminded


def test_a_cancelled_plan_does_not_stop_reminders(db, world):
    _overdue(db, world, days=30)
    _plan(db, world, ("10000", 5), status=PaymentPlanStatus.CANCELLED)
    assert run_overdue_reminder_sweep(db, world.school.id).reminders_sent == 1


def test_money_paid_before_the_plan_does_not_count_towards_it(db, world):
    """Instalments split what was still owed when the plan was made."""
    world.invoice.amount_paid = Decimal("4000")
    _plan(db, world, ("3000", 5), ("3000", 10))
    plan = get_active_plan(db, world.invoice.id)
    assert [p.paid for p in get_installment_progress(db, plan)] == [False, False]
    world.invoice.amount_paid = Decimal("7000")
    db.commit()
    assert [p.paid for p in get_installment_progress(db, plan)] == [True, False]
    assert plan.status == PaymentPlanStatus.ACTIVE
    world.invoice.amount_paid = Decimal("10000")
    db.commit()
    assert [p.paid for p in get_installment_progress(db, plan)] == [True, True]
    assert plan.status == PaymentPlanStatus.COMPLETED


def _late_students(db, w, n, *, days, linked=True):
    """n invoices, each with its own student and parent."""
    term = db.execute(select(Term)).scalars().first()
    for i in range(n):
        key = f"{days}-{i}"
        parent = User(school_id=w.school.id, email=f"bp{key}@test.example", password_hash="x", role=UserRole.PARENT, full_name=f"P{key}")
        kid = Student(school_id=w.school.id, admission_number=f"b{key}", full_name=f"Kid {key}")
        db.add_all([parent, kid])
        db.flush()
        if linked:
            db.add(StudentGuardian(student_id=kid.id, user_id=parent.id, relationship_type="mother", status=GuardianLinkStatus.APPROVED))
        db.add(Invoice(school_id=w.school.id, student_id=kid.id, term_id=term.id, total_amount=Decimal("1000"),
                       due_date=datetime.now(timezone.utc) - timedelta(days=days), status=InvoiceStatus.ISSUED))
    db.commit()


def test_big_school_commits_in_chunks_and_queues_everyone(db, world):
    n = CHUNK + 15
    _late_students(db, world, n, days=3)
    result = run_overdue_reminder_sweep(db, world.school.id)
    assert result.invoices_checked == n and result.reminders_sent == n
    assert db.execute(select(func.count()).select_from(Job)).scalar_one() == 2 * n
    assert db.execute(select(func.count()).select_from(InvoiceReminderLog)).scalar_one() == n
