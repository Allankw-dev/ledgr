from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import cache
from app.core.database import get_db
from app.core.deps import get_current_user, get_school_scope, require_roles
from app.models.invoice import Invoice
from app.models.student import Student, SchoolClass, Term
from app.models.school import School
from app.schemas.aging import AgingReport, BucketKey
from app.models.enums import InvoiceStatus
from app.services import document_style as ds
from app.services.aging_service import BUCKETS as BUCKET_LABELS, ROW_LIMIT, aging_csv, aging_xlsx, get_aging_report
from app.schemas.analytics import DashboardAnalyticsResponse, TermCollectionPoint, TopRiskInvoice
from app.services.invoice_service import shown_status
from app.services.export_service import BursarReportRow, generate_bursar_report_csv, generate_bursar_report_xlsx
from app.services.analytics_service import get_summary_stats, get_collection_by_term, get_top_risk_invoices

router = APIRouter(prefix="/api/reports", tags=["reports"], dependencies=[Depends(get_current_user)])


@router.get("/bursar-export")
def export_bursar_report(
    term_id: str,
    format: Literal["xlsx", "csv"] = "xlsx",
    school_id: str = Depends(get_school_scope),
    db: Session = Depends(get_db),
    _user=Depends(require_roles("SCHOOL_ADMIN", "BURSAR", "SUPER_ADMIN")),
):
    """Per-student billed/paid/balance ledger for a term, as a downloadable
    file. Excel version has live SUM formulas; CSV has plain totals since
    CSV has no formula support. Cancelled and draft invoices are left out:
    nothing is owed on them, and counting them overstated what the term is owed."""
    if not school_id:
        # SUPER_ADMIN has no school. Without this guard the check below was skipped for them and they could
        # export any school's ledger, which the platform routes are deliberately not meant to expose.
        raise HTTPException(400, "SUPER_ADMIN must act within a specific school for the bursar export")
    term = db.get(Term, term_id)
    if not term or term.school_id != school_id:
        raise HTTPException(404, "Term not found")

    school = db.get(School, term.school_id)
    if not school:
        raise HTTPException(404, "School not found")

    results = db.execute(
        select(Invoice, Student, SchoolClass)
        .join(Student, Invoice.student_id == Student.id)
        .outerjoin(SchoolClass, Student.class_id == SchoolClass.id)
        .where(
            Invoice.school_id == term.school_id,
            Invoice.term_id == term_id,
            Invoice.status.notin_([InvoiceStatus.CANCELLED, InvoiceStatus.DRAFT]),
        )
        .order_by(SchoolClass.name, Student.full_name, Student.admission_number)
    ).all()

    rows = [
        BursarReportRow(
            admission_number=student.admission_number,
            full_name=student.full_name,
            class_name=school_class.name if school_class else "—",
            total_amount=invoice.total_amount,
            amount_paid=invoice.amount_paid,
            status=shown_status(invoice).value,
            due_date=invoice.due_date,
        )
        for invoice, student, school_class in results
    ]

    if format == "csv":
        content = generate_bursar_report_csv(school.name, term.name, school.currency, rows, school.timezone)
        media_type = "text/csv; charset=utf-8"
        ext = "csv"
    else:
        content = generate_bursar_report_xlsx(school.name, term.name, school.currency, rows, school.timezone)
        media_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        ext = "xlsx"

    filename = f"{ds.safe_filename(f'bursar-report-{term.name}')}.{ext}"
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/analytics", response_model=DashboardAnalyticsResponse)
def dashboard_analytics(
    school_id: str = Depends(get_school_scope),
    db: Session = Depends(get_db),
    _user=Depends(require_roles("SCHOOL_ADMIN", "BURSAR", "SUPER_ADMIN")),
):
    """Two things a bursar checks daily: collection trend across terms, and
    which unpaid invoices are most likely to go bad. Both are derived from
    data that's already tracked elsewhere (invoices + the existing
    risk_scoring service) — this just aggregates it for the dashboard.

    The actual queries live in analytics_service so the AI assistant's
    tools can reuse the exact same numbers instead of recomputing them."""
    if not school_id:
        raise HTTPException(400, "SUPER_ADMIN must act within a specific school for analytics")

    def load() -> dict:
        stats = get_summary_stats(db, school_id)

        collection_by_term = [
            TermCollectionPoint(
                term_id=t.term_id,
                term_name=t.term_name,
                total_billed=t.total_billed,
                total_paid=t.total_paid,
                start_date=t.start_date,
                end_date=t.end_date,
            )
            for t in get_collection_by_term(db, school_id)
        ]

        top_risk = [
            TopRiskInvoice(
                invoice_id=r.invoice_id,
                student_id=r.student_id,
                student_name=r.student_name,
                class_name=r.class_name,
                balance=r.balance,
                risk_score=r.risk_score,
                risk_level=r.risk_level,
            )
            for r in get_top_risk_invoices(db, school_id, limit=5)
        ]

        return DashboardAnalyticsResponse(
            total_collected=stats.total_collected,
            total_outstanding=stats.total_outstanding,
            overdue_count=stats.overdue_count,
            active_student_count=stats.active_student_count,
            collection_by_term=collection_by_term,
            top_risk=top_risk,
        ).model_dump(mode="json")

    # Several summary/ranking queries scan the whole invoices table; every
    # bursar and admin hits this dashboard on load, often repeatedly. Cached
    # for cache_default_ttl_seconds (30s) and invalidated immediately whenever
    # a payment or invoice changes (cache.bump(school_id, "fin")) — so it's
    # never more than a few seconds behind a real change, but a burst of page
    # loads doesn't re-run the same scans over and over.
    data = cache.cached(school_id, "fin", "dashboard-analytics", load)
    return DashboardAnalyticsResponse.model_validate(data)


