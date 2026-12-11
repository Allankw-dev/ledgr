"""The refresh token lives in an HttpOnly cookie, out of reach of page scripts (docs/design-cookie-sessions.md).

A browser running the current frontend says so with `X-Requested-With: ledgr`. It then gets the refresh token only as
a cookie, scoped to /api/auth, and never in a response body. The cookie is accepted by /refresh and /logout only with
that header AND an Origin the API trusts, so another site can't make a visitor's browser use it (CSRF).

A tab still running the previous frontend sends no header: it keeps the old body-token flow for one release, so
nobody is signed out by the deploy. The new frontend moves such a token into the cookie once (body + header).
"""

import pytest
from fastapi.testclient import TestClient

from app.core import login_throttle as lt
from app.core import session_cookie as sc
from app.core.config import settings
from app.core.security import hash_password
from app.main import app
from tests.conftest import needs_db

pytestmark = needs_db

SITE = settings.cors_origin_list[0]  # "http://localhost:5173" in the test environment
NEW_CLIENT = {"X-Requested-With": "ledgr", "Origin": SITE}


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


def _login(client, world, headers=None):
    return client.post(
        "/api/auth/login", json={"email": world.parent.email, "password": "Passw0rd!"}, headers=headers or {}
    )


def _set_cookie_header(response) -> str:
    headers = [v for k, v in response.headers.multi_items() if k.lower() == "set-cookie" and sc.COOKIE_NAME in v]
    assert len(headers) == 1, response.headers
    return headers[0]


def test_the_new_client_gets_the_refresh_token_only_as_an_httponly_cookie(client, world):
    r = _login(client, world, NEW_CLIENT)

    assert r.status_code == 200
    assert r.json()["refresh_token"] is None
    assert r.json()["token"]
    cookie = _set_cookie_header(r).lower()
    assert "httponly" in cookie
    assert "samesite=strict" in cookie
    assert "path=/api/auth" in cookie
    assert f"max-age={settings.refresh_expires_days * 86400}" in cookie


def test_an_old_tab_without_the_header_keeps_the_body_token_and_gets_no_cookie(client, world):
    r = _login(client, world)

    assert r.status_code == 200
    assert r.json()["refresh_token"]
    assert sc.COOKIE_NAME not in r.headers.get("set-cookie", "")


def test_the_cookie_is_secure_on_any_production_like_server(client, world, monkeypatch):
    monkeypatch.setattr(settings, "environment", "staging")
    assert "secure" in _set_cookie_header(_login(client, world, NEW_CLIENT)).lower()


def test_refresh_with_the_cookie_rotates_it_and_never_puts_it_in_the_body(client, world):
    _login(client, world, NEW_CLIENT)
    first = client.cookies.get(sc.COOKIE_NAME)

    r = client.post("/api/auth/refresh", json={}, headers=NEW_CLIENT)

    assert r.status_code == 200
    assert r.json()["token"] and r.json()["refresh_token"] is None
    assert client.cookies.get(sc.COOKIE_NAME) not in (None, first)


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": SITE},  # no X-Requested-With: a plain cross-site form or <img> can't add it
        {"X-Requested-With": "ledgr", "Origin": "https://evil.example"},
        {"X-Requested-With": "ledgr"},  # no Origin at all
    ],
    ids=["missing-header", "foreign-origin", "missing-origin"],
)
def test_the_cookie_alone_is_not_enough_to_refresh(client, world, headers):
    _login(client, world, NEW_CLIENT)

    refused = client.post("/api/auth/refresh", json={}, headers=headers)

    assert refused.status_code == 403
    # The refused attempt did not use up the token: the real app can still refresh.
    assert client.post("/api/auth/refresh", json={}, headers=NEW_CLIENT).status_code == 200


def test_a_dead_cookie_is_refused_and_cleared(client, world):
    client.cookies.set(sc.COOKIE_NAME, "x" * 40, path=sc.COOKIE_PATH)

    r = client.post("/api/auth/refresh", json={}, headers=NEW_CLIENT)

    assert r.status_code == 401
    cleared = _set_cookie_header(r).lower()
    assert "max-age=0" in cleared or "expires=thu, 01 jan 1970" in cleared


def test_no_token_anywhere_is_a_plain_401(client, world):
    assert client.post("/api/auth/refresh", json={}, headers=NEW_CLIENT).status_code == 401


def test_the_old_body_flow_is_unchanged_for_a_tab_on_the_previous_frontend(client, world):
    raw = _login(client, world).json()["refresh_token"]

    r = client.post("/api/auth/refresh", json={"refresh_token": raw})

    assert r.status_code == 200
    assert r.json()["refresh_token"] and r.json()["refresh_token"] != raw


def test_the_new_frontend_moves_an_old_body_token_into_the_cookie(client, world):
    raw = _login(client, world).json()["refresh_token"]

    r = client.post("/api/auth/refresh", json={"refresh_token": raw}, headers=NEW_CLIENT)

    assert r.status_code == 200
    assert r.json()["refresh_token"] is None
    assert client.cookies.get(sc.COOKIE_NAME)
    assert client.post("/api/auth/refresh", json={}, headers=NEW_CLIENT).status_code == 200


def test_logout_with_the_cookie_ends_the_session_and_clears_the_cookie(client, world):
    _login(client, world, NEW_CLIENT)
    stolen_copy = client.cookies.get(sc.COOKIE_NAME)

    r = client.post("/api/auth/logout", json={}, headers=NEW_CLIENT)

    assert r.status_code == 200
    assert "max-age=0" in _set_cookie_header(r).lower() or "1970" in _set_cookie_header(r)
    client.cookies.set(sc.COOKIE_NAME, stolen_copy, path=sc.COOKIE_PATH)
    assert client.post("/api/auth/refresh", json={}, headers=NEW_CLIENT).status_code == 401


def test_logout_refuses_to_use_the_cookie_without_the_header(client, world):
    _login(client, world, NEW_CLIENT)

    assert client.post("/api/auth/logout", json={}, headers={"Origin": SITE}).status_code == 403
    assert client.post("/api/auth/refresh", json={}, headers=NEW_CLIENT).status_code == 200
