"""The PDFs and spreadsheets a school hands out must say what is true: the right totals, the right dates, the
right balance. Each test here pins one thing a reader would otherwise have been misled by."""

import csv
import io
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from reportlab import rl_config

from app.core.security import create_access_token
from app.main import app
from app.models.enums import (
    GuardianLinkStatus,
    InvoiceStatus,
    PaymentMethod,
    PaymentStatus,
)
from app.models.invoice import Invoice
from app.models.payment import Payment
from app.models.student import Student, StudentGuardian, Term
from app.services import document_style as ds
from app.services import export_service, invoice_pdf_service, statement_service
from app.services.export_service import BursarReportRow
from app.services.invoice_service import recalculate_invoice_status
from app.services.payment_service import apply_unallocated_payment
from tests.conftest import needs_db

D = Decimal
UTC = timezone.utc
NAIROBI = ds.school_zone("Africa/Nairobi")


@pytest.fixture(autouse=True)
def readable_pdfs(monkeypatch):
    """Uncompressed PDFs, so a test can read the words on the page."""
    monkeypatch.setattr(rl_config, "pageCompression", 0)


def pdf_text(data: bytes) -> str:
    assert data.startswith(b"%PDF")
    parts = [s.decode("latin-1") for s in re.findall(rb"\((.*?)(?<!\\)\)\s*Tj", data, re.DOTALL)]
    text = " ".join(parts).replace("\\(", "(").replace("\\)", ")")
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), text)


# ---- dates, numbers and names -------------------------------------------------------------------------


def test_dates_are_shown_in_the_school_time_zone_not_utc():
    # Midnight in Nairobi is 21:00 UTC the day before: printed in UTC the due date was a day early.
    due = datetime(2027, 1, 20, 21, 0, tzinfo=UTC)
    assert ds.fmt_date(due, NAIROBI) == "21 Jan 2027"
    assert ds.fmt_datetime(datetime(2027, 1, 15, 6, 5, tzinfo=UTC), NAIROBI) == "15 Jan 2027, 09:05 EAT"
    assert ds.fmt_date(datetime(2027, 1, 20, 21, 0), NAIROBI) == "21 Jan 2027"  # naive values are UTC too
    assert ds.fmt_date(None, NAIROBI) == "—"


def test_an_unknown_time_zone_falls_back_to_nairobi():
    assert ds.school_zone("Not/AZone").key == "Africa/Nairobi"
    assert ds.school_zone(None).key == "Africa/Nairobi"


def test_download_names_are_plain_ascii():
    assert ds.safe_filename("bursar-report-Term 1 – 2026") == "bursar-report-Term-1-2026"
    assert ds.safe_filename('statement-"GA/2024/0457"') == "statement-GA-2024-0457"
    assert ds.safe_filename("–––") == "download"


def test_an_open_invoice_past_its_due_date_reads_overdue():
    past, future = datetime.now(UTC) - timedelta(days=2), datetime.now(UTC) + timedelta(days=2)
    assert ds.invoice_status_label("ISSUED", past, D("10")) == "Overdue"
    assert ds.invoice_status_label("PARTIALLY_PAID", past, D("10")) == "Overdue"
    assert ds.invoice_status_label("ISSUED", future, D("10")) == "Unpaid"
    assert ds.invoice_status_label("PARTIALLY_PAID", future, D("10")) == "Partially paid"
    assert ds.invoice_status_label("PAID", past, D("0")) == "Paid"
    assert ds.invoice_status_label("CANCELLED", past, D("10")) == "Cancelled"


# ---- invoice PDF ----------------------------------------------------------------------------------------


def _invoice_pdf(**overrides) -> str:
    args = {
        "invoice_number": "INV-1A2B3C4D", "school_name": "Greenhill", "student_name": "Wanjiku", "admission_number": "GA/1",
        "class_name": "Grade 6", "term_name": "Term 1 2027", "currency": "KES",
        "due_date": datetime(2027, 1, 20, 21, 0, tzinfo=UTC), "status": "PARTIALLY_PAID",
        "total_amount": D("67000.50"), "amount_paid": D("30000"),
        "items": [{"name": "Tuition", "category": "TUITION", "amount": D("45000")},
                  {"name": "Transport", "category": "TRANSPORT", "amount": D("22000.50")}],
        "timezone_name": "Africa/Nairobi", "school_contact": "0712 345 678 · office@greenhill.example",
    }
    args.update(overrides)
    return pdf_text(invoice_pdf_service.generate_invoice_pdf(**args))


