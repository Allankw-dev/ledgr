"""The Excel student import: reading messy school files, the checks, and the all-or-nothing save."""

import io
import uuid
import zipfile
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook
from sqlalchemy import event, func, select

from app.core.database import engine
from app.core.security import create_access_token
from app.main import app
from app.models.enums import PaymentMethod, UserRole
from app.models.invoice import Invoice
from app.models.payment import AuditLog
from app.models.school import School, User
from app.models.student import GuardianInvite, SchoolClass, Student, StudentGuardian, Term
from app.services import student_import_file as reader
from app.services.student_import_file import ImportFileError, build_template, read_students
from app.services.student_import_service import OPENING_TERM_NAME
from tests.conftest import install_phone_key_function, needs_db

HEADINGS = [f.title for f in reader.FIELDS]
DUE = (datetime.now(timezone.utc) + timedelta(days=14)).date()


def make_file(*rows, headings=HEADINGS, above=()) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    for row in (*above, headings, *rows):
        sheet.append(list(row))
    out = io.BytesIO()
    workbook.save(out)
    return out.getvalue()


def student(adm="A1", name="Amani Otieno", grade=None, born=None, parent=None, phone=None, email=None, relation=None, owed=None):
    return [adm, name, grade, born, parent, phone, email, relation, owed]


def only_row(**cells):
    parsed = read_students(make_file(student(**cells)))
    assert parsed.errors == []
    return parsed.rows[0]


def only_error(**cells):
    parsed = read_students(make_file(student(**cells)))
    assert len(parsed.errors) == 1 and parsed.rows == []
    assert parsed.errors[0].row == 2
    return parsed.errors[0]


# ---- reading a file (no database needed) -----------------------------------------------------


def test_the_template_reads_back_as_an_empty_list_with_every_column_recognised():
    parsed = read_students(build_template())
    assert (parsed.row_count, parsed.errors, parsed.ignored_columns) == (0, [], [])


def test_the_template_keeps_leading_zeros_by_formatting_number_columns_as_text():
    sheet = load_workbook(io.BytesIO(build_template()))["Students"]
    assert sheet.column_dimensions["A"].number_format == "@"
    assert sheet.column_dimensions["F"].number_format == "@"


def test_a_schools_own_headings_and_a_title_above_them_are_understood():
    content = make_file(
        ["0457", "Amani Otieno", "4 East", 4500, "Bus 2"],
        headings=["ADM NO.", "Name", "Class", "Fee Balance", "Route"], above=[["Test Academy"], []],
    )
    parsed = read_students(content)
    [row] = parsed.rows
    assert (row.row, row.admission_number, row.class_name, row.opening_balance) == (4, "0457", "4 East", Decimal("4500"))
    assert parsed.ignored_columns == ["Route"]


def test_numbers_excel_stored_as_numbers_come_back_as_typed():
    row = only_row(adm=457.0, parent="Wanjiru", phone=712345678)
    assert (row.admission_number, row.parent_phone) == ("457", "+254712345678")


@pytest.mark.parametrize("typed", ["0712345678", "+254 712 345 678", "254712345678", 712345678, 254712345678.0, "0712-345-678"])
def test_every_usual_way_of_writing_a_kenyan_number_gives_the_same_number(typed):
    assert only_row(parent="Wanjiru", phone=typed).parent_phone == "+254712345678"


def test_a_foreign_number_needs_its_country_code():
    assert only_row(parent="Wanjiru", phone="+256 772 123456").parent_phone == "+256772123456"
    assert only_error(parent="Wanjiru", phone="12345678901").column == "Parent phone"


@pytest.mark.parametrize("typed", ["07123456", "0712345678/0722000000", "0203456789", "none", 71234567])
def test_numbers_that_cannot_receive_an_sms_are_refused(typed):
    assert only_error(parent="Wanjiru", phone=typed).column == "Parent phone"


@pytest.mark.parametrize("typed", ["25/03/2016", "25-3-2016", "2016-03-25", "25 Mar 2016", datetime(2016, 3, 25), date(2016, 3, 25)])
def test_dates_are_read_day_first(typed):
    assert only_row(born=typed).date_of_birth == datetime(2016, 3, 25, tzinfo=timezone.utc)


@pytest.mark.parametrize("typed", ["03/25/2016", "2016", 42454, "25/03/2099", "soon"])
def test_a_date_that_is_unclear_or_impossible_is_refused_not_guessed(typed):
    assert only_error(born=typed).column == "Date of birth"


