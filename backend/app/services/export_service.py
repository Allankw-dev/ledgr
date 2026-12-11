"""
Bursar report export — CSV and Excel (.xlsx) versions of the per-student
fee ledger for a term. The Excel version uses real formulas (=D{row}-E{row}
for balance, =SUM(...) for the totals row) rather than pre-computed numbers,
so a bursar can open it, tweak a figure, and trust the totals stay correct —
the same reason invoices/payments never store amount_paid as a cached float
computed elsewhere without a way to re-derive it. Layout (summary box, colours,
filters, printing) comes from spreadsheet_style.py.

The CSV is for loading into other software. Opened in Excel it has no column
widths or number formats (CSV cannot carry them); the one thing Excel would
get wrong, an admission number like 0457 losing its zero, is guarded against.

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
from openpyxl.styles import Font

from app.services import document_style as ds
from app.services import spreadsheet_style as ss
from app.services.text_safety import csv_keep_digits, csv_safe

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


# Where the table starts: three title lines, a blank row, five summary rows, a blank row.
SUMMARY_ROW = 5
HEADER_ROW = 11

STATUS_COLOURS = {"Paid": ss.EMERALD_700, "Partially paid": ss.AMBER_700, "Overdue": ss.CLAY_700}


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
    ws.title = "Fee report"

    columns = [
        ss.Column("Admission No.", "text", min_width=12),
        ss.Column("Student Name", "text", min_width=18),
        ss.Column("Class", "text", min_width=10),
        ss.Column(f"Total Billed ({currency})", "money", min_width=13, total=True),
        ss.Column(f"Amount Paid ({currency})", "money", min_width=13, total=True),
        ss.Column(f"Balance ({currency})", "money", min_width=13, total=True),
        ss.Column("Status", "text", min_width=14),
        ss.Column("Due Date", "date", min_width=12),
    ]
    first = HEADER_ROW + 1
    table_rows = []
    for offset, row in enumerate(rows):
        r = first + offset
        due = ds.to_local(row.due_date, tz)
        table_rows.append([
            row.admission_number, row.full_name, row.class_name,
            float(row.total_amount), float(row.amount_paid),
            # A real formula, not a pre-computed value: stays right if a bursar edits a billed or paid figure.
            f"=D{r}-E{r}",
            row.status_label(), due.date() if due else None,
        ])

    ss.title_block(ws, school_name, f"Fee report — {term_name}", _subtitle(rows, tz), len(columns))
    last = first + len(rows) - 1
    span = (lambda col: f"{col}{first}:{col}{last}") if rows else None
    ss.summary_box(ws, SUMMARY_ROW, [
        ("Invoices", f"=COUNTA({span('A')})" if span else 0, "0"),
        (f"Total billed ({currency})", f"=SUM({span('D')})" if span else 0, ss.MONEY),
        (f"Collected ({currency})", f"=SUM({span('E')})" if span else 0, ss.MONEY),
        (f"Outstanding ({currency})", f"=SUM({span('F')})" if span else 0, ss.MONEY),
        ("Collected so far", f"=IF(C{SUMMARY_ROW + 1}=0,0,C{SUMMARY_ROW + 2}/C{SUMMARY_ROW + 1})", ss.PERCENT),
    ])
    first, last, totals_row = ss.table(ws, HEADER_ROW, columns, table_rows, totals_label="Total (rows shown)")
    ss.colour_words(ws, "G", first, last, STATUS_COLOURS)
    note = ws.cell(row=totals_row + 1, column=1, value="The total row adds up only the rows a filter leaves showing; the summary at the top is the whole term.")
    note.font = Font(italic=True, size=8, color=ss.INK_600)
    ss.print_setup(ws, HEADER_ROW, f"{school_name} · {term_name} fee report")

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
                csv_keep_digits(row.admission_number),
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
