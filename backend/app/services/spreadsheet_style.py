"""The look every Ledgr Excel export shares, so a bursar opens a sheet that is ready to read, sort, filter and print.

A sheet is: a title block, an optional summary box, then one table. The table has a dark header row that stays on
screen while scrolling, filters, columns sized to what is in them, and a totals row built from SUBTOTAL so it sums
just the rows a filter leaves showing. Shading and status colours are conditional formats, so they stay right after
the bursar sorts. Printing is landscape, one page wide, with the header row repeated and page numbers.
"""

from dataclasses import dataclass
from datetime import date

from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Border, Font, NamedStyle, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from app.services.text_safety import xlsx_text

INK_900 = "16213D"
INK_600 = "3D5280"
INK_200 = "E4E2DA"
SURFACE_100 = "F4F2EC"
BAND = "F8F7F3"
EMERALD_700 = "16543C"
AMBER_700 = "8A5A00"
CLAY_700 = "8A3626"

MONEY = "#,##0.00"
DATE = "DD MMM YYYY"
PERCENT = "0.0%"

THIN = Side(style="thin", color=INK_200)
DARK = Side(style="medium", color=INK_900)


@dataclass
class Column:
    title: str
    kind: str = "text"  # text | money | date | int
    min_width: int = 8
    max_width: int = 40
    total: bool = False  # a SUBTOTAL in the totals row


def title_block(ws: Worksheet, title: str, subtitle: str, note: str, ncols: int) -> int:
    """Three lines across the sheet. Returns the next free row."""
    last = get_column_letter(ncols)
    for row, text, font in (
        (1, title, Font(bold=True, size=16, color=INK_900)),
        (2, subtitle, Font(bold=True, size=12, color=INK_900)),
        (3, note, Font(italic=True, size=9, color=INK_600)),
    ):
        ws.merge_cells(f"A{row}:{last}{row}")
        cell = ws.cell(row=row, column=1, value=text)
        xlsx_text(cell)  # school and term names are typed text: never a formula
        cell.font = font
        cell.alignment = Alignment(vertical="center")
    ws.row_dimensions[1].height = 24
    return 5


def summary_box(ws: Worksheet, start_row: int, items: list[tuple[str, object, str | None]]) -> int:
    """Label in columns A:B, value in C. A value may be a formula. Returns the next free row."""
    row = start_row
    for label, value, number_format in items:
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=2)
        label_cell = ws.cell(row=row, column=1, value=label)
        label_cell.font = Font(size=10, color=INK_600)
        label_cell.fill = PatternFill("solid", fgColor=SURFACE_100)
        value_cell = ws.cell(row=row, column=3, value=value)
        value_cell.font = Font(bold=True, size=11, color=INK_900)
        value_cell.fill = PatternFill("solid", fgColor=SURFACE_100)
        value_cell.alignment = Alignment(horizontal="right")
        if number_format:
            value_cell.number_format = number_format
        for col in (1, 2, 3):
            ws.cell(row=row, column=col).border = Border(top=THIN, bottom=THIN)
        row += 1
    return row + 1


