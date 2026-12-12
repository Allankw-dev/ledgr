"""Things the school office could not do, or could do wrong: replace a voided invoice, give two students one admission
number, bring back a removed student, save a term that ends before it starts."""

import threading
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.core.deps import _user_state
from app.core.security import create_access_token
from app.models.enums import FeeCategory, GuardianLinkStatus, InvoiceStatus
from app.models.invoice import FeeStructure, Invoice
from app.models.school import School
from app.models.student import Student, StudentGuardian, Term
from tests.conftest import needs_db

pytestmark = needs_db
DUE = (datetime.now(timezone.utc) + timedelta(days=20)).isoformat()


@pytest.fixture()
def client(world):
    from app.core import cache
    from app.core.rate_limit import limiter
    from app.main import app

    _user_state.clear()
    limiter.reset()
    cache.bump(world.school.id, "fin")
    c = TestClient(app)
    c.headers["Authorization"] = "Bearer " + create_access_token(world.bursar.id, world.school.id, "BURSAR")
    return c


@pytest.fixture()
def fee(db, world):
    db.add(FeeStructure(school_id=world.school.id, term_id=world.term.id, category=FeeCategory.TUITION, name="Tuition", amount=Decimal("8000")))
    db.commit()


# ---------------------------------------------------------------------------------------------- replacing a voided bill


def _issue(client, world):
    return client.post("/api/invoices", json={"student_id": world.student.id, "term_id": world.term.id, "due_date": DUE})


def test_a_voided_invoice_can_be_replaced_once(db, world, client, fee):
    assert _issue(client, world).status_code == 409  # one is already there
    assert client.post(f"/api/invoices/{world.invoice.id}/void").status_code == 200
    res = _issue(client, world)
    assert res.status_code == 201, res.text
    assert Decimal(res.json()["total_amount"]) == Decimal("8000")
    assert _issue(client, world).status_code == 409

    # ...and the replacement can itself be voided and replaced.
    assert client.post(f"/api/invoices/{res.json()['id']}/void").status_code == 200
    assert _issue(client, world).status_code == 201


def test_the_database_still_refuses_two_live_invoices_for_one_term(db, world):
    db.add(Invoice(
        school_id=world.school.id, student_id=world.student.id, term_id=world.term.id, total_amount=Decimal("1"),
        due_date=datetime.now(timezone.utc), status=InvoiceStatus.ISSUED,
    ))
    with pytest.raises(IntegrityError):
        db.flush()


def test_the_list_offers_to_replace_only_a_voided_invoice_nobody_replaced(db, world, client, fee):
    def offers():
        return {i["id"]: i["can_replace"] for i in client.get("/api/invoices").json()["items"]}

    assert offers() == {world.invoice.id: False}
    client.post(f"/api/invoices/{world.invoice.id}/void")
    assert offers() == {world.invoice.id: True}
    client.post(f"/api/students/{world.student.id}/deactivate")
    assert offers() == {world.invoice.id: False}
    client.post(f"/api/students/{world.student.id}/reactivate")
    new = _issue(client, world).json()["id"]
    assert offers() == {world.invoice.id: False, new: False}


def test_invoices_with_one_due_date_are_listed_in_a_fixed_order(db, world, client, fee):
    db.add_all(Student(school_id=world.school.id, admission_number=f"B{i}", full_name=name) for i, name in enumerate(["Zed", "Abel", "Moses"]))
    db.commit()
    client.post("/api/invoices/bulk-generate", json={"term_id": world.term.id, "due_date": DUE})
    pages = [client.get("/api/invoices", params={"page": p, "page_size": 1}).json()["items"][0]["student_name"] for p in (1, 2, 3)]
    assert pages == ["Abel", "Moses", "Zed"]


def test_generating_for_everyone_does_not_bill_a_voided_student_again(db, world, client, fee):
    client.post(f"/api/invoices/{world.invoice.id}/void")
    db.add(Student(school_id=world.school.id, admission_number="1002", full_name="New Kid"))
    db.commit()
    res = client.post("/api/invoices/bulk-generate", json={"term_id": world.term.id, "due_date": DUE}).json()
    assert (res["created"], res["skipped"]) == (1, 1)
    assert "voided" in res["errors"][0]["error"]


