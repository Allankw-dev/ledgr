"""Adding bursars and admins, and switching staff accounts off and on (routers/staff.py)."""

import threading

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.deps import _user_state
from app.core.security import create_access_token
from app.models.enums import UserRole
from app.models.payment import AuditLog
from app.models.school import School, User
from app.services import staff_service
from tests.conftest import needs_db

pytestmark = needs_db


def _user(db, school_id, role, email, **extra):
    user = User(school_id=school_id, email=email, password_hash="x", role=role, full_name=email.split("@")[0].title(), **extra)
    db.add(user)
    db.commit()
    return user


def _client(user):
    from app.core.rate_limit import limiter
    from app.main import app

    limiter.reset()
    c = TestClient(app)
    c.headers["Authorization"] = "Bearer " + create_access_token(user.id, user.school_id, user.role.value, user.token_version or 0)
    return c


@pytest.fixture()
def emails(monkeypatch):
    sent = []
    monkeypatch.setattr(staff_service, "send_email", lambda to, subject, body, *a, **k: sent.append((to, body)))
    return sent


@pytest.fixture()
def admin(db, world):
    _user_state.clear()
    return _user(db, world.school.id, UserRole.SCHOOL_ADMIN, "head@test.example")


@pytest.mark.parametrize("role, words", [("BURSAR", "bursar account"), ("SCHOOL_ADMIN", "school admin account")])
def test_an_admin_adds_office_staff_who_set_their_own_password(db, world, admin, emails, role, words):
    res = _client(admin).post("/api/staff", json={"full_name": " Mary Atieno ", "email": "Mary@Test.example", "role": role})
    assert res.status_code == 201, res.text
    body = res.json()
    assert (body["full_name"], body["email"], body["role"], body["is_active"]) == ("Mary Atieno", "mary@test.example", role, True)
    assert body["invite_channels"] == ["email"]
    [(to, text)] = emails
    assert to == "mary@test.example" and words in text and "/reset-password?token=" in text
    assert "token=" not in res.text  # the link goes to the person, never to the admin

    saved = db.get(User, body["id"])
    assert saved.school_id == world.school.id and saved.role == UserRole(role)
    assert db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.action == "STAFF_ADDED", AuditLog.entity_id == saved.id)) == 1

    link = text.split("token=")[1].split()[0]
    anyone = TestClient(_client(admin).app)
    assert anyone.post("/api/auth/reset-password", json={"token": link, "new_password": "a-Long-pass-9381"}).status_code == 200
    signed_in = anyone.post("/api/auth/login", json={"email": "mary@test.example", "password": "a-Long-pass-9381"})
    assert signed_in.status_code == 200, signed_in.text


def test_an_email_already_in_use_is_refused(db, world, admin, emails):
    res = _client(admin).post("/api/staff", json={"full_name": "Copy", "email": world.bursar.email.upper(), "role": "BURSAR"})
    assert res.status_code == 409 and emails == []


@pytest.mark.parametrize("role", ["SUPER_ADMIN", "PARENT", "TEACHER"])
def test_only_office_roles_can_be_created_here(admin, emails, role):
    res = _client(admin).post("/api/staff", json={"full_name": "Someone", "email": "s@test.example", "role": role})
    assert res.status_code == 422


def test_nobody_but_an_admin_can_manage_staff(db, world, admin, emails):
    teacher = _user(db, world.school.id, UserRole.TEACHER, "teach@test.example")
    for person in (world.bursar, teacher, world.parent):
        c = _client(person)
        assert c.get("/api/staff").status_code == 403
        assert c.post("/api/staff", json={"full_name": "Me Too", "email": "n@test.example", "role": "SCHOOL_ADMIN"}).status_code == 403
        for action in ("resend-invite", "switch-off", "switch-on"):
            assert c.post(f"/api/staff/{admin.id}/{action}").status_code == 403


