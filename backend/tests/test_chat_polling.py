"""Open chats poll their thread every few seconds, so an unchanged thread must be cheap.

Both thread endpoints send an ETag and answer 304 (no body) to a matching If-None-Match. Anything the reader would
see differently (a new message, a tick turning blue, a deletion) must change the ETag, or the screen goes stale.
A group-chat poll with nothing new must not write to the database either.
"""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import settings
from app.core.etag import make_etag, matches
from tests.conftest import needs_db

pytestmark = needs_db


@pytest.fixture()
def people(db, world):
    """A Grade 4 parent, the Grade 4 teacher, and a private conversation between them."""
    from app.models.direct_message import DirectConversation
    from app.models.enums import GuardianLinkStatus, UserRole
    from app.models.school import User
    from app.models.student import SchoolClass, StudentGuardian
    from app.models.teacher_class_assignment import TeacherClassAssignment

    cls = SchoolClass(school_id=world.school.id, name="Grade 4")
    teacher = User(school_id=world.school.id, email=f"t-{uuid.uuid4().hex[:6]}@test.example", password_hash="x",
                   role=UserRole.TEACHER, full_name="Teacher")
    db.add_all([cls, teacher])
    db.flush()
    world.student.class_id = cls.id
    db.add_all([
        StudentGuardian(student_id=world.student.id, user_id=world.parent.id, relationship_type="mother", status=GuardianLinkStatus.APPROVED),
        TeacherClassAssignment(teacher_user_id=teacher.id, class_id=cls.id),
    ])
    convo = DirectConversation(school_id=world.school.id, teacher_user_id=teacher.id, parent_user_id=world.parent.id)
    db.add(convo)
    db.commit()

    class P:
        pass

    p = P()
    p.cls, p.teacher, p.convo = cls, teacher, convo
    return p


def _client(user_id, school_id, role):
    from app.core.security import create_access_token
    from app.main import app

    c = TestClient(app)
    c.headers["Authorization"] = "Bearer " + create_access_token(user_id, school_id, role)
    return c


@pytest.fixture()
def clients(world, people):
    from app.core.rate_limit import limiter

    limiter.reset()
    yield (
        _client(world.parent.id, world.school.id, "PARENT"),
        _client(people.teacher.id, world.school.id, "TEACHER"),
        _client(world.bursar.id, world.school.id, "BURSAR"),
    )
    limiter.reset()


def _poll(client, url, tag=None):
    return client.get(url, headers={"If-None-Match": tag} if tag else {})


# --------------------------------------------------------------------------------------------------------------------
# The helper
# --------------------------------------------------------------------------------------------------------------------


def test_etags_are_quoted_stable_and_sensitive_to_every_part():
    a = make_etag("dm", "u1", 3)
    assert a.startswith('"') and a.endswith('"')
    assert a == make_etag("dm", "u1", 3)
    assert a != make_etag("dm", "u2", 3) != make_etag("dm", "u1", 4)


def test_if_none_match_accepts_lists_and_the_wildcard():
    from starlette.requests import Request

    def req(value):
        return Request({"type": "http", "headers": [(b"if-none-match", value.encode())]})

    tag = make_etag("x")
    assert matches(req(tag), tag)
    assert matches(req(f'"other", {tag}'), tag)
    assert matches(req("*"), tag)
    assert not matches(req('"other"'), tag)
    assert not matches(Request({"type": "http", "headers": []}), tag)


# --------------------------------------------------------------------------------------------------------------------
# Private chats
# --------------------------------------------------------------------------------------------------------------------


def test_an_unchanged_private_thread_answers_304_with_no_body(clients, people):
    parent, teacher, _ = clients
    url = f"/api/direct/conversations/{people.convo.id}/messages"
    assert teacher.post(url, json={"body": "Hello"}).status_code == 201

    first = _poll(parent, url)
    assert first.status_code == 200 and len(first.json()) == 1
    tag = first.headers["etag"]
    again = _poll(parent, url, tag)
    assert again.status_code == 304
    assert again.content == b""
    assert again.headers["etag"] == tag


