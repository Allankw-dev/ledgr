import uuid
from datetime import datetime

from sqlalchemy import String, Boolean, DateTime, ForeignKey, Index, Integer, func, text, Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.enums import UserRole


def gen_uuid() -> str:
    return str(uuid.uuid4())


class School(Base):
    __tablename__ = "schools"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=gen_uuid)
    name: Mapped[str] = mapped_column(String, nullable=False)
    country: Mapped[str] = mapped_column(String(2), nullable=False)  # ISO country code — keeps this global
    currency: Mapped[str] = mapped_column(String(3), default="KES")  # ISO 4217
    timezone: Mapped[str] = mapped_column(String, default="Africa/Nairobi")
    contact_email: Mapped[str] = mapped_column(String, nullable=False)
    contact_phone: Mapped[str | None] = mapped_column(String, nullable=True)
    address: Mapped[str | None] = mapped_column(String, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    auto_reminders_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Subscription (see services/subscription_service.py). `subscription_status` is what the platform
    # operator sets: ACTIVE, TRIAL or SUSPENDED. Whether the school is actually in good standing also depends
    # on the dates, which is worked out there. A school with ACTIVE and no `paid_until` never expires.
    plan: Mapped[str] = mapped_column(String, default="STANDARD", server_default="STANDARD", nullable=False)
    subscription_status: Mapped[str] = mapped_column(String, default="ACTIVE", server_default="ACTIVE", nullable=False)
    trial_ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    paid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    learner_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Where this school's M-Pesa payments go (services/mpesa_accounts.py):
    #   OFF    online M-Pesa is not available (the default: a new school can never pay into someone else's paybill)
    #   GLOBAL the server-wide MPESA_* settings (the original single-paybill setup)
    #   OWN    the school's own paybill, saved in school_mpesa_accounts
    mpesa_mode: Mapped[str] = mapped_column(String, default="OFF", server_default="OFF", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    users: Mapped[list["User"]] = relationship(back_populates="school")


class User(Base):
    __tablename__ = "users"
    # Emails are compared case-insensitively everywhere (core/emails.py); this makes the database refuse a
    # second account that differs only by case, even if two requests race past the application check.
    __table_args__ = (
        Index("ux_users_email_lower", func.lower(text("email")), unique=True),
        Index("ix_users_school_role", "school_id", "role"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=gen_uuid)
    school_id: Mapped[str | None] = mapped_column(ForeignKey("schools.id"), nullable=True)  # null for SUPER_ADMIN
    email: Mapped[str] = mapped_column(String, unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String, nullable=False)
    role: Mapped[UserRole] = mapped_column(SAEnum(UserRole), nullable=False)
    full_name: Mapped[str] = mapped_column(String, nullable=False)
    phone: Mapped[str | None] = mapped_column(String, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Bumped when credentials change (password reset). Every JWT carries the
    # version it was issued under, so bumping this signs the user out everywhere.
    token_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Two-factor authentication (TOTP) — restricted to SCHOOL_ADMIN/BURSAR in
    # the API layer, since those roles handle money and admin actions.
    # totp_secret is only ever set once the user has scanned the QR code;
    # totp_enabled stays False until they've proven they can generate a
    # valid code, so a half-finished setup never locks anyone out.
    totp_secret: Mapped[str | None] = mapped_column(String, nullable=True)
    totp_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    # Consent record. Set when the person ticks the Terms/Privacy box at sign-up (see core/legal.py for the version
    # string). Accounts that pre-date the consent box have NULL here.
    terms_accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    terms_version: Mapped[str | None] = mapped_column(String, nullable=True)
    # Opt-out from optional email (fee reminders, overdue notices, school announcements). Payment receipts and
    # security emails are always sent. Set by the unsubscribe link in each optional email.
    email_opt_out: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    email_opt_out_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Set when the person erased their own account (services/account_deletion.py). The row stays, stripped of
    # personal details, because payments and audit entries point at it.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    school: Mapped["School | None"] = relationship(back_populates="users")
