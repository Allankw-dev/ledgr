from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import func, select, tuple_
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import get_current_user, get_school_scope, CurrentUser
from app.models.payment import Payment
from app.models.invoice import Invoice
from app.models.student import SchoolClass, Student, StudentGuardian, Term
from app.models.school import School
from app.models.enums import GuardianLinkStatus, PaymentStatus
from app.services import document_style as ds
from app.services.receipt_service import generate_receipt_pdf

router = APIRouter(prefix="/api/payments", tags=["receipts"], dependencies=[Depends(get_current_user)])


@router.get("/{payment_id}/receipt")
def download_receipt(
    payment_id: str,
    school_id: str = Depends(get_school_scope),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
):
    """
    Deliberately NOT restricted to bursar/admin like the rest of the
    payments router — a parent needs to be able to download a receipt for
    their own child's payment too. Authorization is checked explicitly
    below instead: bursars/admins can access any payment in their school,
    a parent only one tied to a student they're APPROVED-linked to.
    """
    payment = db.execute(
        select(Payment).where(Payment.id == payment_id, Payment.school_id == school_id)
    ).scalar_one_or_none()
    if not payment:
        raise HTTPException(404, "Payment not found")

    if payment.status != PaymentStatus.CONFIRMED:
        raise HTTPException(422, "Receipts are only available for confirmed payments")
    if payment.amount <= 0:
        # A negative row is a correction (a reversal, or money moved onto an invoice), not money received.
        raise HTTPException(422, "This is a correction entry, not a payment, so it has no receipt")

    if user.role == "PARENT":
        link = db.execute(
            select(StudentGuardian).where(
                StudentGuardian.student_id == payment.student_id,
                StudentGuardian.user_id == user.user_id,
                StudentGuardian.status == GuardianLinkStatus.APPROVED,
            )
        ).scalar_one_or_none()
        if not link:
            raise HTTPException(403, "You don't have access to this receipt")
    elif user.role not in ("SCHOOL_ADMIN", "BURSAR", "SUPER_ADMIN"):
        raise HTTPException(403, "Not authorized")

    student = db.get(Student, payment.student_id)
    school = db.get(School, school_id)
    if not student or not school:
        raise HTTPException(404, "Related record not found")

    invoice_total = None
    invoice_balance_after = None
    applied_to = None
    if payment.invoice_id:
        invoice = db.get(Invoice, payment.invoice_id)
        if invoice:
            term = db.get(Term, invoice.term_id)
            applied_to = ds.invoice_number(invoice.id) + (f" · {term.name}" if term else "")
            invoice_total = invoice.total_amount
            invoice_balance_after = invoice.total_amount - _paid_on_invoice_up_to(db, payment)
    school_class = db.get(SchoolClass, student.class_id) if student.class_id else None

    pdf_bytes = generate_receipt_pdf(
        receipt_number=ds.receipt_number(payment.id),
        school_name=school.name,
        student_name=student.full_name,
        admission_number=student.admission_number,
        amount=payment.amount,
        currency=school.currency,
        method=payment.method.value,
        reference_code=payment.reference_code,
        paid_at=payment.paid_at,
        invoice_total=invoice_total,
        invoice_balance_after=invoice_balance_after,
        timezone_name=school.timezone,
        school_contact=ds.contact_line(school.contact_email, school.contact_phone, school.address),
        class_name=school_class.name if school_class else None,
        applied_to=applied_to,
    )

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{ds.receipt_number(payment.id)}.pdf"'},
    )


def _paid_on_invoice_up_to(db: Session, payment: Payment) -> Decimal:
    """What the invoice had received once this payment landed: every payment on it recorded at or before this
    one, reversals included (the same CONFIRMED + REVERSED rule recalculate_invoice_status uses), so later
    payments and later reversals don't change what an old receipt says."""
    when = func.coalesce(Payment.paid_at, Payment.created_at)
    this_when = payment.paid_at or payment.created_at
    total = db.execute(
        select(func.coalesce(func.sum(Payment.amount), 0)).where(
            Payment.invoice_id == payment.invoice_id,
            Payment.status.in_([PaymentStatus.CONFIRMED, PaymentStatus.REVERSED]),
            tuple_(when, Payment.created_at, Payment.id) <= tuple_(this_when, payment.created_at, payment.id),
        )
    ).scalar_one()
    return Decimal(total)