def test_everything_the_reader_would_see_changes_the_private_etag(db, clients, people):
    from sqlalchemy import func, update

    from app.models.direct_message import DirectMessage

    parent, teacher, _ = clients
    url = f"/api/direct/conversations/{people.convo.id}/messages"
    sent = teacher.post(url, json={"body": "Fees are due Friday"}).json()
    # It reached the parent's phone (what the notification poll records) but was not opened yet: one grey tick more.
    db.execute(update(DirectMessage).where(DirectMessage.id == sent["id"]).values(delivered_at=func.clock_timestamp()))
    db.commit()
    first = _poll(teacher, url)
    assert first.json()[0]["status"] == "delivered"
    tag = first.headers["etag"]
    assert _poll(teacher, url, tag).status_code == 304

    # The parent opens the chat: only read_at changes, and the teacher's tick must still turn blue.
    _poll(parent, url)
    after_read = _poll(teacher, url, tag)
    assert after_read.status_code == 200
    assert after_read.json()[0]["status"] == "read"
    tag = after_read.headers["etag"]

    # A reply arrives.
    parent.post(url, json={"body": "Thanks"})
    after_reply = _poll(teacher, url, tag)
    assert after_reply.status_code == 200 and len(after_reply.json()) == 2
    tag = after_reply.headers["etag"]

    # A message is deleted.
    assert teacher.delete(f"{url}/{sent['id']}").status_code == 204
    after_delete = _poll(teacher, url, tag)
    assert after_delete.status_code == 200
    assert after_delete.json()[0]["deleted"] is True


def test_one_persons_etag_never_answers_for_the_other(clients, people):
    parent, teacher, _ = clients
    url = f"/api/direct/conversations/{people.convo.id}/messages"
    teacher.post(url, json={"body": "Hello"})
    _poll(parent, url)
    teacher_tag = _poll(teacher, url).headers["etag"]
    assert _poll(parent, url, teacher_tag).status_code == 200


# --------------------------------------------------------------------------------------------------------------------
# Class groups
# --------------------------------------------------------------------------------------------------------------------


def test_an_unchanged_group_thread_answers_304_and_a_new_message_does_not(clients, people):
    parent, _, bursar = clients
    url = f"/api/class-groups/{people.cls.id}/messages"
    assert bursar.post(url, json={"body": "Sports day on Monday"}).status_code == 201

    first = _poll(parent, url)
    assert first.status_code == 200 and len(first.json()) == 1
    tag = first.headers["etag"]
    assert _poll(parent, url, tag).status_code == 304

    bursar.post(url, json={"body": "Bring a packed lunch"})
    changed = _poll(parent, url, tag)
    assert changed.status_code == 200 and len(changed.json()) == 2


def test_the_sender_sees_their_tick_change_when_the_group_reads_it(clients, people):
    parent, teacher, bursar = clients
    url = f"/api/class-groups/{people.cls.id}/messages"
    bursar.post(url, json={"body": "Reminder"})
    tag = _poll(bursar, url).headers["etag"]
    _poll(parent, url)
    _poll(teacher, url)
    after = _poll(bursar, url, tag)
    assert after.status_code == 200
    assert after.json()[0]["status"] == "read"


def test_polling_a_group_with_nothing_new_does_not_rewrite_the_read_marker(db, clients, people, world):
    from app.models.class_group_read_state import ClassGroupReadState

    parent, _, bursar = clients
    url = f"/api/class-groups/{people.cls.id}/messages"
    bursar.post(url, json={"body": "Hello"})

    def marker():
        db.expire_all()
        return db.execute(
            select(ClassGroupReadState.last_read_at).where(
                ClassGroupReadState.user_id == world.parent.id, ClassGroupReadState.class_id == people.cls.id
            )
        ).scalar_one()

    _poll(parent, url)
    first = marker()
    _poll(parent, url)
    _poll(parent, url)
    assert marker() == first  # nothing new: no write

    bursar.post(url, json={"body": "Something new"})
    _poll(parent, url)
    assert marker() > first  # something new: the marker moves past it


def test_unread_counts_still_clear_after_reading(clients, people):
    parent, _, bursar = clients
    url = f"/api/class-groups/{people.cls.id}/messages"
    bursar.post(url, json={"body": "One"})
    _poll(parent, url)
    groups = parent.get("/api/class-groups").json()
    assert [g["unread_count"] for g in groups if g["class_id"] == people.cls.id] == [0]


# --------------------------------------------------------------------------------------------------------------------
# The browser side of it
# --------------------------------------------------------------------------------------------------------------------


def test_cors_lets_the_frontend_send_if_none_match_and_read_the_etag(clients, people):
    parent, teacher, _ = clients
    origin = settings.cors_origin_list[0]
    pre = parent.options(
        f"/api/direct/conversations/{people.convo.id}/messages",
        headers={"Origin": origin, "Access-Control-Request-Method": "GET",
                 "Access-Control-Request-Headers": "authorization, if-none-match"},
    )
    assert pre.status_code == 200
    assert "if-none-match" in pre.headers["access-control-allow-headers"].lower()

    url = f"/api/direct/conversations/{people.convo.id}/messages"
    teacher.post(url, json={"body": "Hello"})
    res = parent.get(url, headers={"Origin": origin})
    assert "etag" in res.headers["access-control-expose-headers"].lower()
