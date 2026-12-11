from typing import Union
from datetime import datetime, timezone
import logging
import secrets
import time

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import func, or_
from sqlalchemy.orm import Session
from google.oauth2 import id_token as google_id_token
from google.auth.transport import requests as google_requests

from app.core.config import settings
from app.core.database import get_system_db
from app.core.deps import invalidate_user_state
from app.core.emails import email_equals, normalize_email
from app.core.legal import GUARDIAN_REQUIRED_MESSAGE, TERMS_REQUIRED_MESSAGE, TERMS_VERSION
from app.core.phone import normalize_phone, phone_key
from app.core.security import (
    hash_password,
    verify_password,
    create_access_token,
    create_2fa_challenge_token,
    decode_2fa_challenge_token,
    create_password_reset_token,
    decode_password_reset_token,
    create_email_change_token,
    decode_email_change_token,
    decode_token,
    password_needs_rehash,
    JWTError,
    _email_fingerprint,
)
from app.core.totp import diagnose_failed_code, generate_totp_secret, get_provisioning_uri, verify_totp_code
from app.core import background, login_throttle, session_cookie
from app.core.jobs import enqueue
from app.core.rate_limit import limiter
from app.core.deps import get_current_user, require_roles, CurrentUser
from app.services.job_handlers import deliver_password_reset
from app.services.notification_service import send_email, NotificationConfigError
from app.services.audit_service import log_audit
from app.services.refresh_token_service import (
    issue_refresh_token,
    rotate_refresh_token,
    revoke_token_family,
    revoke_all_for_user,
)
from app.schemas.auth import (
    RegisterSchoolRequest,
    LoginRequest,
    GoogleAuthRequest,
    TokenResponse,
    TwoFactorRequiredResponse,
    TwoFactorSetupResponse,
    TwoFactorEnableRequest,
    TwoFactorDisableRequest,
    TwoFactorVerifyLoginRequest,
    ForgotPasswordRequest,
    ResetPasswordRequest,
    ForgotPasswordResponse,
    RefreshRequest,
    EmailChangeRequest,
    EmailChangeConfirmRequest,
)
from app.models.school import School, User
from app.models.student import GuardianInvite
from app.models.enums import UserRole

from app.schemas.guardian_request import RegisterParentRequest
from app.models.school import School, User
from app.models.enums import UserRole

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _require_parent_consent(accept_terms: bool, confirm_guardian: bool) -> None:
    """A parent account is only created after both boxes were ticked. Checked on the server, so skipping the
    form (or an old client) can't create an account without the person agreeing."""
    if not accept_terms:
        raise HTTPException(400, TERMS_REQUIRED_MESSAGE)
    if not confirm_guardian:
        raise HTTPException(400, GUARDIAN_REQUIRED_MESSAGE)


@router.get("/setup-status")
@limiter.limit("60/minute")
def get_setup_status(request: Request, db: Session = Depends(get_system_db)):
    """
    Public, unauthenticated — lets the frontend check whether this Ledgr
    instance has been through first-run setup yet, before even showing the
    registration form. Reveals nothing sensitive (not the school's name,
    just whether setup has happened), so it's safe to leave unauthenticated.
    """
    is_set_up = db.query(School).first() is not None
    return {"is_set_up": is_set_up}


