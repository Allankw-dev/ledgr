"""What every Ledgr document shares: the look, the school header, page numbers, and how dates, money and invoice
statuses are written.

Dates are always shown in the school's own time zone (schools.timezone, Africa/Nairobi by default). The database
stores UTC, so a payment made at 9 a.m. in Nairobi would otherwise print as 6 a.m., and a due date stored as
midnight Nairobi time would print as the day before.
"""

from datetime import datetime, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_RIGHT
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas as pdf_canvas
from reportlab.platypus import Paragraph

from app.services.invoice_service import is_past_due
from app.services.text_safety import pdf_markup

DEFAULT_TIMEZONE = "Africa/Nairobi"

INK_900 = colors.HexColor("#16213D")
INK_600 = colors.HexColor("#3D5280")
INK_200 = colors.HexColor("#E4E2DA")
SURFACE_100 = colors.HexColor("#F4F2EC")
EMERALD_700 = colors.HexColor("#16543C")
CLAY_700 = colors.HexColor("#8A3626")

OPEN_STATUSES = {"ISSUED", "PARTIALLY_PAID", "OVERDUE"}

INVOICE_STATUS_LABELS = {
    "PAID": "Paid",
    "PARTIALLY_PAID": "Partially paid",
    "ISSUED": "Unpaid",
    "OVERDUE": "Overdue",
    "DRAFT": "Draft",
    "CANCELLED": "Cancelled",
}

METHOD_LABELS = {
    "MPESA": "M-Pesa",
    "BANK_TRANSFER": "Bank transfer",
    "CASH": "Cash",
    "CARD": "Card",
    "CHEQUE": "Cheque",
    "OTHER": "Other",
}


# ---- numbers people quote back to the school ----------------------------------------------------------


def invoice_number(invoice_id: str) -> str:
    return f"INV-{invoice_id[:8].upper()}"


def receipt_number(payment_id: str) -> str:
    return f"RCP-{payment_id[:8].upper()}"


def safe_filename(text: str) -> str:
    """A download name made only of ASCII letters, digits, dot, dash and underscore. HTTP headers are Latin-1,
    so a term called "Term 1 – 2026" (an en dash) used to make the export fail outright, and a quote in a name
    would break the header."""
    cleaned = "".join(ch if (ch.isascii() and (ch.isalnum() or ch in "._-")) else "-" for ch in text.strip())
    while "--" in cleaned:
        cleaned = cleaned.replace("--", "-")
    return cleaned.strip("-.") or "download"


# ---- dates ------------------------------------------------------------------------------------------------