@pytest.mark.parametrize(
    ("typed", "expected"),
    [(4500, "4500"), (4500.5, "4500.50"), ("4,500.00", "4500"), ("KES 4,500", "4500"), ("Ksh. 4500/=", "4500"), (0, "0"), ("-", "0"), (None, "0")],
)
def test_amounts_are_read_exactly(typed, expected):
    assert only_row(owed=typed).opening_balance == Decimal(expected)


@pytest.mark.parametrize("typed", [-500, "-500", "4.500,00", "45,00", "paid", True, 10**9])
def test_amounts_that_are_unclear_are_refused_not_guessed(typed):
    assert only_error(owed=typed).column == "Opening balance"


def test_an_admission_number_excel_turned_into_a_date_is_caught():
    assert "date" in only_error(adm=datetime(2026, 1, 14)).message


def test_parent_details_need_a_name_and_a_phone_together():
    assert only_error(parent="Wanjiru").column == "Parent phone"
    assert only_error(phone="0712345678").column == "Parent name"
    assert only_error(email="w@example.com").column == "Parent phone"


def test_every_problem_in_a_row_is_reported_at_once_and_blank_rows_are_skipped():
    parsed = read_students(make_file(student(), [None] * 9, ["  "], student(adm=None, name="X", phone="1", owed="?")))
    assert (parsed.row_count, len(parsed.rows)) == (2, 1)
    assert {(e.row, e.column) for e in parsed.errors} == {
        (5, "Admission number"), (5, "Student name"), (5, "Parent phone"), (5, "Opening balance"),
    }


def test_a_repeated_admission_number_is_reported_even_when_the_row_has_another_problem():
    parsed = read_students(make_file(student("a1"), student("A1", phone="1")))
    assert [(e.row, e.column) for e in parsed.errors] == [(3, "Parent phone"), (3, "Admission number")]
    assert "row 2" in parsed.errors[1].message


@pytest.mark.parametrize("content", [b"", b"adm,name\n1,Amani", b"\xd0\xcf\x11\xe0 an old .xls file"])
def test_a_file_that_is_not_xlsx_is_refused_with_advice(content):
    with pytest.raises(ImportFileError, match="Save As"):
        read_students(content)


def test_a_damaged_xlsx_is_refused_cleanly():
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("[Content_Types].xml", "<broken")
    with pytest.raises(ImportFileError, match="couldn't be read"):
        read_students(out.getvalue())


def test_missing_or_doubled_headings_are_explained():
    with pytest.raises(ImportFileError, match="Admission number"):
        read_students(make_file(["x"], headings=["Colour"]))
    with pytest.raises(ImportFileError, match="Two columns"):
        read_students(make_file(["1", "Amani", "Ama"], headings=["Adm no", "Name", "Student name"]))


def test_a_small_file_that_unzips_to_something_huge_is_refused_before_it_is_opened():
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "x")
        archive.writestr("xl/worksheets/sheet1.xml", b"0" * (reader.MAX_UNZIPPED_BYTES + 1))
    assert len(out.getvalue()) < 100_000
    with pytest.raises(ImportFileError, match="too much data"):
        read_students(out.getvalue())


def test_a_forged_row_number_does_not_keep_the_server_counting():
    content = make_file(student())
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(content)) as old, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as new:
        for name in old.namelist():
            data = old.read(name)
            if name == "xl/worksheets/sheet1.xml":
                assert b'<row r="2"' in data
                data = data.replace(b'<row r="2"', b'<row r="999999999999"')
            new.writestr(name, data)
    assert read_students(out.getvalue()).row_count == 0


def test_more_students_than_the_limit_is_refused(monkeypatch):
    monkeypatch.setattr(reader, "MAX_STUDENTS", 2)
    with pytest.raises(ImportFileError, match="more than 2"):
        read_students(make_file(*(student(adm=f"A{i}") for i in range(3))))


# ---- over HTTP, against a real database ------------------------------------------------------


@pytest.fixture()
def client():
    with TestClient(app) as c:
        app.state.limiter.reset()
        yield c


@pytest.fixture()
def api(client, db, world):
    install_phone_key_function(db)
    db.commit()
    return _Api(client, world.bursar)