def _resolve_parent_school_id(db: Session, email: str, phone_key_value: str | None = None) -> str:
    """Which school a self-registering parent belongs to. Used by BOTH register-parent and Google sign-in,
    so the two can never disagree.

    In order:
      1. A GuardianInvite matching this phone number OR this email (a bursar already entered this parent's
         details via "Add student" or "Link parent"): the school itself told us this contact is theirs.
      2. No invite, but only one school exists in this deployment: use it.
      3. Otherwise refuse to guess. Silently grabbing the first school attached parents to the wrong one
         the moment a second school existed.
    """
    match_filters = [func.lower(GuardianInvite.email) == normalize_email(email)]
    if phone_key_value:
        match_filters.append(func.ledgr_phone_key(GuardianInvite.phone) == phone_key_value)

    invite_school_ids = [
        row[0] for row in db.query(GuardianInvite.school_id).filter(or_(*match_filters)).distinct().all()
    ]

    if len(invite_school_ids) == 1:
        return invite_school_ids[0]
    if len(invite_school_ids) > 1:
        raise HTTPException(
            409,
            "This phone number or email is expected by more than one school. Contact the school office to "
            "confirm which one you should sign up with.",
        )

    schools = db.query(School.id).limit(2).all()
    if len(schools) == 1:
        return schools[0][0]
    if len(schools) == 0:
        raise HTTPException(503, "This school hasn't been set up yet. Contact the school office.")
    raise HTTPException(
        409,
        "We couldn't tell which school you belong to. Ask the school office to add you as your child's "
        "parent first (they'll just need your phone number or email), then sign up again with the same one.",
    )


@router.post("/register-parent", response_model=TokenResponse, status_code=201)
@limiter.limit("30/minute")  # per IP; many parents sign up from the school's wifi on enrolment day
def register_parent(
    request: Request, response: Response, data: RegisterParentRequest, db: Session = Depends(get_system_db)
):
    """
    Public self-signup for a parent. Deliberately creates ONLY the account
    here, with no student link yet. Linking is a separate, explicit step
    (POST /api/students/{id}/request-link) once they type in their child's
    admission number. Which school they belong to is decided by
    _resolve_parent_school_id.
    """
    _require_parent_consent(data.accept_terms, data.confirm_guardian)
    normalized_phone = normalize_phone(data.phone)
    if not normalized_phone:
        raise HTTPException(400, "Enter a valid phone number")

    key = phone_key(normalized_phone)
    school_id = _resolve_parent_school_id(db, data.email, key)

    existing = db.query(User).filter(email_equals(User.email, data.email)).first()
    if existing:
        raise HTTPException(409, "An account with this email already exists")

    parent = User(
        school_id=school_id,
        email=normalize_email(data.email),
        phone=normalized_phone,
        password_hash=hash_password(data.password),
        role=UserRole.PARENT,
        full_name=data.full_name,
        terms_accepted_at=datetime.now(timezone.utc),
        terms_version=TERMS_VERSION,
    )
    db.add(parent)
    db.commit()
    db.refresh(parent)

    return _build_token_response(db, parent, request=request, response=response)


def _find_user_by_identifier(db: Session, identifier: str) -> User | None:
    """Used by password RESET. An email address, or — for teachers only — a
    phone number. Phone-number reset is deliberately limited to teachers: their
    numbers are entered (and so known to be right) by the school admin, whereas
    a parent's number is self-entered and unverified — a typo'd number would
    otherwise let a stranger who owns it request a reset link for that account."""
    identifier = identifier.strip()
    if "@" in identifier:
        return db.query(User).filter(email_equals(User.email, identifier)).first()
    phone = normalize_phone(identifier)
    if not phone:
        return None
    return db.query(User).filter(User.phone == phone, User.role == UserRole.TEACHER).first()


_MAX_PHONE_CANDIDATES = 5
_dummy_hash: str | None = None


def _burn_password_check(password: str) -> None:
    """Spend the same time a real password check would when there's no such
    account, so response time doesn't reveal which emails/numbers are registered."""
    global _dummy_hash
    if _dummy_hash is None:
        _dummy_hash = hash_password("not-a-real-password")
    verify_password(password, _dummy_hash)