def school_zone(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(name or DEFAULT_TIMEZONE)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo(DEFAULT_TIMEZONE)


def to_local(dt: datetime | None, tz: ZoneInfo) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:  # the database hands back UTC; a naive value here means UTC too
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(tz)


def fmt_date(dt: datetime | None, tz: ZoneInfo, *, long: bool = False) -> str:
    local = to_local(dt, tz)
    if local is None:
        return "—"
    return local.strftime("%d %B %Y" if long else "%d %b %Y")


def fmt_datetime(dt: datetime | None, tz: ZoneInfo) -> str:
    local = to_local(dt, tz)
    if local is None:
        return "—"
    return f"{local.strftime('%d %b %Y, %H:%M')} {local.strftime('%Z') or ''}".strip()


def now_label(tz: ZoneInfo) -> str:
    return fmt_datetime(datetime.now(timezone.utc), tz)


# ---- money and status -----------------------------------------------------------------------------------


def amount(value: Decimal) -> str:
    """A bare amount for a table whose column header already names the currency."""
    return f"{value:,.2f}"


def money(value: Decimal, currency: str) -> str:
    return f"{currency} {value:,.2f}"


def invoice_status_label(status: str, due_date: datetime | None = None, balance: Decimal | None = None) -> str:
    """The status a reader should see. An open invoice whose due date has passed reads "Overdue" even though
    its stored status only changes when a payment does (see invoice_service.is_overdue)."""
    if (
        status in OPEN_STATUSES
        and due_date is not None
        and balance is not None
        and balance > 0
        and is_past_due(to_local(due_date, timezone.utc))  # type: ignore[arg-type]
    ):
        return "Overdue"
    return INVOICE_STATUS_LABELS.get(status, status.replace("_", " ").capitalize())


# ---- layout -----------------------------------------------------------------------------------------------


def styles() -> dict[str, ParagraphStyle]:
    base = getSampleStyleSheet()
    return {
        "title": ParagraphStyle("DocSchool", parent=base["Title"], textColor=INK_900, fontSize=18, leading=22, spaceAfter=1),
        "contact": ParagraphStyle("DocContact", parent=base["Normal"], textColor=INK_600, fontSize=8.5, leading=11, alignment=TA_CENTER),
        "doctitle": ParagraphStyle("DocTitle", parent=base["Normal"], textColor=INK_900, fontSize=12, leading=15, alignment=TA_CENTER, fontName="Helvetica-Bold", spaceBefore=4),
        "subtitle": ParagraphStyle("DocSubtitle", parent=base["Normal"], textColor=INK_600, fontSize=10, leading=13),
        "section": ParagraphStyle("DocSection", parent=base["Heading2"], textColor=INK_900, fontSize=12, spaceBefore=8, spaceAfter=4),
        "label": ParagraphStyle("DocLabel", parent=base["Normal"], textColor=INK_600, fontSize=9, leading=12),
        "note": ParagraphStyle("DocNote", parent=base["Normal"], textColor=INK_600, fontSize=8.5, leading=11),
        "cell": ParagraphStyle("DocCell", parent=base["Normal"], textColor=INK_900, fontSize=8.5, leading=10.5),
        "cell_bold": ParagraphStyle("DocCellBold", parent=base["Normal"], textColor=INK_900, fontSize=8.5, leading=10.5, fontName="Helvetica-Bold"),
        "cell_bold_right": ParagraphStyle("DocCellBoldRight", parent=base["Normal"], textColor=INK_900, fontSize=8.5, leading=10.5, fontName="Helvetica-Bold", alignment=TA_RIGHT),
        "cell_right": ParagraphStyle("DocCellRight", parent=base["Normal"], textColor=INK_900, fontSize=8.5, leading=10.5, alignment=TA_RIGHT),
        "value": ParagraphStyle("DocValue", parent=base["Normal"], textColor=INK_900, fontSize=10, leading=13, fontName="Helvetica-Bold"),
        "footer": ParagraphStyle("DocFooter", parent=base["Normal"], textColor=INK_600, fontSize=8, leading=10, alignment=TA_CENTER),
    }


def cell(text, style: ParagraphStyle) -> Paragraph:
    """A table cell that wraps instead of running over its neighbour. Typed text is escaped (see text_safety)."""
    return Paragraph(pdf_markup("" if text is None else text), style)


def contact_line(email: str | None, phone: str | None, address: str | None) -> str:
    return " · ".join(part.strip() for part in (address, phone, email) if part and part.strip())


def school_header(story: list, st: dict, school_name: str, contact: str | None, doc_title: str) -> None:
    story.append(Paragraph(pdf_markup(school_name), st["title"]))
    if contact:
        story.append(Paragraph(pdf_markup(contact), st["contact"]))
    story.append(Paragraph(pdf_markup(doc_title), st["doctitle"]))


def page_template(doc_label: str):
    """A canvas class that writes "<doc label> · Page n of N" at the foot of every page. N is only known once
    the whole document is laid out, so pages are held back and stamped at save time."""
    if len(doc_label) > 90:
        doc_label = doc_label[:89] + "…"

    class NumberedCanvas(pdf_canvas.Canvas):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._pages: list[dict] = []

        def showPage(self):
            self._pages.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            total = len(self._pages)
            for state in self._pages:
                self.__dict__.update(state)
                self.setFont("Helvetica", 7.5)
                self.setFillColor(INK_600)
                width = self._pagesize[0]
                self.drawCentredString(width / 2, 10 * mm, f"{doc_label} · Page {self._pageNumber} of {total}")
                super().showPage()
            super().save()

    return NumberedCanvas