def test_a_voided_invoice_is_not_money_anyone_owes(db, world, client, fee):
    db.add(StudentGuardian(
        student_id=world.student.id, user_id=world.parent.id, relationship_type="mother", status=GuardianLinkStatus.APPROVED,
    ))
    db.commit()
    parent = TestClient(client.app)
    parent.headers["Authorization"] = "Bearer " + create_access_token(world.parent.id, world.school.id, "PARENT")

    def owed():
        a = client.get("/api/reports/analytics").json()
        [term] = a["by_term"] if "by_term" in a else a["collection_by_term"]
        [child] = parent.get("/api/parent/students").json()
        return Decimal(a["total_outstanding"]), Decimal(term["total_billed"]), Decimal(child["balance_due"])

    assert owed() == (10000, 10000, 10000)
    client.post(f"/api/invoices/{world.invoice.id}/void")
    assert owed() == (0, 0, 0)  # at once: voiding also refreshes the cached dashboard
    _issue(client, world)
    assert owed() == (8000, 8000, 8000)


def test_the_assistants_leave_voided_invoices_out(db, world, client, fee):
    from app.services.analytics_service import search_students
    from app.services.parent_data_service import get_children_overview, get_invoice_details, get_term_summary

    db.add(StudentGuardian(
        student_id=world.student.id, user_id=world.parent.id, relationship_type="mother", status=GuardianLinkStatus.APPROVED,
    ))
    db.commit()
    client.post(f"/api/invoices/{world.invoice.id}/void")
    _issue(client, world)
    db.expire_all()
    assert Decimal(search_students(db, world.school.id, "Kid")[0]["balance"]) == 8000
    assert Decimal(get_children_overview(db, world.parent.id)[0]["balance"]) == 8000
    assert Decimal(get_term_summary(db, world.parent.id)[0]["total_billed"]) == 8000
    details = get_invoice_details(db, world.parent.id)
    assert sorted((d["status"], Decimal(d["balance"])) for d in details) == [("CANCELLED", 0), ("ISSUED", 8000)]


# ---------------------------------------------------------------------------------------------------- admission numbers


def _add(client, number, name="Second Kid"):
    return client.post("/api/students", json={"admission_number": number, "full_name": name})


def test_two_current_students_cannot_share_an_admission_number(db, world, client):
    res = _add(client, " 1001 ")
    assert res.status_code == 409 and "Kid One" in res.json()["detail"]
    assert _add(client, "ADM/7").json()["admission_number"] == "ADM/7"
    assert _add(client, "adm/7 ", "Third Kid").status_code == 409
    assert _add(client, "   ").status_code == 422


def test_editing_a_student_cannot_take_someone_elses_number(world, client):
    other = _add(client, "1002").json()["id"]
    assert client.patch(f"/api/students/{other}", json={"admission_number": "1001"}).status_code == 409
    # keeping your own number, or changing only its letters' case, is fine
    assert client.patch(f"/api/students/{other}", json={"admission_number": "1002", "full_name": "New Name"}).status_code == 200
    assert client.patch(f"/api/students/{other}", json={"admission_number": " 1003a "}).json()["admission_number"] == "1003a"
    assert client.patch(f"/api/students/{other}", json={"admission_number": "1003A"}).status_code == 200


def test_students_who_already_share_a_number_can_still_have_other_details_corrected(db, world, client):
    twin = Student(school_id=world.school.id, admission_number="1001", full_name="Old Duplicate")
    db.add(twin)
    db.commit()
    res = client.patch(f"/api/students/{twin.id}", json={"admission_number": "1001", "full_name": "Fixed Name"})
    assert res.status_code == 200 and res.json()["full_name"] == "Fixed Name"


def test_another_schools_numbers_do_not_matter(db, world, client):
    school = School(name="Rival", country="KE", contact_email="o@rival.example")
    db.add(school)
    db.flush()
    db.add(Student(school_id=school.id, admission_number="77", full_name="Theirs"))
    db.commit()
    assert _add(client, "77").status_code == 201


def test_the_same_number_sent_twice_at_once_is_saved_once(db, world, client):
    start, codes = threading.Barrier(2), []

    def run():
        start.wait()
        codes.append(_add(client, "555").status_code)

    threads = [threading.Thread(target=run) for _ in range(2)]
    [t.start() for t in threads]
    [t.join(20) for t in threads]
    assert sorted(codes) == [201, 409]