def test_switching_off_ends_every_session_and_switching_on_does_not_revive_them(db, world, admin):
    bursar = _client(world.bursar)
    assert bursar.get("/api/students").status_code == 200
    boss = _client(admin)
    res = boss.post(f"/api/staff/{world.bursar.id}/switch-off")
    assert res.status_code == 200 and res.json()["is_active"] is False
    assert bursar.get("/api/students").status_code == 401

    assert boss.post(f"/api/staff/{world.bursar.id}/switch-on").json()["is_active"] is True
    assert bursar.get("/api/students").status_code == 401  # must sign in again
    db.expire_all()
    assert _client(world.bursar).get("/api/students").status_code == 200
    actions = db.scalars(select(AuditLog.action).where(AuditLog.entity_id == world.bursar.id).order_by(AuditLog.created_at)).all()
    assert actions == ["STAFF_SWITCHED_OFF", "STAFF_SWITCHED_ON"]


def test_a_refresh_token_stops_working_once_switched_off(db, world, admin):
    from app.services.refresh_token_service import issue_refresh_token, rotate_refresh_token

    raw = issue_refresh_token(db, world.bursar)
    boss = _client(admin)
    boss.post(f"/api/staff/{world.bursar.id}/switch-off")
    boss.post(f"/api/staff/{world.bursar.id}/switch-on")
    db.expire_all()
    assert rotate_refresh_token(db, raw) is None


def test_a_teacher_can_be_switched_off_but_a_parent_cannot(db, world, admin):
    teacher = _user(db, world.school.id, UserRole.TEACHER, "teach@test.example")
    c = _client(admin)
    assert c.post(f"/api/staff/{teacher.id}/switch-off").status_code == 200
    assert [t["is_active"] for t in c.get("/api/teachers").json()] == [False]
    assert c.post(f"/api/staff/{world.parent.id}/switch-off").status_code == 404


def test_a_switched_off_account_gets_no_set_password_link(db, world, admin, emails):
    c = _client(admin)
    c.post(f"/api/staff/{world.bursar.id}/switch-off")
    assert c.post(f"/api/staff/{world.bursar.id}/resend-invite").status_code == 409
    c.post(f"/api/staff/{world.bursar.id}/switch-on")
    assert c.post(f"/api/staff/{world.bursar.id}/resend-invite").json()["invite_channels"] == ["email"]
    assert len(emails) == 1


def test_admins_cannot_switch_themselves_off(admin):
    assert _client(admin).post(f"/api/staff/{admin.id}/switch-off").status_code == 409


def test_two_admins_switching_each_other_off_leave_one(db, world, admin):
    from app.core.database import SystemSessionLocal

    other = _user(db, world.school.id, UserRole.SCHOOL_ADMIN, "deputy@test.example")
    school_id, pairs = world.school.id, [(admin.id, other.id), (other.id, admin.id)]
    start, results = threading.Barrier(2), []

    def run(actor_id, target_id):
        with SystemSessionLocal() as s:
            start.wait()
            try:
                staff_service.set_active(s, school_id, target_id, active=False, actor_id=actor_id)
                results.append("off")
            except Exception as exc:  # noqa: BLE001
                results.append(getattr(exc, "status_code", repr(exc)))

    threads = [threading.Thread(target=run, args=p) for p in pairs]
    [t.start() for t in threads]
    [t.join(20) for t in threads]
    assert sorted(results, key=str) == [409, "off"]


def test_another_schools_staff_are_out_of_reach(db, world, admin, emails):
    school = School(name="Rival", country="KE", contact_email="o@rival.example")
    db.add(school)
    db.flush()
    theirs = _user(db, school.id, UserRole.BURSAR, "b@rival.example")
    c = _client(admin)
    assert theirs.id not in [s["id"] for s in c.get("/api/staff").json()]
    for action in ("resend-invite", "switch-off", "switch-on"):
        assert c.post(f"/api/staff/{theirs.id}/{action}").status_code == 404
    db.refresh(theirs)
    assert theirs.is_active
