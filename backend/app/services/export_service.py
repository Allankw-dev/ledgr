"""
Bursar report export — CSV and Excel (.xlsx) versions of the per-student
fee ledger for a term. The Excel version uses real formulas (=D{row}-E{row}
for balance, =SUM(...) for the totals row) rather than pre-computed numbers,
so a bursar can open it, tweak a figure, and trust the totals stay correct —
the same reason invoices/payments never store amount_paid as a cached float
computed elsewhere without a way to re-derive it.

Only real bills are listed: cancelled invoices (nothing is owed on them) and
drafts (not sent yet) are left out by the route, and the sheet says so, so
the totals match what the school is actually owed for the term.
"""

import csv
import io
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from app.services import document_style as ds
from app.services.text_safety import csv_safe, xlsx_text

INK_900 = "16213D"
SURFACE_100 = "F4F2EC"

SCOPE_NOTE = "Cancelled and draft invoices are not included."


def headers(currency: str) -> list[str]:
    return [
        "Admission No.", "Student Name", "Class", f"Total Billed ({currency})", f"Amount Paid ({currency})",
        f"Balance ({currency})", "Status", "Due Date",
    ]


def _subtitle(rows: list, tz) -> str:
    noun = "invoice" if len(rows) == 1 else "invoices"
    return f"Generated {ds.now_label(tz)} · {len(rows)} {noun} · {SCOPE_NOTE}"


@dataclass
class BursarReportRow:
    admission_number: str
    full_name: str
    class_name: str
    total_amount: Decimal
    amount_paid: Decimal
    status: str
    due_date: datetime | None = None

    def status_label(self) -> str:
        return ds.invoice_status_label(self.status, self.due_date, self.total_amount - self.amount_paid)


def generate_bursar_report_xlsx(
    school_name: str,
    term_name: str,
    currency: str,
    rows: list[BursarReportRow],
    timezone_name: str | None = None,
) -> bytes:
    tz = ds.school_zone(timezone_name)
    wb = Workbook()
    ws = wb.active
    ws.title = "Bursar Report"

    money_fmt = f'"{currency}" #,##0.00'

    # Title block
    ws.merge_cells("A1:H1")
    ws["A1"] = f"{school_name} — {term_name} Fee Report"
    xlsx_text(ws["A1"])  # typed text must never become a formula
    ws["A1"].font = Font(bold=True, size=14, color=INK_900)
    ws.merge_cells("A2:H2")
    ws["A2"] = _subtitle(rows, tz)
    ws["A2"].font = Font(italic=True, size=9, color="3D5280")

    header_row = 3
    for col, title in enumerate(headers(currency), start=1):
        cell = ws.cell(row=header_row, column=col, value=title)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor=INK_900)
        cell.alignment = Alignment(horizontal="center", wrap_text=True)

    first_data_row = header_row + 1
    r = first_data_row
    for row in rows:
        xlsx_text(ws.cell(row=r, column=1, value=row.admission_number))
        xlsx_text(ws.cell(row=r, column=2, value=row.full_name))
        xlsx_text(ws.cell(row=r, column=3, value=row.class_name))
        ws.cell(row=r, column=4, value=float(row.total_amount)).number_format = money_fmt
        ws.cell(row=r, column=5, value=float(row.amount_paid)).number_format = money_fmt
        # Real formula, not a pre-computed value — stays correct if a
        # bursar edits a billed/paid figure directly in the sheet.
        ws.cell(row=r, column=6, value=f"=D{r}-E{r}").number_format = money_fmt
        xlsx_text(ws.cell(row=r, column=7, value=row.status_label()))
        due = ds.to_local(row.due_date, tz)
        if due is not None:
            ws.cell(row=r, column=8, value=due.date()).number_format = "DD MMM YYYY"
        r += 1
    last_data_row = r - 1

    totals_row = r + 1
    ws.cell(row=totals_row, column=3, value="TOTALS").font = Font(bold=True)
    # Keep the column titles on screen while scrolling a long class list, and let the bursar sort and filter.
    ws.freeze_panes = ws.cell(row=first_data_row, column=1)
    ws.auto_filter.ref = f"A{header_row}:H{max(last_data_row, header_row)}"
    if last_data_row >= first_data_row:
        for col in (4, 5, 6):
            letter = get_column_letter(col)
            cell = ws.cell(row=totals_row, column=col, value=f"=SUM({letter}{first_data_row}:{letter}{last_data_row})")
            cell.number_format = money_fmt
            cell.font = Font(bold=True)
            cell.fill = PatternFill("solid", fgColor=SURFACE_100)

    widths = [16, 28, 14, 18, 18, 18, 16, 14]
    for col, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(col)].width = width

    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def generate_bursar_report_csv(
    school_name: str,
    term_name: str,
    currency: str,
    rows: list[BursarReportRow],
    timezone_name: str | None = None,
) -> bytes:
    tz = ds.school_zone(timezone_name)
    buffer = io.StringIO()
    writer = csv.writer(buffer)

    writer.writerow([csv_safe(f"{school_name} — {term_name} Fee Report")])
    writer.writerow([_subtitle(rows, tz)])
    writer.writerow([])
    writer.writerow(headers(currency))

    total_billed = Decimal("0")
    total_paid = Decimal("0")
    for row in rows:
        balance = row.total_amount - row.amount_paid
        total_billed += row.total_amount
        total_paid += row.amount_paid
        writer.writerow(
            [
                csv_safe(row.admission_number),
                csv_safe(row.full_name),
                csv_safe(row.class_name),
                f"{row.total_amount:.2f}",
                f"{row.amount_paid:.2f}",
                f"{balance:.2f}",
                csv_safe(row.status_label()),
                due.date().isoformat() if (due := ds.to_local(row.due_date, tz)) else "",
            ]
        )

    writer.writerow([])
    writer.writerow(
        ["", "", "TOTALS", f"{total_billed:.2f}", f"{total_paid:.2f}", f"{(total_billed - total_paid):.2f}", "", ""]
    )

    return buffer.getvalue().encode("utf-8-sig")  # BOM so Excel opens UTF-8 CSVs cleanly