class _Api:
    def __init__(self, client, user):
        self.client = client
        self.headers = {"Authorization": f"Bearer {create_access_token(user.id, user.school_id, user.role.value)}"}

    def preview(self, content):
        return self.client.post("/api/students/import/preview/upload", files={"file": ("s.xlsx", content)}, headers=self.headers)

    def save(self, content, *, due=DUE, create_grades=False, key=None):
        data = {"create_grades": str(create_grades).lower(), **({"balances_due": due.isoformat()} if due else {})}
        headers = {**self.headers, **({"Idempotency-Key": key} if key else {})}
        return self.client.post("/api/students/import/upload", files={"file": ("s.xlsx", content)}, data=data, headers=headers)


def _count(db, model):
    db.rollback()  # see what other sessions committed
    return db.scalar(select(func.count()).select_from(model))


def _everything(db):
    return [_count(db, m) for m in (Student, SchoolClass, StudentGuardian, GuardianInvite, Invoice, Term, AuditLog)]


@needs_db
def test_preview_reports_what_would_happen_and_writes_nothing(db, world, api):
    before = _everything(db)
    res = api.preview(make_file(
        student("A1", "Amani Otieno", "Grade 4", "25/03/2016", "Wanjiru Otieno", "0712345678", None, "Mother", 4500),
        student("A2", "Baraka Otieno", "grade  4", None, "Wanjiru Otieno", "0712345678"),
    ))
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["can_import"] is True
    assert (body["student_count"], body["parents_to_invite"], body["parents_to_link"]) == (2, 2, 0)
    assert (body["opening_balance_count"], Decimal(body["opening_balance_total"])) == (1, Decimal("4500"))
    assert body["new_grades"] == ["Grade 4"]
    assert _everything(db) == before


@needs_db
def test_saving_adds_students_grades_parents_and_opening_balances(db, world, api):
    res = api.save(make_file(
        student("A1", "Amani Otieno", "Grade 4", "25/03/2016", "Wanjiru Otieno", "0712345678", "W@Example.com", "Mother", 4500),
        student("A2", "Baraka Kip"),
    ), create_grades=True)
    assert res.status_code == 201, res.text
    assert res.json() == {
        "students_added": 2, "parents_linked": 0, "parents_invited": 1, "grades_added": 1,
        "opening_balance_count": 1, "opening_balance_total": "4500.00",
    }
    amani = db.scalars(select(Student).where(Student.admission_number == "A1")).one()
    assert (amani.full_name, amani.school_class.name, amani.is_active) == ("Amani Otieno", "Grade 4", True)
    assert amani.date_of_birth.astimezone(timezone.utc).date() == date(2016, 3, 25)
    invite = db.scalars(select(GuardianInvite)).one()
    assert (invite.student_id, invite.phone, invite.email, invite.relationship_type) == (
        amani.id, "+254712345678", "w@example.com", "mother",
    )
    invoice = db.scalars(select(Invoice).where(Invoice.student_id == amani.id)).one()
    assert (invoice.total_amount, invoice.amount_paid, invoice.status.value) == (Decimal("4500.00"), Decimal("0.00"), "ISSUED")
    assert invoice.due_date.astimezone(timezone.utc).date() == DUE
    actions = db.scalars(select(AuditLog.action).where(AuditLog.user_id == world.bursar.id)).all()
    assert sorted(actions) == ["GUARDIAN_INVITED", "STUDENTS_IMPORTED", "STUDENT_CREATED", "STUDENT_CREATED"]


@needs_db
def test_opening_balances_go_in_one_term_older_than_the_rest_and_are_reused(db, world, api):
    assert api.save(make_file(student("A1", owed=100))).status_code == 201
    assert api.save(make_file(student("A2", owed=200))).status_code == 201
    db.rollback()
    terms = db.scalars(select(Term).order_by(Term.start_date.desc())).all()
    assert [t.name for t in terms] == [world.term.name, OPENING_TERM_NAME]
    assert db.scalar(select(func.count()).select_from(Invoice).where(Invoice.term_id == terms[1].id)) == 2