def _authenticate(db: Session, identifier: str, password: str) -> User | None:
    """Email OR phone number + password, for every role.

    A phone number can legitimately be on more than one account (two parents
    sharing a phone, a parent who is also a teacher, ...), so a phone sign-in
    checks the password against each active account with that number and
    succeeds only if exactly ONE matches. That keeps the failure message
    identical for "no such number", "wrong password" and "ambiguous".
    """
    identifier = identifier.strip()
    if "@" in identifier:
        candidates = [u for u in [db.query(User).filter(email_equals(User.email, identifier)).first()] if u]
    else:
        key = phone_key(identifier)
        candidates = (
            db.query(User)
            .filter(func.ledgr_phone_key(User.phone) == key, User.is_active.is_(True))
            .order_by(User.created_at)
            .limit(_MAX_PHONE_CANDIDATES)
            .all()
            if key
            else []
        )

    # Read what the check needs, then end the transaction so the database connection goes back to the pool
    # BEFORE bcrypt runs. bcrypt is deliberately slow (about 0.4 s of CPU, seconds on a busy server); holding a
    # connection through it let a burst of sign-ins take every connection, and then every other request failed
    # with 503 (loadtest/README.md). The User objects reload on their next use.
    checks = [(u, u.password_hash, u.is_active) for u in candidates]
    db.rollback()

    if not checks:
        _burn_password_check(password)
        return None
    # verify_password runs for EVERY candidate, active or not, so a deactivated account takes as long to
    # refuse as any other and can't be told apart by timing.
    matches = [u for u, password_hash, is_active in checks if verify_password(password, password_hash) and is_active]
    if len(matches) != 1:
        return None
    user = matches[0]
    _upgrade_hash_if_outdated(db, user, password)
    return user


def _upgrade_hash_if_outdated(db: Session, user: User, password: str) -> None:
    """The one moment we hold the real password is a successful sign-in, so that's when an older/weaker hash
    (lower bcrypt cost, retired scheme) is quietly replaced. Never lets a failure here block the login."""
    if not password_needs_rehash(user.password_hash):
        return
    try:
        user.password_hash = hash_password(password)
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()


def _audit_failed_login(db: Session, identifier: str, request: Request) -> None:
    """Records a failed sign-in against a real STAFF account (bursar, school
    admin, teacher) so repeated guessing shows up in the audit log. Parent
    accounts and unknown identifiers aren't logged — there's no school to
    file the entry under for the latter, and parent typos would just be
    noise. Never raises: auditing must not change what the user sees."""
    try:
        identifier = identifier.strip()
        if "@" in identifier:
            user = db.query(User).filter(email_equals(User.email, identifier)).first()
        else:
            key = phone_key(identifier)
            users = (
                db.query(User).filter(func.ledgr_phone_key(User.phone) == key, User.role != UserRole.PARENT).limit(2).all()
                if key
                else []
            )
            user = users[0] if len(users) == 1 else None
        if not user or user.role == UserRole.PARENT or not user.school_id:
            return
        log_audit(
            db,
            school_id=user.school_id,
            action="LOGIN_FAILED",
            entity_type="User",
            entity_id=user.id,
            user_id=user.id,
            metadata={"role": user.role.value, "ip": request.client.host if request.client else None},
        )
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.warning("Could not record failed-login audit entry", exc_info=True)


def _token_response(
    user: User, refresh_token: str, school_name: str | None = None, *, request: Request, response: Response
) -> TokenResponse:
    """The current frontend (X-Requested-With: ledgr) gets the refresh token ONLY as an HttpOnly cookie, never in the
    body, so no page script can read it (core/session_cookie.py). A tab still on the previous frontend sends no such
    header and keeps the old body token for one release, so the deploy signs nobody out."""
    token = create_access_token(user.id, user.school_id, user.role.value, user.token_version or 0)
    body_refresh_token: str | None = refresh_token
    if session_cookie.wants_cookie(request):
        session_cookie.set_refresh_cookie(response, refresh_token)
        body_refresh_token = None
    return TokenResponse(
        token=token,
        refresh_token=body_refresh_token,
        user={
            "id": user.id,
            "email": user.email,
            "full_name": user.full_name,
            "role": user.role.value,
            "school_id": user.school_id,
        },
        school={"id": user.school_id, "name": school_name} if school_name else None,
    )


def _build_token_response(
    db: Session, user: User, school_name: str | None = None, *, request: Request, response: Response
) -> TokenResponse:
    """A fresh sign-in: short-lived access token + a new refresh-token family."""
    return _token_response(user, issue_refresh_token(db, user), school_name, request=request, response=response)


