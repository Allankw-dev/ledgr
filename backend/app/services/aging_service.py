"""Aging: how much is owed, and for how long it has been late.

Every unpaid invoice falls into exactly one bucket by how many whole days past its due date it is today. This is
the report a bursar actually works from: the 90+ bucket is the money that is about to be lost.
"""

import csv
import io
from decimal import Decimal

from openpyxl import Workbook
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.models.invoice import Invoice
from app.models.student import SchoolClass, Student, Term
from app.schemas.aging import AgingBucket, AgingReport, AgingRow
from app.services import document_style as ds
from app.services import spreadsheet_style as ss
from app.services.invoice_service import OPEN_INVOICE_STATUSES
from app.services.text_safety import csv_keep_digits, csv_safe

BUCKETS: list[tuple[str, str]] = [
    ("current", "Not yet due"),
    ("1-30", "1 to 30 days late"),
    ("31-60", "31 to 60 days late"),
    ("61-90", "61 to 90 days late"),
    ("90+", "Over 90 days late"),
]
ROW_LIMIT = 300


def bucket_for(days_overdue: int) -> str:
    if days_overdue <= 0:
        return "current"
    if days_overdue <= 30:
        return "1-30"
    if days_overdue <= 60:
        return "31-60"
    if days_overdue <= 90:
        return "61-90"
    return "90+"


def _days_overdue_expr():
    return func.floor(func.extract("epoch", func.now() - Invoice.due_date) / 86400)


def _bucket_expr(days):
    return case((days <= 0, "current"), (days <= 30, "1-30"), (days <= 60, "31-60"), (days <= 90, "61-90"), else_="90+")


def get_aging_report(db: Session, school_id: str, *, bucket: str | None = None, class_id: str | None = None, limit: int = ROW_LIMIT) -> AgingReport:
    balance = Invoice.total_amount - Invoice.amount_paid
    days = _days_overdue_expr()
    bucket_case = _bucket_expr(days)

    base = [
        Invoice.school_id == school_id,
        Invoice.status.in_(OPEN_INVOICE_STATUSES),
        balance > 0,
    ]
    if class_id:
        base.append(Invoice.student_id.in_(select(Student.id).where(Student.class_id == class_id)))

    sums = {
        key: (count, amount)
        for key, count, amount in db.execute(
            select(bucket_case, func.count(), func.coalesce(func.sum(balance), 0)).where(*base).group_by(bucket_case)
        ).all()
    }
    buckets = [AgingBucket(key=k, label=label, count=sums.get(k, (0, 0))[0], amount=Decimal(sums.get(k, (0, 0))[1])) for k, label in BUCKETS]  # type: ignore[arg-type]

    row_filters = list(base)
    if bucket:
        row_filters.append(bucket_case == bucket)
    matching = next((b.count for b in buckets if b.key == bucket), 0) if bucket else sum(b.count for b in buckets)

    rows = db.execute(
        select(Invoice, Student, SchoolClass.name, Term.name, days, balance)
        .join(Student, Student.id == Invoice.student_id)
        .join(SchoolClass, SchoolClass.id == Student.class_id, isouter=True)
        .join(Term, Term.id == Invoice.term_id, isouter=True)
        .where(*row_filters)
        .order_by(days.desc(), balance.desc(), Invoice.id.asc())
        .limit(limit)
    ).all()

    return AgingReport(
        buckets=buckets,
        total_count=sum(b.count for b in buckets),
        total_outstanding=sum((b.amount for b in buckets), Decimal(0)),
        rows=[
            AgingRow(
                invoice_id=inv.id,
                student_id=stu.id,
                student_name=stu.full_name,
                admission_number=stu.admission_number,
                class_name=class_name,
                term_name=term_name,
                due_date=inv.due_date,
                days_overdue=int(d),
                balance=Decimal(bal),
                bucket=bucket_for(int(d)),  # type: ignore[arg-type]
            )
            for inv, stu, class_name, term_name, d, bal in rows
        ],
        truncated=matching > limit,
    )


def aging_csv(report: AgingReport, currency: str | None = None, timezone_name: str | None = None) -> str:
    """Opens cleanly in Excel. Always the full list the filters match, not just the first page on screen.

    The band is written out in words ("1 to 30 days late"): a bare "1-30" is read by Excel as the date 30 January.
    Due dates are the school's local date, and a closing line totals the balance column."""
    tz = ds.school_zone(timezone_name)
    labels = dict(BUCKETS)
    balance_header = f"Balance ({currency})" if currency else "Balance"
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Student", "Admission no.", "Class", "Term", "Invoice no.", "Due date", "Days late", "Overdue band", balance_header])
    total = Decimal(0)
    for r in report.rows:
        total += r.balance
        due = ds.to_local(r.due_date, tz)
        w.writerow([
            csv_safe(r.student_name), csv_keep_digits(r.admission_number), csv_safe(r.class_name or ""), csv_safe(r.term_name or ""),
            ds.invoice_number(r.invoice_id), due.date().isoformat() if due else "", max(r.days_overdue, 0),
            labels.get(r.bucket, r.bucket), f"{r.balance:.2f}",
        ])
    noun = "invoice" if len(report.rows) == 1 else "invoices"
    w.writerow(["TOTAL", "", "", "", f"{len(report.rows)} {noun}", "", "", "", f"{total:.2f}"])
    return out.getvalue()


BAND_COLOURS = {"61 to 90 days late": ss.AMBER_700, "Over 90 days late": ss.CLAY_700}


def aging_xlsx(report: AgingReport, school_name: str, currency: str, timezone_name: str | None = None, scope: str | None = None) -> bytes:
    """The aging report laid out for Excel: the five bands as a summary, then every matching invoice, latest first."""
    tz = ds.school_zone(timezone_name)
    labels = dict(BUCKETS)
    wb = Workbook()
    ws = wb.active
    ws.title = "Aging report"

    columns = [
        ss.Column("Student", "text", min_width=18),
        ss.Column("Admission No.", "text", min_width=12),
        ss.Column("Class", "text", min_width=10),
        ss.Column("Term", "text", min_width=10),
        ss.Column("Invoice No.", "text", min_width=13),
        ss.Column("Due Date", "date", min_width=12),
        ss.Column("Days Late", "int", min_width=10),
        ss.Column("Overdue Band", "text", min_width=18),
        ss.Column(f"Balance ({currency})", "money", min_width=13, total=True),
    ]
    rows = []
    for r in report.rows:
        due = ds.to_local(r.due_date, tz)
        rows.append([
            r.student_name, r.admission_number, r.class_name or "", r.term_name or "", ds.invoice_number(r.invoice_id),
            due.date() if due else None, max(r.days_overdue, 0), labels.get(r.bucket, r.bucket), float(r.balance),
        ])

    noun = "invoice" if report.total_count == 1 else "invoices"
    note = f"Generated {ds.now_label(tz)} · {report.total_count} unpaid {noun} · {scope or 'All classes'}"
    ss.title_block(ws, school_name, "Aging report — unpaid invoices by how late they are", note, len(columns))
    summary = [
        (f"{b.label} · {b.count} {'invoice' if b.count == 1 else 'invoices'} ({currency})", float(b.amount), ss.MONEY)
        for b in report.buckets
    ]
    summary.append((f"Total outstanding ({currency})", float(report.total_outstanding), ss.MONEY))
    header_row = ss.summary_box(ws, 5, summary)
    first, last, _ = ss.table(ws, header_row, columns, rows, totals_label="Total (rows shown)")
    ss.colour_words(ws, "H", first, last, BAND_COLOURS)
    ss.print_setup(ws, header_row, f"{school_name} · aging report")

    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()
