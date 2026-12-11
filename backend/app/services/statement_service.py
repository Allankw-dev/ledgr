"""
Fee statement generation — a full financial record for a student across
one or more terms: every invoice raised and every payment received, in the
order a parent or bursar would want to review them. Deliberately separate
from receipt_service.py: a receipt documents ONE payment; a statement
documents the whole account.

What the totals count, so the page adds up:
  * Cancelled invoices are listed for reference but never counted: nothing
    is owed on them (an invoice can only be cancelled before any payment).
  * "Paid towards invoices" is what the invoices themselves have received.
  * Money received but not yet put against an invoice is shown separately
    as credit held, so it is neither lost from the page nor counted twice.
  * The payment list totals to everything received in the period:
    paid towards invoices + credit held.
"""

import io
from datetime import datetime, timezone
from decimal import Decimal

from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import HRFlowable, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from app.services import document_style as ds
from app.services.text_safety import pdf_markup

NOT_COUNTED = {"CANCELLED", "DRAFT"}


def _reference_label(p: dict) -> str:
    """Reference column text. Reversals are labelled so a negative line (and the
    payment it cancels) is self-explanatory on the printed statement."""
    ref = p.get("reference_code") or "—"
    if p.get("is_reversal"):
        return "Reversal"
    if p.get("was_reversed"):
        return f"{ref} (reversed)" if ref != "—" else "(reversed)"
    return ref


def _table_style(*, total_row: bool) -> TableStyle:
    commands = [
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, ds.INK_900),
        ("LINEBELOW", (0, 1), (-1, -2 if total_row else -1), 0.4, ds.INK_200),
    ]
    if total_row:
        commands += [("LINEABOVE", (0, -1), (-1, -1), 0.8, ds.INK_900), ("BACKGROUND", (0, -1), (-1, -1), ds.SURFACE_100)]
    return TableStyle(commands)