@router.get("/aging", response_model=AgingReport)
def aging_report(
    bucket: BucketKey | None = None,
    class_id: str | None = None,
    school_id: str = Depends(get_school_scope),
    db: Session = Depends(get_db),
    _user=Depends(require_roles("SCHOOL_ADMIN", "BURSAR", "SUPER_ADMIN")),
):
    """Open invoices grouped by how late they are: the five bucket totals, plus the worst invoices first."""
    if not school_id:
        raise HTTPException(400, "SUPER_ADMIN must act within a specific school for the aging report")
    return get_aging_report(db, school_id, bucket=bucket, class_id=class_id)


@router.get("/aging/export")
def aging_export(
    bucket: BucketKey | None = None,
    class_id: str | None = None,
    format: Literal["xlsx", "csv"] = "csv",
    school_id: str = Depends(get_school_scope),
    db: Session = Depends(get_db),
    _user=Depends(require_roles("SCHOOL_ADMIN", "BURSAR", "SUPER_ADMIN")),
):
    """The same report as a file: every matching invoice, not just the page shown on screen. Excel (.xlsx) is laid
    out to read and print; CSV is plain data for other software."""
    if not school_id:
        raise HTTPException(400, "SUPER_ADMIN must act within a specific school for the aging report")
    report = get_aging_report(db, school_id, bucket=bucket, class_id=class_id, limit=100_000)
    school = db.get(School, school_id)
    currency = school.currency if school else "KES"
    tz_name = school.timezone if school else None
    today = datetime.now(ds.school_zone(tz_name)).date().isoformat()
    if format == "xlsx":
        scope = []
        if bucket:
            scope.append(dict(BUCKET_LABELS)[bucket])
        if class_id:
            school_class = db.get(SchoolClass, class_id)
            scope.append(f"Class {school_class.name}" if school_class and school_class.school_id == school_id else "One class")
        return Response(
            content=aging_xlsx(report, school.name if school else "", currency, tz_name, " · ".join(scope) or None),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="aging-report-{today}.xlsx"'},
        )
    return Response(
        content="\ufeff" + aging_csv(report, currency, tz_name),  # BOM so Excel reads UTF-8 names correctly
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="aging-report-{today}.csv"'},
    )
