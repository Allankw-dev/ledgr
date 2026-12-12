from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core import cache
from app.core.deps import CurrentUser, get_current_user, get_school_scope, require_roles
from app.core.rate_limit import limiter
from app.schemas.invoice import (
    GenerateInvoiceRequest,
    BulkGenerateRequest,
    BulkGenerateResult,
    InvoiceResponse,
    InvoiceListItem,
    UpdateInvoiceRequest,
)
from app.schemas.pagination import Page, PageMeta
from app.schemas.risk import RiskAssessmentResponse, RiskFactorsResponse
from app.schemas.payment_plan import PaymentPlanResponse, InstallmentResponse
from app.schemas.payment import PaymentResponse
from app.schemas.guardian_request import SendReminderResponse, ReminderRecipientResult
from app.models.student import Student, SchoolClass, StudentGuardian
from app.models.invoice import Invoice
from app.models.payment import Payment
from app.models.payment_plan import PaymentPlan, PaymentPlanStatus
from app.models.school import School, User
from app.models.enums import PaymentStatus, GuardianLinkStatus, InvoiceStatus
from app.services.audit_service import log_audit
from app.services.invoice_service import generate_invoice_for_student, generate_invoices_bulk, shown_status, shown_status_expr
from app.services.risk_scoring import compute_risk_score
from app.services.payment_plan_service import recommend_payment_plan
from app.services.notification_service import send_reminder_to_guardian

router = APIRouter(
    prefix="/api/invoices",
    tags=["invoices"],
    dependencies=[Depends(require_roles("SCHOOL_ADMIN", "BURSAR"))],
)

MAX_PAGE_SIZE = 100


def _invoice_response(invoice: Invoice) -> InvoiceResponse:
    return InvoiceResponse.model_validate(invoice).model_copy(update={"status": shown_status(invoice).value})


