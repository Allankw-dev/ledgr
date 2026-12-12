from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Request, Response, Query
from sqlalchemy import select, func, or_
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import get_current_user, get_school_scope, require_roles, CurrentUser
from app.core.emails import email_equals
from app.services.subscription_service import enforce_learner_limit, lock_school
from app.core.rate_limit import limiter
from app.core.phone import normalize_phone, phone_key
from app.services.audit_service import log_audit
from app.schemas.student import (
    CreateStudentRequest,
    GuardianDetail,
    StudentDetails,
    StudentResponse,
    UpdateStudentClassRequest,
    UpdateStudentRequest,
)
from app.schemas.pagination import Page, PageMeta
from app.schemas.guardian import LinkGuardianRequest, GuardianResponse
from app.schemas.guardian_request import (
    StudentLookupResult,
    RequestLinkPayload,
    PendingGuardianRequest,
    GuardianReviewResponse,
)
from app.models.student import Student, StudentGuardian, GuardianInvite, Term, SchoolClass
from app.models.invoice import Invoice
from app.models.payment import Payment
from app.models.school import User, School
from app.models.enums import UserRole, GuardianLinkStatus, PaymentStatus, InvoiceStatus
from app.services import document_style as ds
from app.services.invoice_service import shown_status
from app.services.payment_service import ALLOCATED_NOTE
from app.services.statement_service import generate_fee_statement_pdf

# Everyone who works at the school. Parents are deliberately not in this list.
SCHOOL_STAFF = ("SCHOOL_ADMIN", "BURSAR", "TEACHER")

router = APIRouter(prefix="/api/students", tags=["students"], dependencies=[Depends(get_current_user)])

MAX_PAGE_SIZE = 100


def _refuse_taken_admission_number(db: Session, school_id: str, number: str, *, except_student_id: str | None = None) -> None:
    """M-Pesa payments and parent sign-up find a child by admission number, so no two current students may share one.
    A number held only by a student who has left can be used again; the Excel import has the same rule. Call with the
    school locked, so two requests can't both find the number free."""
    holder = db.execute(
        select(Student.full_name).where(
            Student.school_id == school_id,
            Student.is_active.is_(True),
            func.lower(Student.admission_number) == number.lower(),
            Student.id != (except_student_id or ""),
        )
    ).scalars().first()
    if holder:
        raise HTTPException(409, f"Admission number {number} is already used by {holder}.")