@router.post("/register-school", response_model=TokenResponse, status_code=201)
@limiter.limit("5/minute")
def register_school(
    request: Request, response: Response, data: RegisterSchoolRequest, db: Session = Depends(get_system_db)
):
    """
    First-run setup: creates the very first school and its SCHOOL_ADMIN. This public endpoint refuses once
    any school exists, from anyone, so a stranger can never open a second school on a live system.

    Every further school is created by the platform operator (a SUPER_ADMIN) through
    POST /api/platform/schools.
    """
    if db.query(School).first() is not None:
        raise HTTPException(
            403,
            "This Ledgr instance is already set up for a school. If you need a bursar or "
            "admin account, ask your school's existing administrator to create one for you.",
        )

    if not data.accept_terms:
        raise HTTPException(400, TERMS_REQUIRED_MESSAGE)

    existing = db.query(User).filter(email_equals(User.email, data.admin_email)).first()
    if existing:
        raise HTTPException(409, "An account with this email already exists")

    school = School(
        name=data.school_name,
        country=data.country.upper(),
        currency=data.currency.upper(),
        contact_email=normalize_email(data.admin_email),
        # The first school on a deployment uses the server-wide M-Pesa settings, as a single-school install always has.
        # Schools the platform operator adds later start with online M-Pesa OFF until their own paybill is set up.
        mpesa_mode="GLOBAL",
    )
    db.add(school)
    db.flush()

    admin = User(
        school_id=school.id,
        email=normalize_email(data.admin_email),
        password_hash=hash_password(data.admin_password),
        role=UserRole.SCHOOL_ADMIN,
        full_name=data.admin_full_name,
        terms_accepted_at=datetime.now(timezone.utc),
        terms_version=TERMS_VERSION,
    )
    db.add(admin)
    db.commit()
    db.refresh(admin)
    db.refresh(school)

    return _build_token_response(db, admin, school.name, request=request, response=response)


def _complete_login(
    user: User, db: Session, request: Request, response: Response
) -> Union[TokenResponse, TwoFactorRequiredResponse]:
    """Shared by password login and Google sign-in — once we know WHO the
    user is and that they're allowed in, the rest (2FA gate, last_login_at,
    issuing our own JWT) is identical regardless of how they proved it."""
    if user.totp_enabled:
        return TwoFactorRequiredResponse(challenge_token=create_2fa_challenge_token(user.id))

    user.last_login_at = datetime.now(timezone.utc)
    db.commit()
    return _build_token_response(db, user, request=request, response=response)


@router.post("/login", response_model=Union[TokenResponse, TwoFactorRequiredResponse])
@limiter.limit("60/minute")  # per IP: generous on purpose — a school's wifi or a mobile carrier puts many real
#                              parents behind one address. The real guard is the per-ACCOUNT throttle below.
def login(request: Request, response: Response, data: LoginRequest, db: Session = Depends(get_system_db)):
    if login_throttle.is_locked(data.email):
        raise HTTPException(429, "Too many failed attempts on this account. Wait 15 minutes, or use \"Forgot password\".")
    user = _authenticate(db, data.email, data.password)
    if not user:
        login_throttle.record_failure(data.email)
        _audit_failed_login(db, data.email, request)
        raise HTTPException(401, "Invalid email/phone or password")

    login_throttle.clear(data.email)
    return _complete_login(user, db, request, response)