@needs_db
def test_an_opening_balance_can_be_paid_and_the_next_term_still_billed(db, world, api):
    from app.services.payment_service import record_confirmed_payment

    assert api.save(make_file(student("A1", owed=1000))).status_code == 201
    db.rollback()
    invoice = db.scalars(select(Invoice).join(Student, Student.id == Invoice.student_id).where(Student.admission_number == "A1")).one()
    record_confirmed_payment(
        db, school_id=world.school.id, student_id=invoice.student_id, amount=Decimal("400"), method=PaymentMethod.CASH,
        invoice_id=invoice.id, reference_code=None, actor_user_id=world.bursar.id,
    )
    db.refresh(invoice)
    assert (invoice.amount_paid, invoice.status.value) == (Decimal("400.00"), "PARTIALLY_PAID")
    db.add(Invoice(school_id=world.school.id, student_id=invoice.student_id, term_id=world.term.id, total_amount=Decimal("1"), due_date=invoice.due_date))
    db.commit()  # one invoice per student per term: the opening balance didn't take Term 1's place


@needs_db
@pytest.mark.parametrize(
    "bad",
    [student("A2", phone="123", parent="Wanjiru"), student("a1", "Same Number"), student("1001", "Taken Number"), student("A2", owed="lots")],
)
def test_one_bad_row_means_nothing_at_all_is_saved(db, world, api, bad):
    before = _everything(db)
    content = make_file(student("A1", grade="Grade 9", parent="Wanjiru", phone="0712345678", owed=50), bad)
    body = api.preview(content).json()
    assert (body["can_import"], body["error_count"], body["errors"][0]["row"]) == (False, 1, 3)
    res = api.save(content, create_grades=True)
    assert res.status_code == 422 and "Nothing was saved" in res.json()["detail"]
    assert _everything(db) == before


@needs_db
def test_a_failure_in_the_middle_of_saving_leaves_nothing_behind(db, world, api, monkeypatch):
    before = _everything(db)

    def fail(_conn, _cursor, statement, *_args):
        if statement.startswith("INSERT INTO invoices"):
            raise RuntimeError("connection lost")

    event.listen(engine, "before_cursor_execute", fail)
    try:
        with pytest.raises(RuntimeError):
            api.save(make_file(student("A1", grade="Grade 9", owed=50)), create_grades=True)
    finally:
        event.remove(engine, "before_cursor_execute", fail)
    assert _everything(db) == before


@needs_db
def test_new_grades_are_only_created_when_asked_for(db, world, api):
    content = make_file(student("A1", grade="Grad 4"))
    res = api.save(content)
    assert res.status_code == 422 and "Grad 4" in res.json()["detail"]
    assert _count(db, SchoolClass) == 0
    assert api.save(content, create_grades=True).status_code == 201


@needs_db
def test_existing_grades_are_matched_however_they_are_typed(db, world, api):
    db.add(SchoolClass(school_id=world.school.id, name="Grade 4"))
    db.commit()
    content = make_file(student("A1", grade="GRADE 4"), student("A2", grade="grade4"), student("A3", grade=4))
    assert api.preview(content).json()["new_grades"] == []
    assert api.save(content).json()["grades_added"] == 0
    db.rollback()
    assert {s.school_class.name for s in db.scalars(select(Student).where(Student.admission_number.like("A%")))} == {"Grade 4"}


@needs_db
def test_a_parent_with_an_account_is_linked_and_a_different_name_is_flagged(db, world, api):
    world.parent.phone = "+254712345678"
    db.commit()
    content = make_file(student("A1", parent="parent", phone="0712345678"), student("A2", parent="Someone Else", phone="0712 345 678"))
    body = api.preview(content).json()
    assert (body["parents_to_link"], body["parents_to_invite"]) == (2, 0)
    assert any(w["row"] == 3 and "will see this student" in w["message"] for w in body["warnings"])
    assert not [w for w in body["warnings"] if w["row"] == 2]
    assert api.save(content).json()["parents_linked"] == 2
    db.rollback()
    assert set(db.scalars(select(StudentGuardian.user_id))) == {world.parent.id}
    assert "GUARDIAN_LINKED" in db.scalars(select(AuditLog.action)).all()


@needs_db
def test_a_number_two_parents_share_is_not_linked_to_either(db, world, api):
    world.parent.phone = "+254712345678"
    db.add(User(school_id=world.school.id, email="second@test.example", password_hash="x", role=UserRole.PARENT, full_name="Second", phone="0712345678"))
    db.commit()
    body = api.preview(make_file(student("A1", parent="Parent", phone="0712345678"))).json()
    assert (body["parents_to_link"], body["parents_to_invite"]) == (0, 1)


