"""The refresh token as an HttpOnly cookie (docs/design-cookie-sessions.md).

Why: a token in localStorage can be read by any script that runs on the page (an XSS bug, a compromised npm package)
and replayed for up to 90 days. In an HttpOnly cookie, page scripts cannot read it at all.

How the pieces fit:
- The frontend sends every /api/auth/* request to its OWN origin, and Vercel forwards it to this API (frontend/
  vercel.json). To the browser the cookie is therefore first-party, so SameSite=Strict works and no CORS is involved.
- `X-Requested-With: ledgr` marks the current frontend. It gets the refresh token only as this cookie. A request
  without it (a tab still running the previous frontend) keeps the old body-token flow for one release.
- The cookie is accepted only together with that header and an Origin listed in CORS_ORIGINS. A form or image on
  another site can do neither, so it can't make a visitor's browser refresh or sign out (CSRF), and SameSite=Strict
  stops the cookie being sent cross-site in the first place.
- Path=/api/auth: the browser sends the cookie to the sign-in endpoints only, never with ordinary API calls.
"""

from fastapi import HTTPException, Request, Response

from app.core.config import settings

COOKIE_NAME = "ledgr_rt"
COOKIE_PATH = "/api/auth"
CLIENT_HEADER = "X-Requested-With"
CLIENT_VALUE = "ledgr"


def wants_cookie(request: Request) -> bool:
    """True when the caller is the current frontend, which keeps its refresh token in the cookie."""
    return request.headers.get(CLIENT_HEADER, "").strip().lower() == CLIENT_VALUE


def _secure() -> bool:
    # Browsers refuse Secure cookies over plain http, which is what local development uses.
    return settings.is_production_like


def set_refresh_cookie(response: Response, raw_token: str) -> None:
    response.set_cookie(
        COOKIE_NAME,
        raw_token,
        # Re-set on every refresh, so this slides forward like the token's own idle lifetime. The 90-day absolute
        # cap is enforced server-side (services/refresh_token_service.py) whatever the cookie says.
        max_age=settings.refresh_expires_days * 86400,
        path=COOKIE_PATH,
        httponly=True,
        secure=_secure(),
        samesite="strict",
    )


def clear_refresh_cookie(response: Response) -> None:
    response.delete_cookie(COOKIE_NAME, path=COOKIE_PATH, httponly=True, secure=_secure(), samesite="strict")


def cookie_token(request: Request) -> str | None:
    """The refresh token from the cookie, or None if there is none. Raises 403 when a cookie is offered without the
    proof that the current frontend on a trusted site sent the request. The token is not touched in that case."""
    raw = request.cookies.get(COOKIE_NAME)
    if not raw:
        return None
    origin = (request.headers.get("origin") or "").rstrip("/")
    if not wants_cookie(request) or origin not in settings.cors_origin_list:
        raise HTTPException(403, "This request can't use the sign-in cookie.")
    return raw