@router.get("", response_model=Page[InvoiceListItem])
def list_invoices(
    page: int = 1,
    page_size: int = 25,
    status: str | None = None,
    term_id: str | None = None,
    school_id: str = Depends(get_school_scope),
    db: Session = Depends(get_db),
):
    page = max(page, 1)
    page_size = min(max(page_size, 1), MAX_PAGE_SIZE)

    base_filters = [Invoice.school_id == school_id]
    if status:
        base_filters.append(shown_status_expr() == status)
    if term_id:
        base_filters.append(Invoice.term_id == term_id)

    total = db.execute(select(func.count()).select_from(Invoice).where(*base_filters)).scalar_one()

    rows = db.execute(
        select(Invoice, Student, SchoolClass)
        .join(Student, Invoice.student_id == Student.id)
        .outerjoin(SchoolClass, Student.class_id == SchoolClass.id)
        .where(*base_filters)
        # A bulk run gives every invoice one due date; without a tie-break, pages repeat some and skip others.
        .order_by(Invoice.due_date, Student.full_name, Invoice.id)
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()

    invoice_ids = [invoice.id for invoice, _, _ in rows]
    active_plan_invoice_ids: set[str] = set()
    if invoice_ids:
        plan_rows = db.execute(
            select(PaymentPlan.invoice_id).where(
                PaymentPlan.invoice_id.in_(invoice_ids), PaymentPlan.status == PaymentPlanStatus.ACTIVE
            )
        ).scalars().all()
        active_plan_invoice_ids = set(plan_rows)

    # Voided invoices whose student already has a new one for the same term.
    voided = [(invoice.student_id, invoice.term_id) for invoice, _, _ in rows if invoice.status == InvoiceStatus.CANCELLED]
    replaced: set[tuple[str, str]] = set()
    if voided:
        replaced = {
            (student_id, live_term_id)
            for student_id, live_term_id in db.execute(
                select(Invoice.student_id, Invoice.term_id).where(
                    Invoice.student_id.in_({student_id for student_id, _ in voided}),
                    Invoice.status != InvoiceStatus.CANCELLED,
                )
            )
        }

    items = [
        InvoiceListItem(
            **_invoice_response(invoice).model_dump(),
            student_name=student.full_name,
            class_name=school_class.name if school_class else "—",
            has_active_payment_plan=invoice.id in active_plan_invoice_ids,
            can_replace=(
                invoice.status == InvoiceStatus.CANCELLED
                and student.is_active
                and (invoice.student_id, invoice.term_id) not in replaced
            ),
        )
        for invoice, student, school_class in rows
    ]

    return Page(
        items=items,
        meta=PageMeta(page=page, page_size=page_size, total=total, has_more=(page * page_size) < total),
    )


@router.post("", response_model=InvoiceResponse, status_code=201)
@limiter.limit("60/minute")
def create_invoice(
    request: Request,  # required by @limiter.limit — unused otherwise
    data: GenerateInvoiceRequest,
    school_id: str = Depends(get_school_scope),
    db: Session = Depends(get_db),
    actor: CurrentUser = Depends(get_current_user),
):
    # commit=False so the invoice and its audit entry land in ONE transaction.
    invoice = generate_invoice_for_student(
        db, school_id, data.student_id, data.term_id, data.due_date, commit=False
    )
    log_audit(
        db,
        school_id=invoice.school_id,
        action="INVOICE_CREATED",
        entity_type="Invoice",
        entity_id=invoice.id,
        user_id=actor.user_id,
        metadata={
            "student_id": invoice.student_id,
            "term_id": invoice.term_id,
            "total_amount": str(invoice.total_amount),
            "due_date": invoice.due_date.isoformat(),
        },
    )
    db.commit()
    db.refresh(invoice)
    cache.bump(invoice.school_id, "fin")
    return _invoice_response(invoice)


@router.patch("/{invoice_id}", response_model=InvoiceResponse)
@limiter.limit("120/minute")
def update_invoice(
    request: Request,
    invoice_id: str,
    data: UpdateInvoiceRequest,
    school_id: str = Depends(get_school_scope),
    db: Session = Depends(get_db),
    actor: CurrentUser = Depends(get_current_user),
):
    """Corrects a wrong due date after the fact — e.g. it was generated
    with the wrong term's deadline. Nothing money-related is editable here;
    see /void for invoices that need to be undone entirely."""
    invoice = db.execute(
        select(Invoice).where(Invoice.id == invoice_id, Invoice.school_id == school_id)
    ).scalar_one_or_none()
    if not invoice:
        raise HTTPException(404, "Invoice not found")
    if invoice.status == InvoiceStatus.CANCELLED:
        raise HTTPException(409, "This invoice has been voided and can no longer be edited")

    old_due = invoice.due_date
    invoice.due_date = data.due_date
    log_audit(
        db,
        school_id=school_id,
        action="INVOICE_DUE_DATE_CHANGED",
        entity_type="Invoice",
        entity_id=invoice.id,
        user_id=actor.user_id,
        metadata={"from": old_due.isoformat(), "to": data.due_date.isoformat()},
    )
    db.commit()
    db.refresh(invoice)
    return _invoice_response(invoice)


@router.post("/{invoice_id}/void", response_model=InvoiceResponse)
@limiter.limit("60/minute")
def void_invoice(
    request: Request,
    invoice_id: str,
    school_id: str = Depends(get_school_scope),
    db: Session = Depends(get_db),
    actor: CurrentUser = Depends(get_current_user),
):
    """Cancels an invoice that was generated by mistake — wrong student,
    wrong term, wrong fees, etc. POST /api/invoices then bills the student
    again for the term if they still owe something. Only allowed while
    amount_paid is still zero: once real money has been recorded against
    an invoice, voiding it would silently orphan that payment history, so
    that case needs a manual correction instead of a one-click undo."""
    # Locked, so a payment being recorded at this moment is seen rather than orphaned.
    invoice = db.execute(
        select(Invoice).where(Invoice.id == invoice_id, Invoice.school_id == school_id).with_for_update()
    ).scalar_one_or_none()
    if not invoice:
        raise HTTPException(404, "Invoice not found")
    if invoice.amount_paid > 0:
        raise HTTPException(409, "Can't void an invoice with payments already recorded against it")
    if invoice.status == InvoiceStatus.CANCELLED:
        raise HTTPException(409, "This invoice is already voided")

    invoice.status = InvoiceStatus.CANCELLED
    log_audit(
        db,
        school_id=school_id,
        action="INVOICE_VOIDED",
        entity_type="Invoice",
        entity_id=invoice.id,
        user_id=actor.user_id,
        metadata={"student_id": invoice.student_id, "term_id": invoice.term_id, "total_amount": str(invoice.total_amount)},
    )
    db.commit()
    cache.bump(school_id, "fin")
    db.refresh(invoice)
    return _invoice_response(invoice)


@router.post("/bulk-generate", response_model=BulkGenerateResult, status_code=207)
@limiter.limit("10/hour")
def bulk_generate_invoices(
    request: Request,  # required by @limiter.limit — unused otherwise; also loops every active student, so this is deliberately tight
    data: BulkGenerateRequest,
    school_id: str = Depends(get_school_scope),
    db: Session = Depends(get_db),
    actor: CurrentUser = Depends(get_current_user),
):
    """Generates one invoice per active student in a class/school for a term."""
    query = select(Student).where(Student.school_id == school_id, Student.is_active == True)  # noqa: E712
    targets = data.target_class_ids()
    if targets:
        query = query.where(Student.class_id.in_(targets))
    students = db.execute(query).scalars().all()

    # Batched: ~a dozen round trips for the whole school instead of ~5 per student (see the
    # function's docstring). Behaviour per student is unchanged.
    created, errors = generate_invoices_bulk(db, school_id, students, data.term_id, data.due_date)
    skipped = len(errors)

    # One entry for the whole run: who ran it, for which term/classes, and what came of it.
    log_audit(
        db,
        school_id=school_id,
        action="BULK_INVOICES_GENERATED",
        entity_type="Term",
        entity_id=data.term_id,
        user_id=actor.user_id,
        metadata={
            "class_ids": targets or "whole school",
            "created": created,
            "skipped": skipped,
            "due_date": data.due_date.isoformat(),
        },
    )
    db.commit()

    return BulkGenerateResult(created=created, skipped=skipped, errors=errors)


@router.get("/{invoice_id}/risk", response_model=RiskAssessmentResponse)
def get_invoice_risk(
    invoice_id: str,
    school_id: str = Depends(get_school_scope),
    db: Session = Depends(get_db),
):
    invoice = db.execute(
        select(Invoice).where(Invoice.id == invoice_id, Invoice.school_id == school_id)
    ).scalar_one_or_none()
    if not invoice:
        raise HTTPException(404, "Invoice not found")

    assessment = compute_risk_score(db, invoice.student_id, invoice_id)

    return RiskAssessmentResponse(
        score=assessment.score,
        level=assessment.level,
        factors=RiskFactorsResponse(
            history_score=assessment.factors.history_score,
            overdue_score=assessment.factors.overdue_score,
            balance_score=assessment.factors.balance_score,
            reversal_score=assessment.factors.reversal_score,
        ),
        explanation=assessment.explanation,
    )


@router.get("/{invoice_id}/payments", response_model=list[PaymentResponse])
def get_invoice_payments(
    invoice_id: str,
    school_id: str = Depends(get_school_scope),
    db: Session = Depends(get_db),
):
    """Confirmed payments recorded against an invoice, most recent first —
    what the bursar-side receipt links are generated from."""
    invoice = db.execute(
        select(Invoice).where(Invoice.id == invoice_id, Invoice.school_id == school_id)
    ).scalar_one_or_none()
    if not invoice:
        raise HTTPException(404, "Invoice not found")

    payments = db.execute(
        select(Payment)
        .where(Payment.invoice_id == invoice_id, Payment.status == PaymentStatus.CONFIRMED, Payment.amount > 0)
        .order_by(Payment.paid_at.desc())
    ).scalars().all()

    return payments


@router.post("/{invoice_id}/send-reminder", response_model=SendReminderResponse)
@limiter.limit("20/minute")
def send_invoice_reminder(
    request: Request,
    invoice_id: str,
    school_id: str = Depends(get_school_scope),
    db: Session = Depends(get_db),
):
    """
    Sends a fee reminder (email + SMS, whichever are configured) to every
    APPROVED guardian linked to this invoice's student — deliberately
    excludes PENDING links, since those haven't been confirmed by a bursar
    yet and shouldn't be treated as a real point of contact.
    """
    invoice = db.execute(
        select(Invoice).where(Invoice.id == invoice_id, Invoice.school_id == school_id)
    ).scalar_one_or_none()
    if not invoice:
        raise HTTPException(404, "Invoice not found")

    balance = invoice.total_amount - invoice.amount_paid
    if balance <= 0:
        raise HTTPException(422, "This invoice is already fully paid — nothing to remind about")

    student = db.get(Student, invoice.student_id)
    school = db.get(School, school_id)
    if not student or not school:
        raise HTTPException(404, "Related record not found")

    links = db.execute(
        select(StudentGuardian).where(
            StudentGuardian.student_id == student.id,
            StudentGuardian.status == GuardianLinkStatus.APPROVED,
        )
    ).scalars().all()

    if not links:
        raise HTTPException(422, "No approved parent contacts linked to this student yet")

    results = []
    for link in links:
        guardian = db.get(User, link.user_id)
        if not guardian:
            continue
        outcome = send_reminder_to_guardian(
            guardian_email=guardian.email,
            guardian_phone=guardian.phone,
            student_name=student.full_name,
            school_name=school.name,
            balance=balance,
            currency=school.currency,
            due_date=invoice.due_date,
            guardian_user_id=guardian.id,
            email_opt_out=guardian.email_opt_out,
        )
        results.append(
            ReminderRecipientResult(
                guardian_email=outcome.guardian_email,
                guardian_phone=outcome.guardian_phone,
                email_sent=outcome.email_sent,
                sms_sent=outcome.sms_sent,
                errors=outcome.errors,
            )
        )

    return SendReminderResponse(recipients_notified=len(results), results=results)


@router.get("/{invoice_id}/payment-plan", response_model=PaymentPlanResponse)
def get_payment_plan(
    invoice_id: str,
    school_id: str = Depends(get_school_scope),
    db: Session = Depends(get_db),
):
    invoice = db.execute(
        select(Invoice).where(Invoice.id == invoice_id, Invoice.school_id == school_id)
    ).scalar_one_or_none()
    if not invoice:
        raise HTTPException(404, "Invoice not found")

    plan = recommend_payment_plan(db, invoice.student_id, invoice_id)

    return PaymentPlanResponse(
        installments=[InstallmentResponse(amount=i.amount, due_date=i.due_date) for i in plan.installments],
        rationale=plan.rationale,
    )