@router.get("", response_model=Page[StudentResponse])
def list_students(
    page: int = 1,
    page_size: int = 25,
    class_id: str | None = None,
    class_ids: list[str] = Query(default_factory=list),
    removed: bool = False,
    q: str | None = Query(default=None, max_length=100),
    school_id: str = Depends(get_school_scope),
    db: Session = Depends(get_db),
    _staff: CurrentUser = Depends(require_roles(*SCHOOL_STAFF)),
):
    # Staff only. A parent reaches their own children through /api/parent/students, which is scoped to
    # approved guardian links. Letting a parent list the roster exposed every child's name and admission
    # number and made the rate limit on the admission-number lookup pointless.
    # `removed` lists the students who have left instead, for the office to bring one back.
    if removed and _staff.role == "TEACHER":
        raise HTTPException(403, "Only the school office can see removed students")
    page = max(page, 1)
    page_size = min(max(page_size, 1), MAX_PAGE_SIZE)

    filters = [Student.school_id == school_id, Student.is_active.is_(not removed)]
    if q and q.strip():
        filters.append(
            or_(Student.full_name.icontains(q.strip(), autoescape=True), Student.admission_number.icontains(q.strip(), autoescape=True))
        )
    targets = list(dict.fromkeys([*class_ids, *([class_id] if class_id else [])]))
    if targets:
        filters.append(Student.class_id.in_(targets))

    total = db.execute(select(func.count()).select_from(Student).where(*filters)).scalar_one()
    items = (
        db.execute(
            select(Student)
            .outerjoin(SchoolClass, SchoolClass.id == Student.class_id)
            .where(*filters)
            # Grouped by grade (Grade 2 before Grade 10, unassigned last),
            # then alphabetical inside each grade. Student.id keeps paging stable.
            .order_by(
                SchoolClass.id.is_(None),
                func.length(SchoolClass.name),
                SchoolClass.name,
                Student.full_name,
                Student.id,
            )
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )

    return Page(
        items=items,
        meta=PageMeta(page=page, page_size=page_size, total=total, has_more=(page * page_size) < total),
    )


# Registered BEFORE /{student_id} deliberately: FastAPI/Starlette matches GET
# routes in registration order, and /{student_id} is a catch-all that would
# otherwise swallow a request to /lookup — treating the literal string
# "lookup" as if it were a student_id — and 404 on its own without this
# handler ever running. Static/literal paths must come before dynamic
# path-parameter routes that could shadow them.
@router.get("/lookup", response_model=StudentLookupResult)
@limiter.limit("10/minute")
def lookup_student(
    request: Request,
    admission_number: str,
    school_id: str = Depends(get_school_scope),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
):
    """
    Used right after a parent signs up: they type in their child's
    admission number and get back just enough to recognize them (name,
    class, school) — never balance or any financial detail, since an
    admission number alone is weak proof of identity. Rate-limited per
    caller specifically to blunt someone trying to enumerate valid numbers
    by trial and error now that they at least need a real account to try.
    """
    if user.role != "PARENT":
        raise HTTPException(403, "This endpoint is for parent accounts only")

    student = db.execute(
        select(Student).where(
            func.lower(Student.admission_number) == admission_number.strip().lower(),
            Student.school_id == school_id,
            Student.is_active == True,  # noqa: E712
        )
    ).scalar_one_or_none()

    if not student:
        # Deliberately generic — doesn't confirm or deny whether a number
        # format is "close" to a real one.
        raise HTTPException(404, "We couldn't find a student with that admission number.")

    from app.models.school import School as SchoolModel

    school = db.get(SchoolModel, school_id)

    current_user = db.get(User, user.user_id)
    pre_authorized = False
    if current_user:
        match_filters = []
        key = phone_key(current_user.phone) if current_user.phone else None
        if key:
            match_filters.append(func.ledgr_phone_key(GuardianInvite.phone) == key)
        if current_user.email:
            match_filters.append(func.lower(GuardianInvite.email) == current_user.email.lower())

        pre_authorized = bool(match_filters) and (
            db.execute(
                select(GuardianInvite.id).where(
                    GuardianInvite.student_id == student.id,
                    or_(*match_filters),
                )
            ).scalar_one_or_none()
            is not None
        )

    return StudentLookupResult(
        student_id=student.id,
        full_name=student.full_name,
        class_name=student.school_class.name if student.school_class else None,
        school_name=school.name if school else "",
        pre_authorized=pre_authorized,
    )


@router.get("/{student_id}", response_model=StudentResponse)
def get_student(
    student_id: str,
    school_id: str = Depends(get_school_scope),
    db: Session = Depends(get_db),
    _staff: CurrentUser = Depends(require_roles(*SCHOOL_STAFF)),
):
    # school_id filter enforces tenant isolation even if the id is guessed/leaked
    student = db.execute(
        select(Student).where(Student.id == student_id, Student.school_id == school_id)
    ).scalar_one_or_none()
    if not student:
        raise HTTPException(404, "Student not found")
    return student


@router.get("/{student_id}/details", response_model=StudentDetails)
def get_student_details(
    student_id: str,
    school_id: str = Depends(get_school_scope),
    db: Session = Depends(get_db),
    _user: CurrentUser = Depends(require_roles("SCHOOL_ADMIN", "BURSAR")),
):
    """Everything staff need on one student: basics, the parents' contact
    details (linked accounts AND parents recorded but not yet signed up), and
    a fee summary. Staff-only — this is personal contact data."""
    student = db.execute(
        select(Student).where(Student.id == student_id, Student.school_id == school_id)
    ).scalar_one_or_none()
    if not student:
        raise HTTPException(404, "Student not found")

    guardians: list[GuardianDetail] = []

    linked = db.execute(
        select(StudentGuardian, User)
        .join(User, User.id == StudentGuardian.user_id)
        .where(
            StudentGuardian.student_id == student.id,
            StudentGuardian.status != GuardianLinkStatus.REJECTED,
        )
        .order_by(StudentGuardian.created_at)
    ).all()
    for link, parent in linked:
        guardians.append(
            GuardianDetail(
                name=parent.full_name or parent.email,
                phone=parent.phone,
                email=parent.email,
                relationship_type=link.relationship_type,
                is_primary=link.is_primary,
                status=link.status.value,
                has_account=True,
            )
        )

    invites = db.execute(
        select(GuardianInvite).where(GuardianInvite.student_id == student.id).order_by(GuardianInvite.created_at)
    ).scalars().all()
    for inv in invites:
        guardians.append(
            GuardianDetail(
                name=inv.full_name,
                phone=inv.phone,
                email=inv.email,
                relationship_type=inv.relationship_type,
                is_primary=inv.is_primary,
                status="INVITED",
                has_account=False,
            )
        )

    billed, paid, balance = Decimal("0"), Decimal("0"), Decimal("0")
    invoices = db.execute(
        select(Invoice.total_amount, Invoice.amount_paid).where(
            Invoice.student_id == student.id,
            Invoice.status.notin_([InvoiceStatus.DRAFT, InvoiceStatus.CANCELLED]),
        )
    ).all()
    for total, amount_paid in invoices:
        billed += total
        paid += amount_paid
        balance += max(total - amount_paid, Decimal("0"))

    return StudentDetails(
        id=student.id,
        admission_number=student.admission_number,
        full_name=student.full_name,
        class_name=student.school_class.name if student.school_class else None,
        date_of_birth=student.date_of_birth,
        is_active=student.is_active,
        created_at=student.created_at,
        guardians=guardians,
        total_billed=str(billed),
        total_paid=str(paid),
        balance_due=str(balance),
    )


def _link_or_invite_guardian(
    db: Session,
    school_id: str,
    student_id: str,
    *,
    phone: str,
    email: str | None,
    full_name: str,
    relationship_type: str,
    is_primary: bool,
    actor_user_id: str | None = None,
) -> GuardianResponse:
    """Shared by both 'add student + parent in one form' and the standalone
    'Link parent' action. Never sets a password: if the phone number (or
    email, when given) already has a parent account, it's linked (and
    trusted — a bursar entered it — so it skips the PENDING review a
    parent's own self-service request would need). If not, the details are
    held as a GuardianInvite for when that person signs up themselves.

    Phone is the reliable match key here (required); email is a bonus
    signal when a bursar has it."""
    normalized_phone = normalize_phone(phone)
    if not normalized_phone:
        raise HTTPException(400, "Enter a valid phone number")
    key = phone_key(normalized_phone)

    user = None
    if email:
        user = db.execute(select(User).where(email_equals(User.email, email))).scalar_one_or_none()
    if not user and key:
        # Only auto-link on an UNAMBIGUOUS phone match — same rule the
        # phone-based login uses — since a number can legitimately be
        # shared by more than one account.
        phone_matches = (
            db.execute(
                select(User).where(
                    func.ledgr_phone_key(User.phone) == key,
                    User.role == UserRole.PARENT,
                    User.school_id == school_id,
                )
            )
            .scalars()
            .all()
        )
        if len(phone_matches) == 1:
            user = phone_matches[0]

    if user:
        if user.role != UserRole.PARENT or user.school_id != school_id:
            raise HTTPException(409, "This contact is already registered with a different role or school")

        existing_link = db.execute(
            select(StudentGuardian).where(
                StudentGuardian.student_id == student_id, StudentGuardian.user_id == user.id
            )
        ).scalar_one_or_none()
        if existing_link:
            raise HTTPException(409, "This parent is already linked to this student")

        guardian = StudentGuardian(
            student_id=student_id, user_id=user.id, relationship_type=relationship_type, is_primary=is_primary
        )
        db.add(guardian)
        db.flush()
        log_audit(
            db,
            school_id=school_id,
            action="GUARDIAN_LINKED",
            entity_type="Student",
            entity_id=student_id,
            user_id=actor_user_id,
            metadata={"parent_user_id": user.id, "relationship": relationship_type, "is_primary": is_primary},
        )
        db.commit()
        db.refresh(guardian)
        return GuardianResponse(
            id=guardian.id,
            user_id=user.id,
            full_name=user.full_name,
            phone=user.phone,
            email=user.email,
            relationship_type=guardian.relationship_type,
            is_primary=guardian.is_primary,
            status="linked",
        )

    existing_invite = db.execute(
        select(GuardianInvite).where(
            GuardianInvite.student_id == student_id,
            func.ledgr_phone_key(GuardianInvite.phone) == key,
        )
    ).scalar_one_or_none()
    if existing_invite:
        raise HTTPException(409, "A parent with this phone number is already invited to this student")

    invite = GuardianInvite(
        school_id=school_id,
        student_id=student_id,
        phone=normalized_phone,
        email=email,
        full_name=full_name,
        relationship_type=relationship_type,
        is_primary=is_primary,
    )
    db.add(invite)
    db.flush()
    log_audit(
        db,
        school_id=school_id,
        action="GUARDIAN_INVITED",
        entity_type="Student",
        entity_id=student_id,
        user_id=actor_user_id,
        metadata={"invite_id": invite.id, "relationship": relationship_type, "is_primary": is_primary},
    )
    db.commit()
    db.refresh(invite)
    return GuardianResponse(
        id=invite.id,
        user_id=None,
        full_name=invite.full_name,
        phone=invite.phone,
        email=invite.email,
        relationship_type=invite.relationship_type,
        is_primary=invite.is_primary,
        status="invited",
    )


@router.post("", response_model=StudentResponse, status_code=201)
@limiter.limit("120/minute")
def create_student(
    request: Request,
    data: CreateStudentRequest,
    school_id: str = Depends(get_school_scope),
    db: Session = Depends(get_db),
    _user: CurrentUser = Depends(require_roles("SCHOOL_ADMIN", "BURSAR")),
):
    fields = data.model_dump()
    guardian_phone = fields.pop("guardian_phone", None)
    guardian_email = fields.pop("guardian_email", None)
    guardian_full_name = fields.pop("guardian_full_name", None)
    guardian_relationship_type = fields.pop("guardian_relationship_type", None)

    enforce_learner_limit(db, school_id)  # 402 if the school's plan is full; locks the school row until commit
    _refuse_taken_admission_number(db, school_id, data.admission_number)
    student = Student(school_id=school_id, **fields)
    db.add(student)
    db.flush()
    log_audit(
        db,
        school_id=school_id,
        action="STUDENT_CREATED",
        entity_type="Student",
        entity_id=student.id,
        user_id=_user.user_id,
        metadata={"admission_number": student.admission_number, "class_id": student.class_id},
    )
    db.commit()
    db.refresh(student)

    if guardian_phone:
        _link_or_invite_guardian(
            db,
            school_id,
            student.id,
            phone=guardian_phone,
            email=guardian_email,
            full_name=guardian_full_name or "",
            relationship_type=guardian_relationship_type or "guardian",
            is_primary=True,
            actor_user_id=_user.user_id,
        )

    return student


@router.patch("/{student_id}", response_model=StudentResponse)
@limiter.limit("120/minute")
def update_student(
    request: Request,
    student_id: str,
    data: UpdateStudentRequest,
    school_id: str = Depends(get_school_scope),
    db: Session = Depends(get_db),
    _user: CurrentUser = Depends(require_roles("SCHOOL_ADMIN", "BURSAR")),
):
    """Corrects details keyed in wrong at enrollment — name, admission
    number, date of birth. Separate from the /class endpoint so a routine
    grade promotion and a details correction stay two distinct actions."""
    student = db.execute(
        select(Student).where(Student.id == student_id, Student.school_id == school_id)
    ).scalar_one_or_none()
    if not student:
        raise HTTPException(404, "Student not found")

    if data.admission_number and data.admission_number != student.admission_number and student.is_active:
        lock_school(db, school_id)
        _refuse_taken_admission_number(db, school_id, data.admission_number, except_student_id=student.id)

    changes = {}
    for field, value in data.model_dump(exclude_unset=True).items():
        old = getattr(student, field)
        if old != value:
            changes[field] = {"from": str(old) if old is not None else None, "to": str(value) if value is not None else None}
        setattr(student, field, value)
    if changes:
        log_audit(
            db,
            school_id=school_id,
            action="STUDENT_UPDATED",
            entity_type="Student",
            entity_id=student.id,
            user_id=_user.user_id,
            metadata={"changes": changes},
        )

    db.commit()
    db.refresh(student)
    return student


@router.patch("/{student_id}/class", response_model=StudentResponse)
@limiter.limit("120/minute")
def update_student_class(
    request: Request,
    student_id: str,
    data: UpdateStudentClassRequest,
    school_id: str = Depends(get_school_scope),
    db: Session = Depends(get_db),
    _user: CurrentUser = Depends(require_roles("SCHOOL_ADMIN", "BURSAR")),
):
    """Assign or reassign which grade/class a student belongs to — e.g. moving
    them up a grade at the start of a new year, or fixing a wrong grade set
    at enrollment. Setting class_id to null unassigns them (they'll only be
    reachable by whole-school announcements, not a grade-scoped one)."""
    student = db.execute(
        select(Student).where(Student.id == student_id, Student.school_id == school_id)
    ).scalar_one_or_none()
    if not student:
        raise HTTPException(404, "Student not found")

    if data.class_id:
        school_class = db.execute(
            select(SchoolClass).where(SchoolClass.id == data.class_id, SchoolClass.school_id == school_id)
        ).scalar_one_or_none()
        if not school_class:
            raise HTTPException(404, "Class not found")

    old_class = student.class_id
    student.class_id = data.class_id
    if old_class != data.class_id:
        log_audit(
            db,
            school_id=school_id,
            action="STUDENT_CLASS_CHANGED",
            entity_type="Student",
            entity_id=student.id,
            user_id=_user.user_id,
            metadata={"from_class_id": old_class, "to_class_id": data.class_id},
        )
    db.commit()
    db.refresh(student)
    return student


@router.post("/{student_id}/deactivate", response_model=StudentResponse)
@limiter.limit("60/minute")
def deactivate_student(
    request: Request,
    student_id: str,
    school_id: str = Depends(get_school_scope),
    db: Session = Depends(get_db),
    _user: CurrentUser = Depends(require_roles("SCHOOL_ADMIN", "BURSAR")),
):
    """
    Removes a student from active use — e.g. they've transferred to
    another school. This is a SOFT delete (is_active = False), never a
    hard delete: any invoices and payments tied to this student stay
    exactly as they are, since a school's financial records need to
    survive a student leaving. The student simply stops appearing in
    active lists (list_students already filters on is_active) and can no
    longer be billed going forward.
    """
    student = db.execute(
        select(Student).where(Student.id == student_id, Student.school_id == school_id)
    ).scalar_one_or_none()
    if not student:
        raise HTTPException(404, "Student not found")

    was_active = student.is_active
    student.is_active = False
    if was_active:
        log_audit(
            db,
            school_id=school_id,
            action="STUDENT_DEACTIVATED",
            entity_type="Student",
            entity_id=student.id,
            user_id=_user.user_id,
            metadata={"admission_number": student.admission_number},
        )
    db.commit()
    db.refresh(student)
    return student


@router.post("/{student_id}/reactivate", response_model=StudentResponse)
@limiter.limit("60/minute")
def reactivate_student(
    request: Request,
    student_id: str,
    school_id: str = Depends(get_school_scope),
    db: Session = Depends(get_db),
    _user: CurrentUser = Depends(require_roles("SCHOOL_ADMIN", "BURSAR")),
):
    """Brings back a removed student, with their grade, parents, invoices and payments as they were. Refused if the
    plan is full, or if their admission number has since been given to someone else."""
    lock_school(db, school_id)
    student = db.execute(
        select(Student).where(Student.id == student_id, Student.school_id == school_id)
    ).scalar_one_or_none()
    if not student:
        raise HTTPException(404, "Student not found")
    if student.is_active:
        return student

    enforce_learner_limit(db, school_id)
    _refuse_taken_admission_number(db, school_id, student.admission_number)
    student.is_active = True
    log_audit(
        db,
        school_id=school_id,
        action="STUDENT_REACTIVATED",
        entity_type="Student",
        entity_id=student.id,
        user_id=_user.user_id,
        metadata={"admission_number": student.admission_number},
    )
    db.commit()
    db.refresh(student)
    return student


@router.post("/{student_id}/guardians", response_model=GuardianResponse, status_code=201)
@limiter.limit("60/minute")
def link_guardian(
    request: Request,
    student_id: str,
    data: LinkGuardianRequest,
    school_id: str = Depends(get_school_scope),
    db: Session = Depends(get_db),
    _user: CurrentUser = Depends(require_roles("SCHOOL_ADMIN", "BURSAR")),
):
    """
    Records a parent's details against a student. If the phone number (or
    email, if given) already has a parent account (e.g. adding a second
    child to the same parent), it's linked immediately. Otherwise, no
    account or password is created here — the details are saved as an
    invite so the parent is connected the moment they sign up themselves
    with this same phone number or email.
    """
    student = db.execute(
        select(Student).where(Student.id == student_id, Student.school_id == school_id)
    ).scalar_one_or_none()
    if not student:
        raise HTTPException(404, "Student not found")

    return _link_or_invite_guardian(
        db,
        school_id,
        student_id,
        phone=data.phone,
        email=data.email,
        full_name=data.full_name,
        relationship_type=data.relationship_type,
        is_primary=data.is_primary,
        actor_user_id=_user.user_id,
    )


@router.post("/{student_id}/request-link", response_model=GuardianResponse, status_code=201)
@limiter.limit("10/minute")
def request_link(
    request: Request,
    student_id: str,
    data: RequestLinkPayload,
    school_id: str = Depends(get_school_scope),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
):
    """
    A parent's self-service request to be linked to a child, found via the
    lookup endpoint above. Normally created as PENDING — this does NOT grant
    portal access on its own; a bursar must approve it (see
    /api/guardian-requests/{id}/approve) before get_my_children will return
    anything for this link. The one exception: if a bursar already recorded
    this exact phone number or email against this student (a GuardianInvite
    — created via "Add student" or "Link parent"), that's treated as
    pre-approval, so the link is created APPROVED immediately and the
    invite is consumed.
    """
    if user.role != "PARENT":
        raise HTTPException(403, "This endpoint is for parent accounts only")

    student = db.execute(
        select(Student).where(Student.id == student_id, Student.school_id == school_id)
    ).scalar_one_or_none()
    if not student:
        raise HTTPException(404, "Student not found")

    existing_link = db.execute(
        select(StudentGuardian).where(
            StudentGuardian.student_id == student_id, StudentGuardian.user_id == user.user_id
        )
    ).scalar_one_or_none()
    if existing_link:
        raise HTTPException(409, "You've already requested (or been granted) a link to this student")

    db_user = db.get(User, user.user_id)

    invite = None
    if db_user:
        match_filters = []
        key = phone_key(db_user.phone) if db_user.phone else None
        if key:
            match_filters.append(func.ledgr_phone_key(GuardianInvite.phone) == key)
        if db_user.email:
            match_filters.append(func.lower(GuardianInvite.email) == db_user.email.lower())

        if match_filters:
            invite = db.execute(
                select(GuardianInvite).where(
                    GuardianInvite.student_id == student_id,
                    or_(*match_filters),
                )
            ).scalar_one_or_none()

    guardian = StudentGuardian(
        student_id=student_id,
        user_id=user.user_id,
        relationship_type=data.relationship_type,
        is_primary=True,
        status=GuardianLinkStatus.APPROVED if invite else GuardianLinkStatus.PENDING,
    )
    db.add(guardian)
    if invite:
        db.delete(invite)
    db.flush()
    log_audit(
        db,
        school_id=school_id,
        action="GUARDIAN_LINK_AUTO_APPROVED" if invite else "GUARDIAN_LINK_REQUESTED",
        entity_type="Student",
        entity_id=student_id,
        user_id=user.user_id,
        metadata={"link_id": guardian.id, "relationship": data.relationship_type, "matched_bursar_invite": bool(invite)},
    )
    db.commit()
    db.refresh(guardian)

    return GuardianResponse(
        id=guardian.id,
        user_id=user.user_id,
        full_name=db_user.full_name if db_user else "",
        phone=db_user.phone if db_user else None,
        email=db_user.email if db_user else None,
        relationship_type=guardian.relationship_type,
        is_primary=guardian.is_primary,
        status="linked" if invite else "pending",
    )


guardian_requests_router = APIRouter(
    prefix="/api/guardian-requests", tags=["guardian-requests"], dependencies=[Depends(get_current_user)]
)


@guardian_requests_router.get("", response_model=list[PendingGuardianRequest])
def list_pending_requests(
    school_id: str = Depends(get_school_scope),
    db: Session = Depends(get_db),
    _user: CurrentUser = Depends(require_roles("SCHOOL_ADMIN", "BURSAR")),
):
    """All parent self-service link requests awaiting bursar review."""
    links = db.execute(
        select(StudentGuardian)
        .join(Student, Student.id == StudentGuardian.student_id)
        .where(Student.school_id == school_id, StudentGuardian.status == GuardianLinkStatus.PENDING)
        .order_by(StudentGuardian.created_at)
    ).scalars().all()

    results = []
    for link in links:
        student = db.get(Student, link.student_id)
        parent = db.get(User, link.user_id)
        if not student or not parent:
            continue
        results.append(
            PendingGuardianRequest(
                id=link.id,
                student_id=student.id,
                student_name=student.full_name,
                parent_name=parent.full_name,
                parent_email=parent.email,
                relationship_type=link.relationship_type,
                requested_at=link.created_at,
            )
        )
    return results


@guardian_requests_router.post("/{link_id}/approve", response_model=GuardianReviewResponse)
@limiter.limit("60/minute")
def approve_request(
    request: Request,
    link_id: str,
    school_id: str = Depends(get_school_scope),
    db: Session = Depends(get_db),
    _user: CurrentUser = Depends(require_roles("SCHOOL_ADMIN", "BURSAR")),
):
    link = db.execute(
        select(StudentGuardian)
        .join(Student, Student.id == StudentGuardian.student_id)
        .where(StudentGuardian.id == link_id, Student.school_id == school_id)
    ).scalar_one_or_none()
    if not link:
        raise HTTPException(404, "Request not found")

    link.status = GuardianLinkStatus.APPROVED
    log_audit(
        db,
        school_id=school_id,
        action="GUARDIAN_LINK_APPROVED",
        entity_type="Student",
        entity_id=link.student_id,
        user_id=_user.user_id,
        metadata={"link_id": link.id, "parent_user_id": link.user_id},
    )
    db.commit()
    return GuardianReviewResponse(status="approved")


@guardian_requests_router.post("/{link_id}/reject", response_model=GuardianReviewResponse)
@limiter.limit("60/minute")
def reject_request(
    request: Request,
    link_id: str,
    school_id: str = Depends(get_school_scope),
    db: Session = Depends(get_db),
    _user: CurrentUser = Depends(require_roles("SCHOOL_ADMIN", "BURSAR")),
):
    link = db.execute(
        select(StudentGuardian)
        .join(Student, Student.id == StudentGuardian.student_id)
        .where(StudentGuardian.id == link_id, Student.school_id == school_id)
    ).scalar_one_or_none()
    if not link:
        raise HTTPException(404, "Request not found")

    link.status = GuardianLinkStatus.REJECTED
    log_audit(
        db,
        school_id=school_id,
        action="GUARDIAN_LINK_REJECTED",
        entity_type="Student",
        entity_id=link.student_id,
        user_id=_user.user_id,
        metadata={"link_id": link.id, "parent_user_id": link.user_id},
    )
    db.commit()
    return GuardianReviewResponse(status="rejected")


@router.get("/{student_id}/statement")
def download_fee_statement(
    student_id: str,
    term_id: str | None = None,
    school_id: str = Depends(get_school_scope),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
):
    """
    A full fee statement PDF — every invoice and every payment for a
    student, optionally scoped to one term. Same authorization shape as
    receipts.download_receipt: a parent can only pull their own child's
    statement, staff can pull any student in their school.
    """
    student = db.execute(
        select(Student).where(Student.id == student_id, Student.school_id == school_id)
    ).scalar_one_or_none()
    if not student:
        raise HTTPException(404, "Student not found")

    if user.role == "PARENT":
        link = db.execute(
            select(StudentGuardian).where(
                StudentGuardian.student_id == student_id,
                StudentGuardian.user_id == user.user_id,
                StudentGuardian.status == GuardianLinkStatus.APPROVED,
            )
        ).scalar_one_or_none()
        if not link:
            raise HTTPException(403, "You don't have access to this student's statement")
    elif user.role not in ("SCHOOL_ADMIN", "BURSAR", "SUPER_ADMIN"):
        raise HTTPException(403, "Not authorized")

    school = db.get(School, school_id)
    school_class = db.get(SchoolClass, student.class_id) if student.class_id else None

    term = (
        db.execute(select(Term).where(Term.id == term_id, Term.school_id == school_id)).scalar_one_or_none()
        if term_id
        else None
    )
    if term_id and not term:
        raise HTTPException(404, "Term not found")

    # Drafts are not bills yet, so a statement never shows them. Cancelled invoices are listed but not counted.
    invoice_query = (
        select(Invoice)
        .where(Invoice.student_id == student_id, Invoice.status != InvoiceStatus.DRAFT)
        .order_by(Invoice.due_date.asc(), Invoice.id.asc())
    )
    if term_id:
        invoice_query = invoice_query.where(Invoice.term_id == term_id)
    invoice_rows = db.execute(invoice_query).scalars().all()

    invoice_ids = [inv.id for inv in invoice_rows]
    # CONFIRMED + REVERSED: a reversal keeps the original row (REVERSED, +x) and adds
    # a CONFIRMED correction (-x). Listing both makes the history add up to the
    # invoices' "Total paid" instead of showing a lone negative line.
    payment_query = select(Payment).where(
        Payment.student_id == student_id,
        Payment.status.in_([PaymentStatus.CONFIRMED, PaymentStatus.REVERSED]),
    )
    if term:
        # Include payments tied to an invoice in this term, or unattached
        # payments that landed inside the term's date range.
        in_term_dates = Payment.invoice_id.is_(None) & Payment.paid_at.between(term.start_date, term.end_date)
        conditions = [in_term_dates]
        if invoice_ids:
            conditions.append(Payment.invoice_id.in_(invoice_ids))
        payment_query = payment_query.where(or_(*conditions))
    payment_rows = db.execute(payment_query).scalars().all()

    # Moving credit onto an invoice writes three rows: the credit is marked REVERSED, a -x correction cancels it,
    # and +x is recorded on the invoice. To a reader that is one payment, not a payment, a reversal and a second
    # payment, so the cancelling pair is left out. Both rows carry no invoice, so totals are unchanged. Looked up
    # over the student's whole history: on a one-term statement the correction (dated when the bursar moved the
    # money) can fall outside the term while the credit it cancels falls inside, and would be counted twice.
    allocated_ids = set(
        db.execute(
            select(Payment.reversal_of_id).where(
                Payment.student_id == student_id, Payment.notes == ALLOCATED_NOTE, Payment.reversal_of_id.is_not(None)
            )
        ).scalars()
    )
    payment_rows = [
        p for p in payment_rows
        if p.id not in allocated_ids and not (p.notes == ALLOCATED_NOTE and p.reversal_of_id in allocated_ids)
    ]

    payment_invoice_ids = {p.invoice_id for p in payment_rows if p.invoice_id} - set(invoice_ids)
    extra_invoices = (
        {inv.id: inv for inv in db.execute(select(Invoice).where(Invoice.id.in_(payment_invoice_ids))).scalars().all()}
        if payment_invoice_ids else {}
    )
    invoices_by_id = {inv.id: inv for inv in invoice_rows} | extra_invoices
    all_term_ids = {inv.term_id for inv in invoices_by_id.values()} | ({term_id} if term_id else set())
    terms_by_id = {t.id: t for t in db.execute(select(Term).where(Term.id.in_(all_term_ids))).scalars().all()} if all_term_ids else {}

    def term_name(invoice) -> str:
        found = terms_by_id.get(invoice.term_id)
        return found.name if found else "—"

    def paid_towards(payment) -> str | None:
        invoice = invoices_by_id.get(payment.invoice_id) if payment.invoice_id else None
        return f"{ds.invoice_number(invoice.id)} · {term_name(invoice)}" if invoice else None

    pdf_bytes = generate_fee_statement_pdf(
        school_name=school.name,
        student_name=student.full_name,
        admission_number=student.admission_number,
        class_name=school_class.name if school_class else None,
        currency=school.currency,
        period_label=term.name if term else "All terms",
        invoices=[
            {
                "number": ds.invoice_number(inv.id),
                "term_name": term_name(inv),
                "due_date": inv.due_date,
                "total_amount": inv.total_amount,
                "amount_paid": inv.amount_paid,
                "status": shown_status(inv).value,
            }
            for inv in invoice_rows
        ],
        payments=[
            {
                "paid_at": p.paid_at,
                "amount": p.amount,
                "method": p.method.value,
                "reference_code": p.reference_code,
                "is_reversal": p.reversal_of_id is not None,
                "was_reversed": p.status == PaymentStatus.REVERSED,
                "on_invoice": p.invoice_id is not None,
                "applied_to": paid_towards(p),
            }
            for p in payment_rows
        ],
        timezone_name=school.timezone,
        school_contact=ds.contact_line(school.contact_email, school.contact_phone, school.address),
    )

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{ds.safe_filename(f"statement-{student.admission_number}")}.pdf"'},
    )
