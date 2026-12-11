"""
Invoice PDF generation — an itemized bill for one invoice: what's charged,
what's been paid against it, and the remaining balance. Deliberately
narrower than statement_service.py (which covers a student's whole
account) and receipt_service.py (which documents one payment already
received) — this is the "here's what you're being billed for" document,
matching the itemized breakdown a parent already sees expanded in the
Invoices page.
"""

import io
from datetime import datetime
from decimal import Decimal

from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import HRFlowable, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from app.services import document_style as ds
from app.services.text_safety import pdf_markup


def generate_invoice_pdf(
    invoice_number: str,
    school_name: str,
    student_name: str,
    admission_number: str,
    class_name: str | None,
    term_name: str,
    currency: str,
    due_date: datetime,
    status: str,
    total_amount: Decimal,
    amount_paid: Decimal,
    items: list[dict],  # [{name, category, amount}]
    timezone_name: str | None = None,
    school_contact: str | None = None,
    issued_at: datetime | None = None,
) -> bytes:
    tz = ds.school_zone(timezone_name)
    st = ds.styles()
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=A4, topMargin=20 * mm, bottomMargin=20 * mm, leftMargin=20 * mm, rightMargin=20 * mm,
        title=f"Invoice {invoice_number}", author=school_name,
    )

    balance = total_amount - amount_paid
    cancelled = status == "CANCELLED"
    draft = status == "DRAFT"
    story: list = []

    ds.school_header(story, st, school_name, school_contact, "INVOICE")
    story.append(Spacer(1, 5 * mm))
    story.append(HRFlowable(width="100%", thickness=1, color=ds.INK_200))
    story.append(Spacer(1, 4 * mm))

    details = [
        ["Invoice No.", invoice_number],
        ["Billed to", f"{student_name} (Adm. {admission_number})"],
    ]
    if class_name:
        details.append(["Class", class_name])
    details.append(["Term", term_name])
    if issued_at is not None:
        details.append(["Date issued", ds.fmt_date(issued_at, tz, long=True)])
    details.append(["Due date", ds.fmt_date(due_date, tz, long=True)])
    details.append(["Status", ds.invoice_status_label(status, due_date, balance)])
    detail_table = Table(
        [[ds.cell(k, st["label"]), ds.cell(v, st["value"])] for k, v in details], colWidths=[40 * mm, 130 * mm]
    )
    detail_table.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("BOTTOMPADDING", (0, 0), (-1, -1), 3), ("TOPPADDING", (0, 0), (-1, -1), 3)]))
    story.append(detail_table)
    story.append(Spacer(1, 7 * mm))

    story.append(Paragraph("Charges", st["section"]))
    if items:
        rows = [[ds.cell("Item", st["cell_bold"]), ds.cell("Category", st["cell_bold"]), ds.cell(f"Amount ({currency})", st["cell_bold_right"])]]
        for item in items:
            rows.append([
                ds.cell(item["name"], st["cell"]),
                ds.cell(item["category"].replace("_", " ").capitalize(), st["cell"]),
                ds.cell(ds.amount(item["amount"]), st["cell_right"]),
            ])
        # The invoice total is what is owed. If it was changed after the items were set (a discount, a manual
        # correction) say so on its own line, so the column still adds up to the total printed under it.
        items_sum = sum((item["amount"] for item in items), Decimal("0"))
        if items_sum != total_amount:
            rows.append([
                ds.cell("Adjustment", st["cell"]),
                ds.cell("Difference between the items and the invoice total", st["cell"]),
                ds.cell(ds.amount(total_amount - items_sum), st["cell_right"]),
            ])
        rows.append(["", ds.cell("Total billed", st["cell_bold"]), ds.cell(ds.amount(total_amount), st["cell_bold_right"])])
        item_table = Table(rows, colWidths=[80 * mm, 55 * mm, 35 * mm], repeatRows=1)
        item_table.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("LINEBELOW", (0, 0), (-1, -2), 0.4, ds.INK_200),
            ("LINEABOVE", (0, -1), (-1, -1), 0.8, ds.INK_900),
        ]))
        story.append(item_table)
    else:
        story.append(Paragraph("No itemized breakdown is recorded for this invoice.", st["label"]))

    story.append(Spacer(1, 8 * mm))
    story.append(HRFlowable(width="100%", thickness=1, color=ds.INK_200))
    story.append(Spacer(1, 4 * mm))

    if cancelled:
        story.append(Paragraph("This invoice has been cancelled. Nothing is due on it.", ParagraphStyle(
            "Cancelled", parent=st["value"], textColor=ds.CLAY_700, fontSize=13, leading=16, alignment=TA_CENTER)))
    else:
        balance_style = ParagraphStyle(
            "BalanceDue", parent=st["cell_right"], fontName="Helvetica-Bold", fontSize=13, leading=16,
            textColor=ds.CLAY_700 if balance > 0 else ds.EMERALD_700,
        )
        summary = [
            [ds.cell("Total billed", st["label"]), ds.cell(ds.money(total_amount, currency), st["cell_right"])],
            [ds.cell("Paid so far", st["label"]), ds.cell(ds.money(amount_paid, currency), st["cell_right"])],
            [ds.cell("Balance due", st["cell_bold"]), ds.cell(ds.money(max(balance, Decimal("0")), currency), balance_style)],
        ]
        summary_table = Table(summary, colWidths=[60 * mm, 50 * mm], hAlign="RIGHT")
        summary_table.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LINEABOVE", (0, -1), (-1, -1), 0.8, ds.INK_900),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
        ]))
        story.append(summary_table)
        if draft:
            story.append(Spacer(1, 3 * mm))
            story.append(Paragraph("Draft: this invoice has not been issued yet and may still change.", st["note"]))
        elif balance <= 0:
            story.append(Spacer(1, 3 * mm))
            story.append(Paragraph("Paid in full. Thank you.", ParagraphStyle(
                "PaidInFull", parent=st["value"], textColor=ds.EMERALD_700, alignment=TA_CENTER)))
        else:
            story.append(Spacer(1, 3 * mm))
            story.append(Paragraph(
                f"When paying, quote the admission number <b>{pdf_markup(admission_number)}</b> as the account "
                "reference so the payment reaches this student's account.", st["note"]))

    story.append(Spacer(1, 8 * mm))
    story.append(Paragraph(
        f"Generated by Ledgr on {ds.now_label(tz)}. Amounts are in {pdf_markup(currency)}. "
        "This invoice shows the charges and payments recorded at that time.", st["footer"]))

    doc.build(story, canvasmaker=ds.page_template(f"Invoice {invoice_number}"))
    return buffer.getvalue()