def table(ws: Worksheet, header_row: int, columns: list[Column], rows: list[list], *, totals_label: str = "Total") -> tuple[int, int, int]:
    """Writes the header, the rows and a totals row. Returns (first data row, last data row, totals row).
    With no rows, last data row is header_row and the totals are zero."""
    # A word column straight after a number column gets a small gap, or "0.00 Paid" reads as one value.
    indents = [
        1 if i and columns[i - 1].kind in ("money", "int") and column.kind in ("text", "date") else 0
        for i, column in enumerate(columns)
    ]
    for col, column in enumerate(columns, start=1):
        cell = ws.cell(row=header_row, column=col, value=column.title)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor=INK_900)
        cell.alignment = Alignment(
            horizontal="right" if column.kind in ("money", "int") else "left", vertical="center", wrap_text=True,
            indent=indents[col - 1],
        )
    ws.row_dimensions[header_row].height = 30

    # One named style per kind of column, given to each cell by name. Setting font, border and alignment cell by cell
    # made openpyxl compare style objects tens of thousands of times: 6.7 s of CPU for a 2,800-row aging report.
    styles = [_data_style(ws, column.kind, indents[i]) for i, column in enumerate(columns)]
    first = header_row + 1
    r = first
    for values in rows:
        for col, (column, value) in enumerate(zip(columns, values, strict=True), start=1):
            cell = ws.cell(row=r, column=col, value=value)
            cell.style = styles[col - 1]
            if column.kind == "text":
                xlsx_text(cell)  # typed text is never a formula
        r += 1
    last = r - 1 if rows else header_row

    totals_row = r
    ws.cell(row=totals_row, column=1, value=totals_label).font = Font(bold=True, color=INK_900)
    for col, column in enumerate(columns, start=1):
        cell = ws.cell(row=totals_row, column=col)
        cell.fill = PatternFill("solid", fgColor=SURFACE_100)
        cell.border = Border(top=DARK, bottom=DARK)
        if column.total:
            letter = get_column_letter(col)
            # 109 = SUM that skips rows hidden by a filter, so filtering to one class totals that class.
            cell.value = f"=SUBTOTAL(109,{letter}{first}:{letter}{max(last, first)})" if rows else 0
            cell.number_format = MONEY if column.kind == "money" else "0"
            cell.font = Font(bold=True, color=INK_900)

    if rows:
        span = f"A{first}:{get_column_letter(len(columns))}{last}"
        ws.conditional_formatting.add(span, FormulaRule(formula=["MOD(ROW(),2)=0"], fill=PatternFill("solid", fgColor=BAND)))
    _fit_widths(ws, columns, rows)
    ws.freeze_panes = ws.cell(row=first, column=1)
    ws.auto_filter.ref = f"A{header_row}:{get_column_letter(len(columns))}{last}"
    return first, last, totals_row


def _data_style(ws: Worksheet, kind: str, indent: int) -> str:
    """The workbook's named style for a data cell of this kind, added the first time it is needed."""
    name = f"Ledgr {kind}" + (" indented" if indent else "")
    workbook = ws.parent
    if name not in workbook.named_styles:
        style = NamedStyle(name=name, border=Border(bottom=THIN))
        if kind == "text":
            style.number_format = "@"  # admission numbers like 0457 stay as typed
            if indent:
                style.alignment = Alignment(indent=1)
        elif kind == "money":
            style.number_format = MONEY
        elif kind == "date":
            style.number_format = DATE
            style.alignment = Alignment(horizontal="left", indent=indent)
        elif kind == "int":
            style.number_format = "0"
        workbook.add_named_style(style)
    return name


def colour_words(ws: Worksheet, column_letter: str, first: int, last: int, colours: dict[str, str]) -> None:
    """Text colour by the word in a cell (a status or an overdue band), kept through sorting."""
    if last < first:
        return
    for word, colour in colours.items():
        ws.conditional_formatting.add(
            f"{column_letter}{first}:{column_letter}{last}",
            FormulaRule(formula=[f'{column_letter}{first}="{word}"'], font=Font(color=colour, bold=True)),
        )


def print_setup(ws: Worksheet, header_row: int, footer_label: str) -> None:
    ws.sheet_view.showGridLines = False
    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_title_rows = f"{header_row}:{header_row}"
    ws.page_margins.left = ws.page_margins.right = 0.4
    ws.page_margins.top = ws.page_margins.bottom = 0.6
    ws.oddFooter.left.text = footer_label.replace("&", "&&")  # & starts a header/footer code in Excel
    ws.oddFooter.left.size = 8
    ws.oddFooter.right.text = "Page &P of &N"
    ws.oddFooter.right.size = 8


def _fit_widths(ws: Worksheet, columns: list[Column], rows: list[list]) -> None:
    for col, column in enumerate(columns, start=1):
        # A short heading fits on one line; a long one ("Total Billed (KES)") may wrap onto two.
        title = column.title
        longest = len(title) if len(title) <= 14 else max((len(w) for w in title.split()), default=0)
        for values in rows:
            value = values[col - 1]
            if value is None:
                continue
            if column.kind == "money":
                length = len(f"{value:,.2f}") if isinstance(value, (int, float)) else 12  # a formula: assume a sum
            elif column.kind == "date" and isinstance(value, date):
                length = 11
            else:
                length = len(str(value))
            longest = max(longest, length)
        ws.column_dimensions[get_column_letter(col)].width = max(column.min_width, min(column.max_width, longest + 3))