def generate_fee_statement_pdf(
    school_name: str,
    student_name: str,
    admission_number: str,
    class_name: str | None,
    currency: str,
    period_label: str,  # e.g. "Term 2 2026" or "All terms"
    invoices: list[dict],  # [{term_name, due_date, total_amount, amount_paid, status, number?}]
    payments: list[dict],  # [{paid_at, amount, method, reference_code, is_reversal?, was_reversed?, applied_to?, on_invoice?}]
    timezone_name: str | None = None,
    school_contact: str | None = None,
) -> bytes:
    tz = ds.school_zone(timezone_name)
    st = ds.styles()
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=A4, topMargin=18 * mm, bottomMargin=20 * mm, leftMargin=20 * mm, rightMargin=20 * mm,
        title=f"Fee statement - {student_name} - {period_label}", author=school_name,
    )

    counted = [inv for inv in invoices if inv["status"] not in NOT_COUNTED]
    total_billed = sum((inv["total_amount"] for inv in counted), Decimal("0"))
    total_paid = sum((inv["amount_paid"] for inv in counted), Decimal("0"))
    total_outstanding = total_billed - total_paid
    credit_held = sum((p["amount"] for p in payments if not p.get("on_invoice", True)), Decimal("0"))

    story: list = []
    ds.school_header(story, st, school_name, school_contact, "FEE STATEMENT")
    story.append(Spacer(1, 4 * mm))

    details = [
        ["Student", f"{student_name} (Adm. {admission_number})"],
    ]
    if class_name:
        details.append(["Class", class_name])
    details += [["Period", period_label], ["Statement date", ds.now_label(tz)]]
    detail_table = Table([[ds.cell(k, st["label"]), ds.cell(v, st["value"])] for k, v in details], colWidths=[35 * mm, 135 * mm])
    detail_table.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("BOTTOMPADDING", (0, 0), (-1, -1), 2), ("TOPPADDING", (0, 0), (-1, -1), 2)]))
    story.append(detail_table)
    story.append(Spacer(1, 4 * mm))
    story.append(HRFlowable(width="100%", thickness=1, color=ds.INK_200))
    story.append(Spacer(1, 5 * mm))

    # Summary strip
    big = ParagraphStyle("SummaryFigure", parent=st["value"], fontSize=13, leading=16, alignment=1)
    owed = ParagraphStyle("SummaryOwed", parent=big, textColor=ds.CLAY_700 if total_outstanding > 0 else ds.EMERALD_700)
    head = ParagraphStyle("SummaryHead", parent=st["label"], alignment=1)
    summary_table = Table(
        [
            [ds.cell("Total billed", head), ds.cell("Paid towards invoices", head), ds.cell("Balance outstanding", head)],
            [ds.cell(ds.money(total_billed, currency), big), ds.cell(ds.money(total_paid, currency), big),
             ds.cell(ds.money(total_outstanding, currency), owed)],
        ],
        colWidths=[170 * mm / 3] * 3,
    )
    summary_table.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.5, ds.INK_200),
        ("LINEBELOW", (0, 0), (-1, 0), 0.5, ds.INK_200),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
    ]))
    story.append(summary_table)
    if credit_held > 0:
        story.append(Spacer(1, 3 * mm))
        story.append(Paragraph(
            f"<b>Credit held: {pdf_markup(ds.money(credit_held, currency))}.</b> This money has been received but "
            "not yet applied to an invoice, so it is not included in \"Paid towards invoices\" above.", st["note"]))
    story.append(Spacer(1, 6 * mm))

    # Invoices
    story.append(Paragraph("Invoices", st["section"]))
    if invoices:
        hb = st["cell_bold"]
        hr = st["cell_bold_right"]
        rows = [[ds.cell("Invoice No.", hb), ds.cell("Term", hb), ds.cell("Due date", hb), ds.cell(f"Billed ({currency})", hr),
                 ds.cell(f"Paid ({currency})", hr), ds.cell(f"Balance ({currency})", hr), ds.cell("Status", hb)]]
        for inv in invoices:
            balance = inv["total_amount"] - inv["amount_paid"]
            not_counted = inv["status"] in NOT_COUNTED
            rows.append([
                ds.cell(inv.get("number") or "—", st["cell"]),
                ds.cell(inv["term_name"], st["cell"]),
                ds.cell(ds.fmt_date(inv["due_date"], tz), st["cell"]),
                ds.cell(ds.amount(inv["total_amount"]), st["cell_right"]),
                ds.cell(ds.amount(inv["amount_paid"]), st["cell_right"]),
                ds.cell("—" if not_counted else ds.amount(balance), st["cell_right"]),
                ds.cell(ds.invoice_status_label(inv["status"], inv["due_date"], balance), st["cell"]),
            ])
        rows.append([
            "", ds.cell("Total", hb), "",
            ds.cell(ds.amount(total_billed), hr),
            ds.cell(ds.amount(total_paid), hr),
            ds.cell(ds.amount(total_outstanding), hr),
            "",
        ])
        table = Table(rows, colWidths=[29 * mm, 25 * mm, 22 * mm, 24 * mm, 22 * mm, 25 * mm, 23 * mm], repeatRows=1)
        table.setStyle(_table_style(total_row=True))
        story.append(table)
        if len(counted) != len(invoices):
            story.append(Spacer(1, 2 * mm))
            story.append(Paragraph("Cancelled invoices are listed for reference only and are not counted in the totals.", st["note"]))
    else:
        story.append(Paragraph("No invoices in this period.", st["label"]))

    story.append(Spacer(1, 6 * mm))

    # Payments
    story.append(Paragraph("Payments received", st["section"]))
    if payments:
        hb = st["cell_bold"]
        rows = [[ds.cell("Date", hb), ds.cell("Method", hb), ds.cell("Reference", hb), ds.cell("Paid towards", hb),
                 ds.cell(f"Amount ({currency})", st["cell_bold_right"])]]
        received = Decimal("0")
        for p in sorted(payments, key=lambda x: x["paid_at"] or datetime.min.replace(tzinfo=timezone.utc)):
            received += p["amount"]
            rows.append([
                ds.cell(ds.fmt_date(p["paid_at"], tz), st["cell"]),
                ds.cell(ds.METHOD_LABELS.get(p["method"].upper(), p["method"].replace("_", " ").capitalize()), st["cell"]),
                ds.cell(_reference_label(p), st["cell"]),
                ds.cell(p.get("applied_to") or ("Credit (not yet applied)" if not p.get("on_invoice", True) else "—"), st["cell"]),
                ds.cell(ds.amount(p["amount"]), st["cell_right"]),
            ])
        rows.append(["", "", "", ds.cell("Total received", hb), ds.cell(ds.amount(received), st["cell_bold_right"])])
        table = Table(rows, colWidths=[24 * mm, 26 * mm, 44 * mm, 48 * mm, 28 * mm], repeatRows=1)
        table.setStyle(_table_style(total_row=True))
        story.append(table)
        if any(p.get("is_reversal") or p.get("was_reversed") for p in payments):
            story.append(Spacer(1, 2 * mm))
            story.append(Paragraph(
                "A reversed payment is listed together with the negative line that cancels it, so the two add up to zero.",
                st["note"]))
    else:
        story.append(Paragraph("No payments recorded in this period.", st["label"]))

    story.append(Spacer(1, 8 * mm))
    story.append(HRFlowable(width="100%", thickness=1, color=ds.INK_200))
    story.append(Spacer(1, 3 * mm))
    story.append(Paragraph(
        f"Generated by Ledgr on {ds.now_label(tz)}. Amounts are in {pdf_markup(currency)}. "
        "This statement reflects the fee account as recorded at that time.", st["footer"]))

    doc.build(story, canvasmaker=ds.page_template(f"Fee statement · {student_name} (Adm. {admission_number})"))
    return buffer.getvalue()