@needs_db
def test_a_staff_email_cannot_be_used_as_a_parents(db, world, api):
    body = api.preview(make_file(student("A1", parent="Bursar", phone="0712345678", email=world.bursar.email.upper()))).json()
    assert body["errors"][0]["column"] == "Parent email"


@needs_db
def test_another_schools_students_and_parents_are_never_matched_or_mentioned(db, world, api):
    other = School(name="Other", country="KE", contact_email="o@other.example")
    db.add(other)
    db.flush()
    db.add_all([
        Student(school_id=other.id, admission_number="A1", full_name="Secret Child"),
        User(school_id=other.id, email="secret@other.example", password_hash="x", role=UserRole.PARENT, full_name="Secret Parent", phone="+254712345678"),
        SchoolClass(school_id=other.id, name="Grade 4"),
    ])
    db.commit()
    res = api.preview(make_file(student("A1", grade="Grade 4", parent="Wanjiru", phone="0712345678", email="secret@other.example")))
    body = res.json()
    assert body["can_import"] is True and body["parents_to_link"] == 0 and body["new_grades"] == ["Grade 4"]
    assert "Secret" not in res.text


@needs_db
def test_a_removed_students_number_can_be_used_again_with_a_warning(db, world, api):
    world.student.is_active = False
    db.commit()
    content = make_file(student("1001"))
    body = api.preview(content).json()
    assert body["can_import"] is True and "Kid One" in body["warnings"][0]["message"]
    assert api.save(content).status_code == 201


@needs_db
def test_the_learner_limit_counts_the_whole_file(db, world, api):
    db.get(School, world.school.id).learner_limit = 2  # one is enrolled already
    db.commit()
    content = make_file(student("A1"), student("A2"))
    body = api.preview(content).json()
    assert body["can_import"] is False and body["errors"][0]["row"] == 0
    assert api.save(content).status_code == 402
    assert _count(db, Student) == 1


@needs_db
@pytest.mark.parametrize("due", [None, datetime.now(timezone.utc).date()])
def test_opening_balances_need_a_due_date_after_today(db, world, api, due):
    res = api.save(make_file(student("A1", owed=10)), due=due)
    assert res.status_code == 422 and "due" in res.json()["detail"]
    assert api.save(make_file(student("A1")), due=due).status_code == 201  # nothing owed, so no date needed


@needs_db
def test_sending_the_same_import_twice_adds_the_students_once(db, world, api):
    content, key = make_file(student("A1"), student("A2")), uuid.uuid4().hex
    first, retry = api.save(content, key=key), api.save(content, key=key)
    assert (first.status_code, retry.status_code) == (201, 201)
    assert retry.json() == first.json() and retry.headers["Idempotent-Replay"] == "true"
    assert api.save(content, key=uuid.uuid4().hex).status_code == 422  # a fresh attempt sees they are already there
    assert _count(db, Student) == 3


@needs_db
def test_the_number_of_queries_does_not_grow_with_the_file(db, world, api):
    def queries(n, prefix):
        seen = []

        def record(_conn, _cursor, statement, *_args):
            seen.append(statement)

        content = make_file(*(
            student(f"{prefix}{i}", f"Kid {i}", "Grade 4", None, f"Parent {i}", f"07{i:08d}", f"{prefix}{i}@example.com", None, 100)
            for i in range(n)
        ))
        event.listen(engine, "before_cursor_execute", record)
        try:
            res = api.save(content, create_grades=True)
        finally:
            event.remove(engine, "before_cursor_execute", record)
        assert res.status_code == 201, res.text
        return len(seen)

    queries(1, "warm")  # creates the grade and the opening term
    assert queries(400, "big") == queries(2, "small")


@needs_db
def test_only_the_office_can_import_and_the_words_import_and_template_are_not_student_ids(client, db, world, api):
    res = client.get("/api/students/import/template", headers=api.headers)
    assert res.status_code == 200 and read_students(res.content).row_count == 0
    teacher = User(school_id=world.school.id, email="t@test.example", password_hash="x", role=UserRole.TEACHER, full_name="T")
    db.add(teacher)
    db.commit()
    for user in (world.parent, teacher):
        other = _Api(client, user)
        assert client.get("/api/students/import/template", headers=other.headers).status_code == 403
        assert other.preview(make_file(student())).status_code == 403
        assert other.save(make_file(student())).status_code == 403
    assert client.post("/api/students/import/upload", files={"file": ("s.xlsx", b"x")}).status_code == 401
