"""Chat files must never be "saved" somewhere that loses them.

Production ran for a while with no Supabase Storage configured, so uploads went to the server's own disk, which
Render's free plan wipes at every deploy and spin-down: the upload looked fine and the file was gone later. Outside
development an upload is now refused unless there is durable storage, and a file that is already gone says so
(404, "no longer available") instead of failing in a way that invites endless retries.
"""

import io
import logging
import uuid

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.config import Settings, settings
from app.services import storage_service
from tests.conftest import needs_db

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
BASE = dict(database_url="postgresql://u:p@db.example.com/x", jwt_secret="s" * 40)


@pytest.fixture()
def no_storage(monkeypatch):
    """A server that is not a developer's machine, with no Supabase Storage and no persistent disk declared."""
    monkeypatch.setattr(settings, "environment", "staging")
    monkeypatch.setattr(settings, "supabase_url", None)
    monkeypatch.setattr(settings, "supabase_service_key", None)
    monkeypatch.setattr(settings, "uploads_persistent_disk", False)


@pytest.fixture()
def local_storage(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "environment", "development")
    monkeypatch.delenv("RENDER", raising=False)
    monkeypatch.setattr(settings, "supabase_url", None)
    monkeypatch.setattr(settings, "supabase_service_key", None)
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    return tmp_path


@pytest.fixture()
def supabase_storage(monkeypatch):
    monkeypatch.setattr(settings, "supabase_url", "https://example.supabase.co")
    monkeypatch.setattr(settings, "supabase_service_key", "sb_secret_test")


# --------------------------------------------------------------------------------------------------------------------
# Which backend
# --------------------------------------------------------------------------------------------------------------------


def test_the_storage_backend_follows_the_configuration(monkeypatch):
    monkeypatch.delenv("RENDER", raising=False)
    assert Settings(**BASE).file_storage_backend == "local"  # a developer's machine
    assert Settings(**BASE, environment="staging").file_storage_backend == "none"
    assert Settings(**BASE, environment="staging", uploads_persistent_disk=True).file_storage_backend == "local"
    assert Settings(**BASE, environment="staging", supabase_url="https://x.supabase.co", supabase_service_key="k").file_storage_backend == "supabase"
    # Half a Supabase configuration is not a Supabase configuration.
    assert Settings(**BASE, environment="staging", supabase_url="https://x.supabase.co").file_storage_backend == "none"
    monkeypatch.setenv("RENDER", "true")
    assert Settings(**BASE).file_storage_backend == "none"  # on Render even without ENVIRONMENT set


def test_a_server_without_durable_storage_logs_an_error_at_boot(monkeypatch, caplog):
    monkeypatch.delenv("RENDER", raising=False)
    with caplog.at_level(logging.WARNING):
        Settings(**BASE, environment="staging")
    assert "no durable file storage" in caplog.text

    caplog.clear()
    with caplog.at_level(logging.WARNING):
        Settings(**BASE, environment="staging", supabase_url="https://x.supabase.co", supabase_service_key="k")
        Settings(**BASE)  # a developer's machine
    assert "FILES:" not in caplog.text

    with caplog.at_level(logging.WARNING):
        Settings(**BASE, supabase_service_key="k")
    assert "only one of SUPABASE_URL and SUPABASE_SERVICE_KEY" in caplog.text


# --------------------------------------------------------------------------------------------------------------------
# Refusing uploads
# --------------------------------------------------------------------------------------------------------------------