@router.post("/google", response_model=Union[TokenResponse, TwoFactorRequiredResponse])
@limiter.limit("60/minute")
def google_auth(request: Request, response: Response, data: GoogleAuthRequest, db: Session = Depends(get_system_db)):
    """Verifies the ID token Google's Sign In button hands back to the
    frontend, then either logs in a matching existing account or — for a
    brand-new email — self-registers a PARENT the same way register-parent
    does. Staff accounts (BURSAR/SCHOOL_ADMIN) are never auto-created here;
    Google can only ever be a login method for those, not a signup path,
    same reasoning as why there's no public staff-signup endpoint at all."""
    if not settings.google_client_id:
        raise HTTPException(503, "Google sign-in isn't configured for this school yet.")

    try:
        idinfo = google_id_token.verify_oauth2_token(
            data.credential, google_requests.Request(), audience=settings.google_client_id
        )
    except ValueError:
        raise HTTPException(401, "Could not verify that Google sign-in. Please try again.")

    if not idinfo.get("email_verified"):
        raise HTTPException(401, "Your Google account's email isn't verified. Please use a verified Google account.")

    email = normalize_email(idinfo["email"])
    user = db.query(User).filter(email_equals(User.email, email)).first()

    if user:
        if not user.is_active:
            raise HTTPException(401, "This account has been deactivated. Contact your school office.")
        return _complete_login(user, db, request, response)

    # No matching account: self-register as a parent, the same way register-parent does. That needs the same two
    # confirmations as the sign-up form (the sign-up tab sends them; the sign-in tab does not).
    _require_parent_consent(data.accept_terms, data.confirm_guardian)

    # Google gives us an email but no phone, so only an invite on that email (or a one-school deployment) can place them.
    school_id = _resolve_parent_school_id(db, email)

    full_name = idinfo.get("name") or email.split("@")[0]
    new_user = User(
        school_id=school_id,
        email=email,
        # Random, never issued to anyone — a Google-only account simply has
        # no working password until/unless the person sets one separately.
        password_hash=hash_password(secrets.token_urlsafe(32)),
        role=UserRole.PARENT,
        full_name=full_name,
        terms_accepted_at=datetime.now(timezone.utc),
        terms_version=TERMS_VERSION,
    )
    db.add(new_user)
    db.commit()
    db.refresh(new_user)

    return _complete_login(new_user, db, request, response)


def _log_failed_2fa(stage: str, user_id: str, secret: str, code: str) -> None:
    """Why was a code refused? Logged for whoever reads the server logs (never sent to the client)."""
    offset = diagnose_failed_code(secret, code)
    if offset is None:
        logger.warning("2FA %s rejected for user %s: code matches no time step within +/-10 min "
                       "(typo, or an authenticator entry for a different secret)", stage, user_id)
    else:
        logger.warning("2FA %s rejected for user %s: code is valid for a time %+d x 30s from now "
                       "— the phone's clock is about %d seconds %s", stage, user_id, offset, abs(offset) * 30,
                       "fast" if offset < 0 else "slow")


@router.post("/2fa/verify-login", response_model=TokenResponse)
@limiter.limit("10/minute")
def verify_login(
    request: Request, response: Response, data: TwoFactorVerifyLoginRequest, db: Session = Depends(get_system_db)
):
    """Second step of login for accounts with 2FA enabled."""
    try:
        user_id = decode_2fa_challenge_token(data.challenge_token)
    except ValueError:
        raise HTTPException(401, "This login attempt has expired. Please sign in again.")

    user = db.get(User, user_id)
    if not user or not user.is_active or not user.totp_secret:
        raise HTTPException(401, "Invalid login attempt")

    if not verify_totp_code(user.totp_secret, data.code):
        _log_failed_2fa("login", user.id, user.totp_secret, data.code)
        raise HTTPException(401, "Incorrect code. Check your authenticator app and try again.")

    user.last_login_at = datetime.now(timezone.utc)
    db.commit()

    return _build_token_response(db, user, request=request, response=response)


