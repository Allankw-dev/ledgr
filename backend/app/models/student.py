from datetime import datetime

from sqlalchemy import String, Boolean, DateTime, ForeignKey, Index, func, Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.school import gen_uuid
from app.models.enums import GuardianLinkStatus


class Term(Base):
    __tablename__ = "terms"
    __table_args__ = (Index("ix_terms_school", "school_id"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=gen_uuid)
    school_id: Mapped[str] = mapped_column(ForeignKey("schools.id"), nullable=False)
    name: Mapped[str] = mapped_column(String, nullable=False)  # e.g. "Term 1 2026"
    start_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SchoolClass(Base):
    __tablename__ = "school_classes"
    __table_args__ = (Index("ix_school_classes_school", "school_id"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=gen_uuid)
    school_id: Mapped[str] = mapped_column(ForeignKey("schools.id"), nullable=False)
    name: Mapped[str] = mapped_column(String, nullable=False)  # e.g. "Grade 4"
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Student(Base):
    __tablename__ = "students"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=gen_uuid)
    school_id: Mapped[str] = mapped_column(ForeignKey("schools.id"), nullable=False, index=True)
    class_id: Mapped[str | None] = mapped_column(ForeignKey("school_classes.id"), nullable=True, index=True)
    admission_number: Mapped[str] = mapped_column(String, nullable=False)
    full_name: Mapped[str] = mapped_column(String, nullable=False)
    date_of_birth: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    school_class: Mapped["SchoolClass | None"] = relationship()


class StudentGuardian(Base):
    """Many-to-many: a student can have multiple guardians (parents),
    and one guardian account can be linked to multiple students (siblings).

    status defaults to APPROVED because links created by a bursar (who is
    already trusted and already looking at the real student record) don't
    need a review step — only links a PARENT creates themselves, by typing
    in an admission number they could have gotten from anywhere, start out
    PENDING and require a bursar to confirm before any real data is shown."""

    __tablename__ = "student_guardians"
    __table_args__ = (
        Index("ix_student_guardians_student_status", "student_id", "status"),
        Index("ix_student_guardians_user_status", "user_id", "status"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=gen_uuid)
    student_id: Mapped[str] = mapped_column(ForeignKey("students.id"), nullable=False)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    relationship_type: Mapped[str] = mapped_column(String, nullable=False)  # "mother", "father", "guardian"
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[GuardianLinkStatus] = mapped_column(
        SAEnum(GuardianLinkStatus), default=GuardianLinkStatus.APPROVED, server_default="APPROVED", nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class GuardianInvite(Base):
    """A parent's expected contact details, captured by a bursar — either
    while adding the student, or later via 'Link parent' — for a parent who
    doesn't have an account yet. No password is ever set here; the bursar
    is only vouching that this phone (and, if given, this email) belongs
    to this student's parent.

    When someone later self-registers (choosing their own password) and
    links to this student using the SAME phone number OR the same email,
    the self-service link is auto-approved instead of sitting in the
    bursar's review queue, and this row is consumed (deleted). If neither
    matches, the normal PENDING review flow applies untouched."""

    __tablename__ = "guardian_invites"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=gen_uuid)
    school_id: Mapped[str] = mapped_column(ForeignKey("schools.id"), nullable=False, index=True)
    student_id: Mapped[str] = mapped_column(ForeignKey("students.id"), nullable=False, index=True)
    # Phone is the field a bursar is always expected to have for a parent
    # (this is an M-Pesa/SMS-first app); email is a nice-to-have. Matching
    # for auto-approval checks BOTH (see students.py/auth.py), so an
    # invite with only a phone still gets found once that parent signs up.
    phone: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    email: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    full_name: Mapped[str] = mapped_column(String, nullable=False)
    relationship_type: Mapped[str] = mapped_column(String, nullable=False)
    is_primary: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