# --------------------------------------------------------------------------------------------- bringing a student back


def test_a_removed_student_can_be_found_and_restored(db, world, client):
    client.post(f"/api/students/{world.student.id}/deactivate")
    assert client.get("/api/students").json()["items"] == []
    for q in (None, "kid", "1001"):
        found = client.get("/api/students", params={"removed": True, **({"q": q} if q else {})}).json()["items"]
        assert [s["id"] for s in found] == [world.student.id]
    assert client.get("/api/students", params={"removed": True, "q": "%"}).json()["items"] == []

    res = client.post(f"/api/students/{world.student.id}/reactivate")
    assert res.status_code == 200 and res.json()["is_active"] is True
    assert [s["id"] for s in client.get("/api/students").json()["items"]] == [world.student.id]
    assert client.post(f"/api/students/{world.student.id}/reactivate").status_code == 200  # twice does no harm


def test_restoring_is_refused_when_the_number_was_reused_or_the_plan_is_full(db, world, client):
    client.post(f"/api/students/{world.student.id}/deactivate")
    new = _add(client, "1001")
    assert new.status_code == 201  # a number only a leaver holds can be used again
    res = client.post(f"/api/students/{world.student.id}/reactivate")
    assert res.status_code == 409 and "Second Kid" in res.json()["detail"]

    client.patch(f"/api/students/{new.json()['id']}", json={"admission_number": "1009"})
    world.school.learner_limit = 1
    db.commit()
    assert client.post(f"/api/students/{world.student.id}/reactivate").status_code == 402


def test_teachers_do_not_see_removed_students_and_other_schools_cannot_restore_them(db, world, client):
    from app.models.enums import UserRole
    from app.models.school import User

    rival = School(name="Rival", country="KE", contact_email="o@rival.example")
    db.add(rival)
    db.flush()
    teacher = User(school_id=world.school.id, email="t@test.example", password_hash="x", role=UserRole.TEACHER, full_name="T")
    stranger = User(school_id=rival.id, email="b@rival.example", password_hash="x", role=UserRole.BURSAR, full_name="B")
    db.add_all([teacher, stranger])
    db.commit()
    client.post(f"/api/students/{world.student.id}/deactivate")

    client.headers["Authorization"] = "Bearer " + create_access_token(teacher.id, world.school.id, "TEACHER")
    assert client.get("/api/students").status_code == 200
    assert client.get("/api/students", params={"removed": True}).status_code == 403
    assert client.post(f"/api/students/{world.student.id}/reactivate").status_code == 403
    client.headers["Authorization"] = "Bearer " + create_access_token(stranger.id, rival.id, "BURSAR")
    assert client.get("/api/students", params={"removed": True}).json()["items"] == []
    assert client.post(f"/api/students/{world.student.id}/reactivate").status_code == 404


# ---------------------------------------------------------------------------------------------------- terms and grades


def _term(client, name, start="2027-01-04T00:00:00Z", end="2027-04-02T00:00:00Z"):
    return client.post("/api/terms", json={"name": name, "start_date": start, "end_date": end})


def test_a_term_must_end_after_it_starts(db, world, client):
    for end in ("2026-12-01T00:00:00Z", "2027-01-04T00:00:00Z"):
        res = _term(client, "Term 1 2027", end=end)
        assert res.status_code == 422 and "after it starts" in res.json()["detail"]
    assert db.scalar(select(func.count()).select_from(Term)) == 1


def test_two_terms_or_grades_cannot_share_a_name(world, client):
    assert _term(client, "term  1").status_code == 409  # "Term 1" exists
    assert _term(client, "Term 1 2027").status_code == 201
    assert client.post("/api/classes", json={"name": " Grade 4 "}).json()["name"] == "Grade 4"
    for again in ("Grade 4", "grade4", "GRADE  4"):
        res = client.post("/api/classes", json={"name": again})
        assert res.status_code == 409 and res.json()["detail"] == "You already have a grade called Grade 4."
    assert client.post("/api/classes", json={"name": "Grade 4 East"}).status_code == 201
