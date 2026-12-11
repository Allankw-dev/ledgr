"""Sign-in over HTTP: parents sharing an IP, and the per-account lock."""

import pytest
from fastapi.testclient import TestClient

from app.core import login_throttle as lt
from app.core.security import hash_password
from app.main import app
from app.models.enums import UserRole
from app.models.school import User
from tests.conftest import needs_db

pytestmark = needs_db


@pytest.fixture()
def client(db, world, monkeypatch):
    lt._local.clear()
    monkeypatch.setattr(lt, "_redis_client", lambda: None)
    world.parent.password_hash = hash_password("Passw0rd!")
    db.commit()
    from app.core.rate_limit import limiter
    limiter.reset()
    yield TestClient(app)
    lt._local.clear()
    limiter.reset()


def _login(client, email, password="Passw0rd!"):
    return client.post("/api/auth/login", json={"email": email, "password": password})


def test_many_different_parents_on_one_ip_can_all_sign_in(db, world, client):
    emails = []
    for i in range(15):  # 15 real parents, one shared address (school wifi / carrier NAT)
        u = User(school_id=world.school.id, email=f"p{i}@test.example", password_hash=hash_password("Passw0rd!"),
                 role=UserRole.PARENT, full_name=f"P{i}")
        db.add(u)
        emails.append(u.email)
    db.commit()
    codes = [_login(client, e).status_code for e in emails]
    assert codes == [200] * 15  # used to be 10 successes then 5 refusals


def test_guessing_one_account_gets_locked_even_with_the_right_password_afterwards(db, world, client):
    email = world.parent.email
    for _ in range(lt.MAX_FAILURES):
        assert _login(client, email, "wrong").status_code == 401
    locked = _login(client, email, "Passw0rd!")  # even the CORRECT password is refused while locked
    assert locked.status_code == 429 and "Too many failed attempts" in locked.json()["detail"]


def test_locking_one_account_does_not_touch_another(db, world, client):
    other = User(school_id=world.school.id, email="other@test.example", password_hash=hash_password("Passw0rd!"),
                 role=UserRole.PARENT, full_name="Other")
    db.add(other)
    db.commit()
    for _ in range(lt.MAX_FAILURES):
        _login(client, world.parent.email, "wrong")
    assert _login(client, other.email).status_code == 200


def test_a_few_typos_then_the_right_password_works_and_resets(db, world, client):
    for _ in range(lt.MAX_FAILURES - 1):
        _login(client, world.parent.email, "typo")
    assert _login(client, world.parent.email).status_code == 200
    for _ in range(lt.MAX_FAILURES - 1):  # the count started over
        _login(client, world.parent.email, "typo")
    assert _login(client, world.parent.email).status_code == 200


def test_the_password_check_runs_without_holding_a_database_connection(db, world, client, monkeypatch):
    """bcrypt is slow on purpose. Holding a connection through it let a burst of sign-ins take every connection in
    the pool, so every other request failed with 503 (found by the load test, loadtest/README.md)."""
    from app.core.database import system_engine
    from app.routers import auth

    real_verify = auth.verify_password
    held = []

    def watching_verify(plain, hashed):
        held.append(system_engine.pool.checkedout())
        return real_verify(plain, hashed)

    monkeypatch.setattr(auth, "verify_password", watching_verify)
    email = world.parent.email  # read first: touching an expired ORM object makes the test's own session hold one
    db.commit()
    before = system_engine.pool.checkedout()
    assert _login(client, email).status_code == 200
    assert held == [before]


def test_only_one_password_check_runs_at_a_time(monkeypatch):
    """A burst of sign-ins queues among itself instead of splitting the CPU with every other request."""
    import threading
    import time

    from app.core import security

    state = {"now": 0, "most": 0}
    lock = threading.Lock()

    class SlowContext:
        def verify(self, plain, hashed):
            with lock:
                state["now"] += 1
                state["most"] = max(state["most"], state["now"])
            time.sleep(0.05)
            with lock:
                state["now"] -= 1
            return True

    monkeypatch.setattr(security, "pwd_context", SlowContext())
    threads = [threading.Thread(target=security.verify_password, args=("pw", "hash")) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert state["most"] == 1