def test_invoice_shows_billed_paid_and_balance_with_the_local_due_date():
    text = _invoice_pdf()
    assert "Total billed" in text and "KES 67,000.50" in text
    assert "Paid so far" in text and "KES 30,000.00" in text
    assert "Balance due" in text and "KES 37,000.50" in text
    assert "21 January 2027" in text and "0712 345 678" in text
    assert "Page 1 of 1" in text


def test_a_cancelled_invoice_says_nothing_is_due_instead_of_a_balance():
    text = _invoice_pdf(status="CANCELLED", amount_paid=D("0"))
    assert "Nothing is due on it" in text and "Balance due" not in text


def test_a_paid_invoice_shows_a_zero_balance_not_the_total_as_if_it_were_owed():
    text = _invoice_pdf(status="PAID", amount_paid=D("67000.50"))
    assert "KES 0.00" in text and "Paid in full" in text


def test_items_that_do_not_add_up_to_the_total_get_an_adjustment_line():
    text = _invoice_pdf(total_amount=D("60000"), amount_paid=D("0"))
    assert "Adjustment" in text and "-7,000.50" in text


# ---- statement PDF ---------------------------------------------------------------------------------------


def test_statement_leaves_cancelled_invoices_out_of_the_totals_and_shows_credit_separately():
    now = datetime.now(UTC)
    text = pdf_text(statement_service.generate_fee_statement_pdf(
        school_name="Greenhill", student_name="Wanjiku", admission_number="GA/1", class_name=None, currency="KES",
        period_label="All terms",
        invoices=[
            {"number": "INV-A", "term_name": "Term 1", "due_date": now, "total_amount": D("1000"), "amount_paid": D("400"), "status": "PARTIALLY_PAID"},
            {"number": "INV-B", "term_name": "Term 2", "due_date": now, "total_amount": D("5000"), "amount_paid": D("0"), "status": "CANCELLED"},
        ],
        payments=[
            {"paid_at": now, "amount": D("400"), "method": "MPESA", "reference_code": "QX1", "applied_to": "INV-A · Term 1"},
            {"paid_at": now, "amount": D("250"), "method": "CASH", "reference_code": None, "on_invoice": False},
        ],
        timezone_name="Africa/Nairobi",
    ))
    assert "KES 1,000.00" in text and "KES 400.00" in text and "KES 600.00" in text  # billed, paid, outstanding
    assert "6,000.00" not in text  # the cancelled 5,000 is not added in
    assert "Credit held: KES 250.00" in text
    assert "Total received" in text and "650.00" in text  # 400 on the invoice + 250 credit
    assert "not counted in the totals" in text


# ---- spreadsheets --------------------------------------------------------------------------------------------


def _rows():
    past = datetime.now(UTC) - timedelta(days=3)
    return [
        BursarReportRow("A1", "Amina", "5A", D("1000"), D("400"), "ISSUED", past),
        BursarReportRow("A2", "Brian", "5A", D("500"), D("500"), "PAID", past),
    ]


def test_bursar_csv_names_the_currency_reads_statuses_in_words_and_dates_in_local_time():
    out = export_service.generate_bursar_report_csv("Greenhill", "Term 1", "KES", _rows(), "Africa/Nairobi").decode("utf-8-sig")
    lines = list(csv.reader(io.StringIO(out)))
    assert "Cancelled and draft invoices are not included" in lines[1][0]
    header = lines[3]
    assert header[3] == "Total Billed (KES)" and header[7] == "Due Date"
    assert lines[4][6] == "Overdue" and lines[5][6] == "Paid"
    assert lines[-1][3:6] == ["1500.00", "900.00", "600.00"]


def test_bursar_excel_is_laid_out_to_read_filter_and_print():
    ws = load_workbook(io.BytesIO(export_service.generate_bursar_report_xlsx("Greenhill", "Term 1", "KES", _rows(), "Africa/Nairobi"))).active
    h = export_service.HEADER_ROW
    a, b, total = h + 1, h + 2, h + 3
    # Title block, then a whole-term summary built from formulas over the table.
    assert ws["A1"].value == "Greenhill" and ws["A2"].value == "Fee report — Term 1"
    summary = {ws.cell(row=r, column=1).value: ws.cell(row=r, column=3).value for r in range(5, 10)}
    assert summary["Invoices"] == f"=COUNTA(A{a}:A{b})"
    assert summary["Total billed (KES)"] == f"=SUM(D{a}:D{b})" and summary["Outstanding (KES)"] == f"=SUM(F{a}:F{b})"
    assert summary["Collected so far"] == "=IF(C6=0,0,C7/C6)"
    # The table: balance stays a formula, totals follow the filter, statuses and dates read as words and dates.
    assert ws[f"F{a}"].value == f"=D{a}-E{a}" and ws[f"D{total}"].value == f"=SUBTOTAL(109,D{a}:D{b})"
    assert ws[f"A{total}"].value == "Total (rows shown)"
    assert ws[f"G{a}"].value == "Overdue" and ws[f"H{a}"].is_date
    assert ws[f"A{a}"].number_format == "@" and ws[f"D{a}"].number_format == "#,##0.00"
    assert ws.freeze_panes == f"A{a}" and ws.auto_filter.ref == f"A{h}:H{b}"
    assert ws.conditional_formatting  # row shading and status colours, which survive sorting
    # Printing: landscape, one page wide, the header row repeated, page numbers.
    assert ws.page_setup.orientation == "landscape" and ws.page_setup.fitToWidth == 1
    assert ws.print_title_rows == f"${h}:${h}" and "&P of &N" in ws.oddFooter.right.text


