"""The school's admin and bursar accounts, and switching any staff account (teachers too) off and on.

School admins only: these accounts see every family's fees and can record payments. Teachers are added in
routers/teachers.py, where they are also given their grades.
"""

import secrets

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import CurrentUser, get_school_scope, require_roles
from app.core.emails import email_equals, normalize_email
from app.core.rate_limit import limiter
from app.core.security import hash_password
from app.models.enums import UserRole
from app.models.school import User
from app.schemas.staff import CreateStaffRequest, StaffResponse
from app.services.audit_service import log_audit
from app.services.staff_service import display_email, find_staff, send_invite, set_active

router = APIRouter(prefix="/api/staff", tags=["staff"])

OFFICE_ROLES = (UserRole.SCHOOL_ADMIN, UserRole.BURSAR)


def _response(user: User, invite_channels: list[str] | None = None) -> StaffResponse:
    return StaffResponse(
        id=user.id,
        full_name=user.full_name,
        email=display_email(user),
        role=user.role.value,
        is_active=user.is_active,
        last_login_at=user.last_login_at,
        created_at=user.created_at,
        invite_channels=invite_channels or [],
    )


@router.get("", response_model=list[StaffResponse])
def list_staff(
    school_id: str = Depends(get_school_scope),
    db: Session = Depends(get_db),
    _user: CurrentUser = Depends(require_roles("SCHOOL_ADMIN")),
):
    users = db.execute(
        select(User)
        .where(User.school_id == school_id, User.role.in_(OFFICE_ROLES))
        .order_by(User.is_active.desc(), User.full_name, User.id)
    ).scalars()
    return [_response(u) for u in users]


@router.post("", response_model=StaffResponse, status_code=201)
@limiter.limit("10/minute")
def create_staff(
    request: Request,
    data: CreateStaffRequest,
    school_id: str = Depends(get_school_scope),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_roles("SCHOOL_ADMIN")),
):
    """Adds a bursar or another admin. Nobody types a password here: the account gets an unusable random one and the
    person is emailed a link to set their own."""
    email = normalize_email(data.email)
    if db.execute(select(User.id).where(email_equals(User.email, email))).first():
        raise HTTPException(409, "An account with this email already exists")

    person = User(
        school_id=school_id,
        email=email,
        password_hash=hash_password(secrets.token_urlsafe(32)),
        role=UserRole(data.role),
        full_name=data.full_name,
        is_active=True,
    )
    db.add(person)
    try:
        db.flush()
    except IntegrityError:
        # The check above only sees this school's accounts (row-level security), but an email is unique everywhere.
        db.rollback()
        raise HTTPException(409, "That email address is already registered to another account")
    log_audit(
        db,
        school_id=school_id,
        action="STAFF_ADDED",
        entity_type="User",
        entity_id=person.id,
        user_id=user.user_id,
        metadata={"name": person.full_name, "role": person.role.value},
    )
    db.commit()
    db.refresh(person)
    return _response(person, send_invite(db, person))


@router.post("/{user_id}/resend-invite", response_model=StaffResponse)
@limiter.limit("10/hour")
def resend_staff_invite(
    request: Request,
    user_id: str,
    school_id: str = Depends(get_school_scope),
    db: Session = Depends(get_db),
    _user: CurrentUser = Depends(require_roles("SCHOOL_ADMIN")),
):
    """Sends the set-password link again, for when the first one expired."""
    person = find_staff(db, school_id, user_id, OFFICE_ROLES)
    return _response(person, send_invite(db, person))


@router.post("/{user_id}/switch-off", response_model=StaffResponse)
@limiter.limit("30/minute")
def switch_off_staff(
    request: Request,
    user_id: str,
    school_id: str = Depends(get_school_scope),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_roles("SCHOOL_ADMIN")),
):
    return _response(set_active(db, school_id, user_id, active=False, actor_id=user.user_id))


@router.post("/{user_id}/switch-on", response_model=StaffResponse)
@limiter.limit("30/minute")
def switch_on_staff(
    request: Request,
    user_id: str,
    school_id: str = Depends(get_school_scope),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_roles("SCHOOL_ADMIN")),
):
    return _response(set_active(db, school_id, user_id, active=True, actor_id=user.user_id))
