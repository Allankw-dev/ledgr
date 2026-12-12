"""Accounts for the people who work at a school: inviting them, and switching an account off and on again."""

import logging

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.deps import invalidate_user_state
from app.core.security import create_password_reset_token
from app.models.enums import UserRole
from app.models.school import School, User
from app.services.audit_service import log_audit
from app.services.notification_service import NotificationConfigError, send_email, send_sms
from app.services.subscription_service import lock_school

logger = logging.getLogger(__name__)

STAFF_ROLES = (UserRole.SCHOOL_ADMIN, UserRole.BURSAR, UserRole.TEACHER)
ROLE_NAMES = {UserRole.SCHOOL_ADMIN: "school admin", UserRole.BURSAR: "bursar", UserRole.TEACHER: "teacher"}

PHONE_ONLY_EMAIL_DOMAIN = "phone.ledgr.invalid"  # reserved-invalid TLD: can never receive mail


def display_email(user: User) -> str | None:
    return None if user.email.endswith("@" + PHONE_ONLY_EMAIL_DOMAIN) else user.email


def find_staff(db: Session, school_id: str, user_id: str, roles: tuple[UserRole, ...] = STAFF_ROLES) -> User:
    user = db.execute(
        select(User).where(User.id == user_id, User.school_id == school_id, User.role.in_(roles))
    ).scalar_one_or_none()
    if not user:
        raise HTTPException(404, "Staff account not found")
    return user


def send_invite(db: Session, user: User) -> list[str]:
    """Sends the set-password link by email and/or SMS, whichever the person has. Returns the channels that actually
    went out. The link is never returned to the admin: it only ever goes to the person themselves."""
    if not user.is_active:
        raise HTTPException(409, "This account is switched off. Switch it on before sending a link.")
    token = create_password_reset_token(user.id, user.password_hash)
    link = f"{settings.frontend_url}/reset-password?token={token}"
    school = db.get(School, user.school_id)
    school_name = school.name if school else "your school"
    role = ROLE_NAMES[user.role]
    sent: list[str] = []

    if display_email(user):
        try:
            send_email(
                user.email,
                "You've been added to Ledgr",
                f"Hi {user.full_name},\n\n"
                f"You've been set up with a {role} account on Ledgr for {school_name}. Set your password to get started "
                f"(this link expires in 30 minutes):\n\n{link}\n\n"
                f"If you weren't expecting this, you can ignore this email.",
            )
            sent.append("email")
        except NotificationConfigError:
            logger.warning("Staff invite email not sent: email isn't configured")
        except Exception:  # noqa: BLE001 — a mail outage must not undo account creation
            logger.warning("Staff invite email failed", exc_info=True)

    if user.phone:
        try:
            send_sms(
                user.phone,
                f"Hi {user.full_name}, you've been added to {school_name} on Ledgr. "
                f"Set your password (link valid 30 min): {link}",
            )
            sent.append("sms")
        except NotificationConfigError:
            logger.warning("Staff invite SMS not sent: SMS isn't configured")
        except Exception:  # noqa: BLE001
            logger.warning("Staff invite SMS failed", exc_info=True)
    return sent


def set_active(db: Session, school_id: str, user_id: str, *, active: bool, actor_id: str) -> User:
    """Switches a staff account off or on. Off signs the person out everywhere at once and refuses every way of
    signing in; what they did stays on record under their name."""
    if user_id == actor_id:
        raise HTTPException(409, "You can't switch off your own account. Ask another admin to do it.")
    # Admins take turns, so two of them can't switch each other off at the same moment and leave the school with none.
    lock_school(db, school_id)
    user = find_staff(db, school_id, user_id)
    if user.is_active == active:
        return user

    if not active and user.role == UserRole.SCHOOL_ADMIN:
        others = db.execute(
            select(func.count()).select_from(User).where(
                User.school_id == school_id,
                User.role == UserRole.SCHOOL_ADMIN,
                User.is_active.is_(True),
                User.id != user.id,
            )
        ).scalar_one()
        if not others:
            raise HTTPException(409, "This is the school's only active admin. Add another admin first.")

    user.is_active = active
    if not active:
        # Every access and refresh token carries the version it was issued under, so this ends all their sessions,
        # and they stay ended if the account is switched on again.
        user.token_version = (user.token_version or 0) + 1
    log_audit(
        db,
        school_id=school_id,
        action="STAFF_SWITCHED_ON" if active else "STAFF_SWITCHED_OFF",
        entity_type="User",
        entity_id=user.id,
        user_id=actor_id,
        metadata={"name": user.full_name, "role": user.role.value},
    )
    db.commit()
    invalidate_user_state(user.id)
    db.refresh(user)
    return user