def test_an_empty_term_still_makes_a_valid_sheet():
    ws = load_workbook(io.BytesIO(export_service.generate_bursar_report_xlsx("Greenhill", "Term 1", "KES", []))).active
    h = export_service.HEADER_ROW
    assert ws["C5"].value == 0 and ws[f"A{h + 1}"].value == "Total (rows shown)" and ws[f"D{h + 1}"].value == 0


def test_csv_keeps_admission_numbers_excel_would_damage():
    from app.services.text_safety import csv_keep_digits

    assert csv_keep_digits("0457") == '="0457"'  # Excel would show 457
    assert csv_keep_digits("1234567890123456") == '="1234567890123456"'  # more than 15 digits
    assert csv_keep_digits("457") == "457" and csv_keep_digits("GA/2024/0457") == "GA/2024/0457"
    assert csv_keep_digits("=1+1") == "'=1+1"  # anything else is still defused as before
    rows = [BursarReportRow("0457", "Amina", "5A", D("10"), D("0"), "ISSUED", None)]
    out = export_service.generate_bursar_report_csv("Greenhill", "Term 1", "KES", rows).decode("utf-8-sig")
    assert list(csv.reader(io.StringIO(out)))[4][0] == '="0457"'


# ---- through the API, against a real database ---------------------------------------------------------------


@pytest.fixture()
def http(db, world):
    from app.core.rate_limit import limiter

    limiter.reset()
    yield TestClient(app)
    limiter.reset()


def _auth(w, who="bursar"):
    user = getattr(w, who)
    role = "BURSAR" if who == "bursar" else "PARENT"
    return {"Authorization": "Bearer " + create_access_token(user.id, w.school.id, role)}


def _pay(db, w, amount, *, when, invoice=True, status=PaymentStatus.CONFIRMED, ref=None):
    p = Payment(school_id=w.school.id, student_id=w.student.id, invoice_id=w.invoice.id if invoice else None,
                amount=D(amount), method=PaymentMethod.CASH, status=status, paid_at=when, reference_code=ref)
    db.add(p)
    db.commit()
    if invoice:
        recalculate_invoice_status(db, w.invoice.id)
    return p


@needs_db
def test_a_receipt_keeps_the_balance_it_had_on_the_day(db, world, http):
    w = world
    first = _pay(db, w, "3000", when=datetime.now(UTC) - timedelta(days=10))
    _pay(db, w, "5000", when=datetime.now(UTC) - timedelta(days=1))  # paid later: must not change the first receipt
    res = http.get(f"/api/payments/{first.id}/receipt", headers=_auth(w))
    assert res.status_code == 200
    text = pdf_text(res.content)
    assert "Balance after this payment" in text and "KES 7,000.00" in text  # 10,000 - 3,000, not 10,000 - 8,000
    assert ds.invoice_number(w.invoice.id) in text and "Term 1" in text
    assert ds.receipt_number(first.id) in res.headers["content-disposition"]


@needs_db
def test_a_correction_row_has_no_receipt(db, world, http):
    w = world
    original = _pay(db, w, "3000", when=datetime.now(UTC), status=PaymentStatus.REVERSED)
    correction = Payment(school_id=w.school.id, student_id=w.student.id, invoice_id=w.invoice.id, amount=D("-3000"),
                         method=PaymentMethod.CASH, status=PaymentStatus.CONFIRMED, reversal_of_id=original.id,
                         paid_at=datetime.now(UTC))
    db.add(correction)
    db.commit()
    assert http.get(f"/api/payments/{correction.id}/receipt", headers=_auth(w)).status_code == 422