@router.post("/2fa/setup", response_model=TwoFactorSetupResponse)
@limiter.limit("10/minute")
def setup_2fa(
    request: Request,
    db: Session = Depends(get_system_db),
    user: CurrentUser = Depends(require_roles("SCHOOL_ADMIN", "BURSAR", "SUPER_ADMIN")),
):
    """
    Generates a new TOTP secret and returns the provisioning URI to render
    as a QR code. Storing the secret here does NOT enable 2FA yet — that
    only happens once /2fa/enable confirms the user can generate a valid
    code, so a half-finished setup can never lock someone out.
    """
    db_user = db.get(User, user.user_id)
    if not db_user:
        raise HTTPException(404, "User not found")

    if db_user.totp_enabled:
        # Overwriting the secret while 2FA is ON would instantly invalidate the
        # authenticator entry the user logs in with — a self-inflicted lockout.
        raise HTTPException(409, "Two-factor sign-in is already on. Turn it off first if you want to set it up again.")

    secret = generate_totp_secret()
    db_user.totp_secret = secret
    db.commit()

    return TwoFactorSetupResponse(
        secret=secret,
        provisioning_uri=get_provisioning_uri(secret, db_user.email),
    )


@router.post("/2fa/enable")
@limiter.limit("10/minute")
def enable_2fa(
    request: Request,
    data: TwoFactorEnableRequest,
    db: Session = Depends(get_system_db),
    user: CurrentUser = Depends(require_roles("SCHOOL_ADMIN", "BURSAR", "SUPER_ADMIN")),
):
    db_user = db.get(User, user.user_id)
    if not db_user or not db_user.totp_secret:
        raise HTTPException(400, "Call /2fa/setup first to generate a secret")

    if not verify_totp_code(db_user.totp_secret, data.code):
        _log_failed_2fa("enable", db_user.id, db_user.totp_secret, data.code)
        raise HTTPException(401, "Incorrect code. Check your authenticator app and try again.")

    db_user.totp_enabled = True
    db.commit()
    return {"enabled": True}


@router.post("/2fa/disable")
@limiter.limit("10/minute")
def disable_2fa(
    request: Request,
    data: TwoFactorDisableRequest,
    db: Session = Depends(get_system_db),
    user: CurrentUser = Depends(require_roles("SCHOOL_ADMIN", "BURSAR", "SUPER_ADMIN")),
):
    db_user = db.get(User, user.user_id)
    if not db_user:
        raise HTTPException(404, "User not found")

    if not verify_password(data.password, db_user.password_hash):
        raise HTTPException(401, "Incorrect password")

    db_user.totp_enabled = False
    db_user.totp_secret = None
    db.commit()
    return {"enabled": False}


@router.get("/2fa/status")
def get_2fa_status(db: Session = Depends(get_system_db), user: CurrentUser = Depends(get_current_user)):
    db_user = db.get(User, user.user_id)
    if not db_user:
        raise HTTPException(404, "User not found")
    return {"enabled": db_user.totp_enabled}