def test_uploads_are_refused_with_a_clear_message_when_there_is_nowhere_durable(no_storage, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    with pytest.raises(HTTPException) as exc:
        storage_service.validate_upload("photo.png", PNG)
    assert exc.value.status_code == 503
    assert exc.value.detail == storage_service.STORAGE_OFF_MESSAGE

    upload = storage_service.ValidatedUpload(filename="photo.png", mime="image/png", size=len(PNG), content=PNG)
    for call in (lambda: storage_service.store_file("s", "c", upload), lambda: storage_service.put_object("dm/x.enc", PNG)):
        with pytest.raises(HTTPException) as exc:
            call()
        assert exc.value.status_code == 503
    assert list(tmp_path.iterdir()) == []  # nothing was written to the disk that would have lost it


def test_a_declared_persistent_disk_is_used(no_storage, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "uploads_persistent_disk", True)
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    upload = storage_service.validate_upload("photo.png", PNG)
    key = storage_service.store_file("s", "c", upload)
    assert (tmp_path / key).read_bytes() == PNG


# --------------------------------------------------------------------------------------------------------------------
# Files that are already gone
# --------------------------------------------------------------------------------------------------------------------


def test_a_missing_local_file_is_reported_as_gone(local_storage):
    for call in (
        lambda: storage_service.get_object("dm/s/c/missing.enc"),
        lambda: storage_service.signed_download_url("s/c/missing.png", "missing.png", "image/png"),
    ):
        with pytest.raises(HTTPException) as exc:
            call()
        assert (exc.value.status_code, exc.value.detail) == (404, storage_service.GONE_MESSAGE)


def test_a_present_local_file_still_gets_a_link(local_storage):
    key = storage_service.store_file("s", "c", storage_service.validate_upload("photo.png", PNG))
    assert storage_service.signed_download_url(key, "photo.png", "image/png").startswith("/api/attachments/download?token=")


def _respond(status, body):
    return httpx.Response(status, text=body, request=httpx.Request("POST", "https://example.supabase.co"))


def test_a_missing_supabase_object_is_reported_as_gone(supabase_storage, monkeypatch):
    not_found = '{"statusCode":"404","error":"not_found","message":"Object not found"}'
    monkeypatch.setattr(storage_service.httpx, "post", lambda *a, **k: _respond(400, not_found))
    monkeypatch.setattr(storage_service.httpx, "get", lambda *a, **k: _respond(400, not_found))
    for call in (
        lambda: storage_service.signed_download_url("s/c/x.png", "x.png", "image/png"),
        lambda: storage_service.get_object("dm/s/c/x.enc"),
    ):
        with pytest.raises(HTTPException) as exc:
            call()
        assert (exc.value.status_code, exc.value.detail) == (404, storage_service.GONE_MESSAGE)


def test_a_supabase_outage_is_still_a_503_not_a_gone_file(supabase_storage, monkeypatch):
    monkeypatch.setattr(storage_service.httpx, "post", lambda *a, **k: _respond(500, "upstream error"))
    monkeypatch.setattr(storage_service.httpx, "get", lambda *a, **k: _respond(500, "upstream error"))
    for call in (
        lambda: storage_service.signed_download_url("s/c/x.png", "x.png", "image/png"),
        lambda: storage_service.get_object("dm/s/c/x.enc"),
    ):
        with pytest.raises(HTTPException) as exc:
            call()
        assert exc.value.status_code == 503


# --------------------------------------------------------------------------------------------------------------------
# Through the API
# --------------------------------------------------------------------------------------------------------------------


@pytest.fixture()
def chat(db, world):
    """A parent whose child is in Grade 4, a Grade 4 teacher, and a private conversation between them."""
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
    return convo


@pytest.fixture()
def parent_client(world):
    from app.core.rate_limit import limiter
    from app.core.security import create_access_token
    from app.main import app

    limiter.reset()
    c = TestClient(app)
    c.headers["Authorization"] = "Bearer " + create_access_token(world.parent.id, world.school.id, "PARENT")
    yield c
    limiter.reset()


def _send(client, convo):
    return client.post(
        f"/api/direct/conversations/{convo.id}/messages/upload",
        files={"file": ("photo.png", io.BytesIO(PNG), "image/png")},
        data={"body": "receipt"},
    )


def _direct_count(db):
    from app.models.direct_message import DirectMessage

    db.expire_all()
    return db.execute(select(func.count()).select_from(DirectMessage)).scalar_one()


@needs_db
def test_sending_a_file_without_durable_storage_is_refused_and_leaves_no_message(db, chat, parent_client, no_storage):
    res = _send(parent_client, chat)
    assert res.status_code == 503
    assert res.json()["detail"] == storage_service.STORAGE_OFF_MESSAGE
    assert _direct_count(db) == 0


@needs_db
def test_a_file_that_was_lost_is_reported_as_gone_through_the_api(db, chat, parent_client, local_storage):
    res = _send(parent_client, chat)
    assert res.status_code == 201, res.text
    message_id = res.json()["id"]
    url = f"/api/direct/conversations/{chat.id}/messages/{message_id}/attachment"
    assert parent_client.get(url).content == PNG

    for f in local_storage.rglob("*.enc"):  # what a redeploy on an ephemeral disk does
        f.unlink()
    res = parent_client.get(url)
    assert res.status_code == 404
    assert res.json()["detail"] == storage_service.GONE_MESSAGE


@needs_db
def test_the_status_check_flags_missing_file_storage(db, no_storage, monkeypatch):
    from app.main import app

    monkeypatch.setattr(settings, "monitor_token", "status-token-for-tests")
    monkeypatch.setattr(settings, "run_job_worker", False)
    monkeypatch.setattr(settings, "run_scheduler", False)
    body = TestClient(app).get("/health/status?token=status-token-for-tests").json()
    assert body["checks"]["file_storage"] == "none"
    assert any("file storage" in p for p in body["problems"])

    monkeypatch.setattr(settings, "supabase_url", "https://example.supabase.co")
    monkeypatch.setattr(settings, "supabase_service_key", "sb_secret_test")
    body = TestClient(app).get("/health/status?token=status-token-for-tests").json()
    assert body["checks"]["file_storage"] == "supabase"
    assert not any("file storage" in p for p in body["problems"])