@needs_db
def test_statement_hides_drafts_and_shows_moved_credit_once(db, world, http):
    w = world
    other_term = Term(school_id=w.school.id, name="Term 2", start_date=datetime.now(UTC), end_date=datetime.now(UTC) + timedelta(days=90))
    db.add(other_term)
    db.flush()
    db.add(Invoice(school_id=w.school.id, student_id=w.student.id, term_id=other_term.id, total_amount=D("99999"),
                   due_date=datetime.now(UTC) + timedelta(days=60), status=InvoiceStatus.DRAFT))
    db.add(StudentGuardian(student_id=w.student.id, user_id=w.parent.id, status=GuardianLinkStatus.APPROVED, relationship_type="mother"))
    db.commit()
    credit = _pay(db, w, "2500", when=datetime.now(UTC) - timedelta(days=3), invoice=False, ref="BANK-77")
    apply_unallocated_payment(db, w.school.id, credit.id, w.invoice.id)

    res = http.get(f"/api/students/{w.student.id}/statement", headers=_auth(w, "parent"))
    assert res.status_code == 200
    text = pdf_text(res.content)
    assert "99,999" not in text  # the draft is not a bill yet
    assert text.count("BANK-77") == 1  # the money moved onto the invoice appears once, not as payment + reversal + payment
    assert "Reversal" not in text and "Credit held" not in text
    assert "KES 2,500.00" in text and "KES 7,500.00" in text  # paid towards invoices, balance outstanding


@needs_db
def test_bursar_export_leaves_out_cancelled_and_draft_invoices_and_survives_a_dashed_term_name(db, world, http):
    w = world
    w.term.name = "Term 1 – 2027"  # an en dash used to break the download header
    # Other students, as there is one invoice per student per term.
    for n, status in enumerate((InvoiceStatus.CANCELLED, InvoiceStatus.DRAFT)):
        s = Student(school_id=w.school.id, admission_number=f"20{n}", full_name=f"Other {n}")
        db.add(s)
        db.flush()
        db.add(Invoice(school_id=w.school.id, student_id=s.id, term_id=w.term.id, total_amount=D("5000"),
                       due_date=datetime.now(UTC), status=status))
    db.commit()

    res = http.get(f"/api/reports/bursar-export?term_id={w.term.id}&format=csv", headers=_auth(w))
    assert res.status_code == 200
    assert 'filename="bursar-report-Term-1-2027.csv"' in res.headers["content-disposition"]
    rows = list(csv.reader(io.StringIO(res.content.decode("utf-8-sig"))))
    assert [r[0] for r in rows[4:-2]] == ["1001"]  # only the real bill
    assert rows[-1][3] == "10000.00"


@needs_db
def test_aging_csv_writes_bands_in_words_so_excel_cannot_turn_them_into_dates(db, world, http):
    w = world
    w.invoice.due_date = datetime.now(UTC) - timedelta(days=10)
    db.commit()
    res = http.get("/api/reports/aging/export", headers=_auth(w))
    assert res.status_code == 200
    rows = list(csv.reader(io.StringIO(res.content.decode("utf-8-sig"))))
    assert rows[0][-1] == "Balance (KES)" and rows[0][4] == "Invoice no."
    assert rows[1][7] == "1 to 30 days late" and rows[1][4] == ds.invoice_number(w.invoice.id)
    assert rows[-1][0] == "TOTAL" and rows[-1][-1] == "10000.00"
    assert re.search(r'filename="aging-report-\d{4}-\d{2}-\d{2}\.csv"', res.headers["content-disposition"])


@needs_db
def test_aging_excel_has_the_bands_as_a_summary_and_every_invoice_below(db, world, http):
    w = world
    w.invoice.due_date = datetime.now(UTC) - timedelta(days=100)
    db.commit()
    res = http.get("/api/reports/aging/export?format=xlsx&bucket=90%2B", headers=_auth(w))
    assert res.status_code == 200 and res.headers["content-type"].startswith("application/vnd.openxmlformats")
    assert re.search(r'filename="aging-report-\d{4}-\d{2}-\d{2}\.xlsx"', res.headers["content-disposition"])
    ws = load_workbook(io.BytesIO(res.content)).active
    assert "Over 90 days late" in ws["A3"].value  # the filter in force is named
    cells = {str(c.value) for row in ws.iter_rows() for c in row if c.value is not None}
    assert "Over 90 days late · 1 invoice (KES)" in cells and "Total outstanding (KES)" in cells
    header = next(r for r in range(1, 20) if ws.cell(row=r, column=1).value == "Student")
    assert ws.cell(row=header + 1, column=2).value == "1001" and ws.cell(row=header + 1, column=8).value == "Over 90 days late"
    assert ws.cell(row=header + 1, column=9).value == 10000 and ws.cell(row=header + 1, column=7).value == 100
    assert http.get("/api/reports/aging/export?format=pdf", headers=_auth(w)).status_code == 422