@router.post("/forgot-password", response_model=ForgotPasswordResponse)
@limiter.limit("5/minute")
def forgot_password(request: Request, data: ForgotPasswordRequest, db: Session = Depends(get_system_db)):
    """Always returns the same generic response whether or not the email
    is registered — an attacker enumerating emails shouldn't be able to
    tell the difference. The actual reset link is only ever sent by email,
    never returned in the response body.

    Delivery is queued, never done inside this request: a slow or failing mail provider
    must not make the page hang for seconds and then show a 500 (which also told an
    attacker that the account exists). The job worker retries with backoff."""
    user = _find_user_by_identifier(db, data.email)
    if user and user.is_active:
        channels: list[str] = []
        if not user.email.endswith("@phone.ledgr.invalid"):
            channels.append("email")
        if user.phone and user.role == UserRole.TEACHER and "@" not in data.email.strip():
            # Phone-based reset: only when they asked by phone number.
            channels.append("sms")

        bucket = int(time.time() // 120)  # a double-click or retry inside 2 minutes sends once
        for channel in channels:
            try:
                if user.school_id:
                    enqueue(
                        db,
                        school_id=user.school_id,
                        kind="password_reset",
                        payload={"user_id": user.id, "channel": channel},
                        dedupe_key=f"pwreset:{user.id}:{channel}:{bucket}",
                        urgent=True,
                    )
                else:
                    # Platform-level accounts belong to no school, and a job row needs one.
                    background.submit(deliver_password_reset, user.id, channel)
            except Exception:  # noqa: BLE001 — same response either way; just make it visible in the logs
                logger.exception("Could not queue the password reset (%s)", channel)
                db.rollback()
        try:
            db.commit()
        except Exception:  # noqa: BLE001
            logger.exception("Could not save the queued password reset")
            db.rollback()
    return ForgotPasswordResponse()


@router.post("/reset-password")
@limiter.limit("10/minute")
def reset_password(request: Request, data: ResetPasswordRequest, db: Session = Depends(get_system_db)):
    # We need a user to check the token's password fingerprint against, but
    # the token doesn't tell us who it's for until we decode it — and we
    # can't decode it without a hash to compare. So decode first without
    # verifying the fingerprint match, load that user, then verify.
    try:
        unverified = decode_token(data.token)
    except JWTError:
        raise HTTPException(400, "Invalid or expired reset link")

    user = db.get(User, unverified.get("sub"))
    if not user:
        raise HTTPException(400, "Invalid or expired reset link")

    try:
        decode_password_reset_token(data.token, user.password_hash)
    except ValueError as exc:
        raise HTTPException(400, str(exc))

    user.password_hash = hash_password(data.new_password)
    # Sign the user out of every existing session: any token issued before
    # this reset carries the old version and is rejected by get_current_user.
    user.token_version = (user.token_version or 0) + 1
    revoke_all_for_user(db, user.id)
    db.commit()
    invalidate_user_state(user.id)
    return {"reset": True}


@router.post("/refresh", response_model=TokenResponse)
@limiter.limit("60/minute")
def refresh_session(request: Request, response: Response, data: RefreshRequest, db: Session = Depends(get_system_db)):
    """Swap a refresh token for a new access token + a new refresh token. The
    old refresh token is single-use — see services/refresh_token_service.py.

    The token comes from the body (a tab on the previous frontend, or the current one moving such a token into the
    cookie once) or from the HttpOnly cookie, which needs the frontend's header and a trusted Origin."""
    from_cookie = data.refresh_token is None
    raw = data.refresh_token or session_cookie.cookie_token(request)
    result = rotate_refresh_token(db, raw) if raw else None
    if result is None:
        expired = JSONResponse({"detail": "Your session has expired. Please sign in again."}, status_code=401)
        if from_cookie and raw:
            session_cookie.clear_refresh_cookie(expired)  # a dead cookie would only be sent again and again
        return expired
    user, new_refresh = result
    return _token_response(user, new_refresh, request=request, response=response)


@router.post("/logout")
@limiter.limit("60/minute")
def logout(request: Request, response: Response, data: RefreshRequest, db: Session = Depends(get_system_db)):
    """Ends this device's session for good. Idempotent and always 200 — the
    caller is signing out either way, and it shouldn't learn anything about tokens.
    (Except 403 when the cookie is offered without the frontend's header and a trusted Origin: see refresh.)"""
    raw = data.refresh_token or session_cookie.cookie_token(request)
    if raw:
        revoke_token_family(db, raw)
    session_cookie.clear_refresh_cookie(response)
    return {"ok": True}


# --- Parent changes their own sign-in email ----------------------------------
# Covers "I lost access to the email I signed up with". Two proofs are needed:
# the current password (someone on an unlocked, already-signed-in phone can't
# redirect the account) and a link that only works from the NEW inbox (so a
# typo, or someone else's address, can't be attached to the account).

_PLACEHOLDER_EMAIL_DOMAIN = "@phone.ledgr.invalid"


@router.post("/email-change/request")
@limiter.limit("5/minute")
def request_email_change(
    request: Request,
    data: EmailChangeRequest,
    db: Session = Depends(get_system_db),
    user: CurrentUser = Depends(require_roles("PARENT")),
):
    db_user = db.get(User, user.user_id)
    if not db_user:
        raise HTTPException(404, "User not found")

    if not verify_password(data.password, db_user.password_hash):
        raise HTTPException(401, "Incorrect password")

    new_email = data.new_email.strip()
    if new_email.lower().endswith(_PLACEHOLDER_EMAIL_DOMAIN):
        raise HTTPException(422, "Please enter a real email address.")
    if new_email.lower() == db_user.email.lower():
        raise HTTPException(400, "That's already your email address.")
    taken = db.query(User.id).filter(func.lower(User.email) == new_email.lower(), User.id != db_user.id).first()
    if taken:
        raise HTTPException(409, "That email is already used by another account.")

    token = create_email_change_token(db_user.id, db_user.email, new_email)
    link = f"{settings.frontend_url}/confirm-email?token={token}"
    try:
        send_email(
            new_email,
            "Confirm your new Ledgr email",
            f"Hi {db_user.full_name},\n\n"
            f"Someone asked to use this address as the sign-in email for a Ledgr parent account. "
            f"To confirm it's you, open the link below. It expires in "
            f"{settings.email_change_expires_minutes} minutes and only works once:\n\n{link}\n\n"
            f"If you didn't ask for this, ignore this email — nothing will change.",
        )
    except NotificationConfigError:
        # Unlike forgot-password, this must NOT pretend it worked: the parent is
        # signed in and waiting on a link that will never arrive.
        raise HTTPException(503, "Email isn't set up for this school yet, so we can't send the confirmation link. Contact the school office.")
    except Exception:  # noqa: BLE001 — provider down / refused: say so plainly instead of a bare 500
        logger.exception("Could not send the email-change confirmation")
        raise HTTPException(502, "We couldn't send the confirmation email right now. Please try again in a few minutes.")

    return {"message": f"We sent a confirmation link to {new_email}. It expires in {settings.email_change_expires_minutes} minutes."}


@router.post("/email-change/confirm")
@limiter.limit("10/minute")
def confirm_email_change(request: Request, data: EmailChangeConfirmRequest, db: Session = Depends(get_system_db)):
    """Public on purpose — the link is opened from the new inbox, possibly on
    a different device than the one signed in. The signed token is the proof."""
    try:
        user_id, new_email, current_fp = decode_email_change_token(data.token)
    except ValueError:
        raise HTTPException(400, "This link is invalid or has expired. Request the change again from your profile.")

    db_user = db.get(User, user_id)
    if not db_user or not db_user.is_active or db_user.role != UserRole.PARENT:
        raise HTTPException(400, "This link is invalid or has expired. Request the change again from your profile.")
    if _email_fingerprint(db_user.email) != current_fp:
        raise HTTPException(400, "This link has already been used or is out of date.")
    if db.query(User.id).filter(func.lower(User.email) == new_email.lower(), User.id != db_user.id).first():
        raise HTTPException(409, "That email is already used by another account.")

    old_email = db_user.email
    db_user.email = new_email
    # An email change is a credential change: sign out every existing session
    # (access tokens via token_version, refresh tokens explicitly).
    db_user.token_version = (db_user.token_version or 0) + 1
    revoke_all_for_user(db, db_user.id)
    if db_user.school_id:
        log_audit(
            db,
            school_id=db_user.school_id,
            action="USER_EMAIL_CHANGED",
            entity_type="User",
            entity_id=db_user.id,
            user_id=db_user.id,
            metadata={"old_email": old_email, "new_email": new_email},
        )
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise HTTPException(409, "That email is already used by another account.")
    invalidate_user_state(db_user.id)

    # Tell the old address, if it was a real one, so a hijack doesn't go unnoticed.
    if not old_email.lower().endswith(_PLACEHOLDER_EMAIL_DOMAIN):
        try:
            send_email(
                old_email,
                "Your Ledgr sign-in email was changed",
                f"Hi {db_user.full_name},\n\nThe sign-in email on your Ledgr parent account was changed to {new_email}. "
                f"If this was you, nothing more to do. If it wasn't, contact the school office right away.",
            )
        except Exception:  # best-effort notice; never undo a confirmed change
            logger.warning("Could not send email-change notice to previous address", exc_info=True)

    return {"changed": True, "email": new_email}
