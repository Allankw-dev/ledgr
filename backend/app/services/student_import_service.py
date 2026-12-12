"""Bringing a school's whole student list in from one Excel file.

`preview` says what a file would do and writes nothing. `import_students` runs the same checks again and then saves
everything in the caller's transaction: every student, or none.

Lookups and inserts are done for the whole file at once, not per student, because each trip to the production
database costs about 150 ms.
"""

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import func, insert, select
from sqlalchemy.orm import Session

from app.core.phone import phone_key
from app.models.enums import GuardianLinkStatus, InvoiceStatus, UserRole
from app.models.invoice import Invoice
from app.models.payment import AuditLog
from app.models.school import School, User, gen_uuid
from app.models.student import GuardianInvite, SchoolClass, Student, StudentGuardian, Term
from app.schemas.student_import import ImportIssue, ImportSampleRow, StudentImportPreview, StudentImportResult
from app.services.student_import_file import Issue, ParsedFile, StudentRow
from app.services.subscription_service import LEARNER_LIMIT_MESSAGE, enforce_learner_limit, learner_count

OPENING_TERM_NAME = "Opening balances"
MAX_ISSUES = 200
_SAMPLE_ROWS = 5


@dataclass
class _Plan:
    rows: list[StudentRow]
    errors: list[Issue]
    warnings: list[Issue] = field(default_factory=list)
    class_ids: dict[str, str] = field(default_factory=dict)  # grade key -> existing class id
    new_grades: dict[str, str] = field(default_factory=dict)  # grade key -> the name to create
    parent_ids: dict[int, str] = field(default_factory=dict)  # Excel row -> existing parent account

    @property
    def balances(self) -> list[Decimal]:
        return [r.opening_balance for r in self.rows if r.opening_balance > 0]


def _grade_key(name: str) -> str:
    return "".join(name.lower().split())


def _same_name(a: str | None, b: str | None) -> bool:
    return (a or "").lower().split() == (b or "").lower().split()


def preview(db: Session, school_id: str, parsed: ParsedFile) -> StudentImportPreview:
    plan = _plan(db, school_id, parsed)
    limit = db.scalar(select(School.learner_limit).where(School.id == school_id))
    if limit is not None:
        count = learner_count(db, school_id)
        if count + parsed.row_count > limit:
            plan.errors.append(Issue(0, "", LEARNER_LIMIT_MESSAGE.format(limit=limit, count=count)))
    return StudentImportPreview(
        can_import=not plan.errors,
        student_count=parsed.row_count,
        parents_to_link=len(plan.parent_ids),
        parents_to_invite=sum(1 for r in plan.rows if r.parent_phone) - len(plan.parent_ids),
        opening_balance_count=len(plan.balances),
        opening_balance_total=sum(plan.balances, Decimal("0")),
        new_grades=sorted(plan.new_grades.values(), key=lambda name: (len(name), name)),  # Grade 2 before Grade 10
        ignored_columns=parsed.ignored_columns,
        error_count=len(plan.errors),
        errors=_first_issues(plan.errors),
        warning_count=len(plan.warnings),
        warnings=_first_issues(plan.warnings),
        sample=[
            ImportSampleRow(
                row=r.row, admission_number=r.admission_number, full_name=r.full_name, class_name=r.class_name,
                parent_name=r.parent_name, parent_phone=r.parent_phone, opening_balance=r.opening_balance,
            )
            for r in plan.rows[:_SAMPLE_ROWS]
        ],
    )


def _first_issues(issues: list[Issue]) -> list[ImportIssue]:
    ordered = sorted(issues, key=lambda i: i.row)
    return [ImportIssue(row=i.row, column=i.column, message=i.message) for i in ordered[:MAX_ISSUES]]


# --- checks -----------------------------------------------------------------------------------------------------------


def _plan(db: Session, school_id: str, parsed: ParsedFile) -> _Plan:
    """The file checked against itself and against the school's records. Reads only."""
    plan = _Plan(rows=parsed.rows, errors=list(parsed.errors))
    if not parsed.row_count:
        plan.errors.append(Issue(0, "", "There are no students in this file."))
    if plan.rows:
        _check_admission_numbers(db, school_id, plan)
        _match_grades(db, school_id, plan)
        _match_parents(db, school_id, plan)
    return plan


def _check_admission_numbers(db: Session, school_id: str, plan: _Plan) -> None:
    rows = {r.admission_number.lower(): r.row for r in plan.rows}  # the reader already refused repeats within the file
    number = func.lower(Student.admission_number)
    holders: dict[str, tuple[str, bool]] = {}
    for key, name, active in db.execute(
        select(number, Student.full_name, Student.is_active).where(Student.school_id == school_id, number.in_(rows))
    ):
        if active or key not in holders:
            holders[key] = (name, active)
    for key, (name, active) in holders.items():
        if active:
            plan.errors.append(Issue(rows[key], "Admission number", f"Already used by {name}, who is in Ledgr."))
        else:
            plan.warnings.append(
                Issue(rows[key], "Admission number", f"Was used by {name}, who has been removed. A new student will be added.")
            )


def _match_grades(db: Session, school_id: str, plan: _Plan) -> None:
    plan.class_ids = {
        _grade_key(name): class_id
        for class_id, name in db.execute(select(SchoolClass.id, SchoolClass.name).where(SchoolClass.school_id == school_id))
    }
    for r in plan.rows:
        if not r.class_name:
            continue
        key = _grade_key(r.class_name)
        if key.isdigit() and key not in plan.class_ids and f"grade{key}" in plan.class_ids:
            r.class_name, key = f"Grade {key}", f"grade{key}"  # a column of plain 1, 2, 3
        if key not in plan.class_ids:
            plan.new_grades.setdefault(key, r.class_name)


def _match_parents(db: Session, school_id: str, plan: _Plan) -> None:
    """Finds parents who already have an account. The same rules as adding one student: the email first, then a phone
    number that exactly one parent at this school uses."""
    rows = [r for r in plan.rows if r.parent_phone]
    if not rows:
        return
    emails = {r.parent_email for r in rows if r.parent_email}
    by_email: dict[str, tuple[str, str | None, UserRole]] = {}
    if emails:
        email_column = func.lower(User.email)
        for email, user_id, name, role in db.execute(
            select(email_column, User.id, User.full_name, User.role).where(User.school_id == school_id, email_column.in_(emails))
        ):
            by_email[email] = (user_id, name, role)
    phone_column = func.ledgr_phone_key(User.phone)
    by_phone: dict[str, list[tuple[str, str | None]]] = {}
    for key, user_id, name in db.execute(
        select(phone_column, User.id, User.full_name).where(
            User.school_id == school_id,
            User.role == UserRole.PARENT,
            phone_column.in_({phone_key(r.parent_phone) for r in rows}),
        )
    ):
        by_phone.setdefault(key, []).append((user_id, name))

    first_with_phone: dict[str, StudentRow] = {}
    for r in rows:
        first = first_with_phone.setdefault(r.parent_phone, r)
        if not _same_name(first.parent_name, r.parent_name):
            plan.warnings.append(
                Issue(r.row, "Parent phone", f"Same number as {first.parent_name} on row {first.row}, but a different name.")
            )

        user_id = name = None
        if r.parent_email in by_email:
            user_id, name, role = by_email[r.parent_email]
            if role != UserRole.PARENT:
                plan.errors.append(
                    Issue(r.row, "Parent email", "This email belongs to a staff account. Use the parent's own email or leave it blank.")
                )
                continue
        else:
            matches = by_phone.get(phone_key(r.parent_phone), [])
            if len(matches) == 1:
                user_id, name = matches[0]
        if user_id is None:
            continue
        plan.parent_ids[r.row] = user_id
        if not _same_name(name, r.parent_name):
            # A mistyped number here would show one family's child and balance to another.
            plan.warnings.append(
                Issue(
                    r.row, "Parent phone",
                    f"Matches the account of {name or 'another parent'}, who will see this student. Check it is the same person.",
                )
            )


# --- saving -----------------------------------------------------------------------------------------------------------


def import_students(
    db: Session, school_id: str, user_id: str, parsed: ParsedFile, *, balances_due: date | None, create_grades: bool
) -> StudentImportResult:
    """Saves the whole file in the caller's transaction (the caller commits). Raises, with nothing saved, if any row
    has a problem."""
    # This locks the school's row until the commit, and adding a single student takes the same lock. So no admission
    # number can be taken between the checks below and the save, and a second upload of the same file waits here and
    # then finds its students already added.
    enforce_learner_limit(db, school_id, adding=parsed.row_count)
    plan = _plan(db, school_id, parsed)
    if plan.errors:
        raise HTTPException(422, f"Nothing was saved. Problems found: {len(plan.errors)}. Check the file again to see them.")
    if plan.new_grades and not create_grades:
        raise HTTPException(422, f"Nothing was saved. Grades not in Ledgr yet: {', '.join(plan.new_grades.values())}.")
    due = _due_datetime(balances_due) if plan.balances else None

    import_id = gen_uuid()
    class_ids = dict(plan.class_ids)
    if plan.new_grades:
        grades = [{"id": gen_uuid(), "school_id": school_id, "name": name} for name in plan.new_grades.values()]
        db.execute(insert(SchoolClass), grades)
        class_ids.update(zip(plan.new_grades, (g["id"] for g in grades), strict=True))
    term_id = _opening_term(db, school_id) if plan.balances else None

    students, links, invites, invoices, audit = [], [], [], [], []

    def log(action: str, student_id: str, details: dict) -> None:
        audit.append({
            "id": gen_uuid(), "school_id": school_id, "user_id": user_id, "action": action, "entity_type": "Student",
            "entity_id": student_id, "log_metadata": {**details, "import_id": import_id},
        })

    for r in plan.rows:
        student_id = gen_uuid()
        class_id = class_ids[_grade_key(r.class_name)] if r.class_name else None
        students.append({
            "id": student_id, "school_id": school_id, "class_id": class_id, "admission_number": r.admission_number,
            "full_name": r.full_name, "date_of_birth": r.date_of_birth,
        })
        log("STUDENT_CREATED", student_id, {"admission_number": r.admission_number, "class_id": class_id})

        if r.row in plan.parent_ids:
            parent_id = plan.parent_ids[r.row]
            links.append({
                "id": gen_uuid(), "student_id": student_id, "user_id": parent_id, "relationship_type": r.relationship,
                "is_primary": True, "status": GuardianLinkStatus.APPROVED,
            })
            log("GUARDIAN_LINKED", student_id, {"parent_user_id": parent_id, "relationship": r.relationship, "is_primary": True})
        elif r.parent_phone:
            invite_id = gen_uuid()
            invites.append({
                "id": invite_id, "school_id": school_id, "student_id": student_id, "phone": r.parent_phone,
                "email": r.parent_email, "full_name": r.parent_name, "relationship_type": r.relationship, "is_primary": True,
            })
            log("GUARDIAN_INVITED", student_id, {"invite_id": invite_id, "relationship": r.relationship, "is_primary": True})

        if r.opening_balance > 0:
            invoices.append({
                "id": gen_uuid(), "school_id": school_id, "student_id": student_id, "term_id": term_id,
                "total_amount": r.opening_balance, "amount_paid": Decimal("0"), "due_date": due, "status": InvoiceStatus.ISSUED,
            })

    result = StudentImportResult(
        students_added=len(students),
        parents_linked=len(links),
        parents_invited=len(invites),
        grades_added=len(plan.new_grades),
        opening_balance_count=len(invoices),
        opening_balance_total=sum(plan.balances, Decimal("0")),
    )
    audit.append({
        "id": gen_uuid(), "school_id": school_id, "user_id": user_id, "action": "STUDENTS_IMPORTED", "entity_type": "School",
        "entity_id": school_id, "log_metadata": {**result.model_dump(mode="json"), "import_id": import_id},
    })
    for model, values in (
        (Student, students), (StudentGuardian, links), (GuardianInvite, invites), (Invoice, invoices), (AuditLog, audit),
    ):
        if values:
            db.execute(insert(model), values)
    return result


def _due_datetime(day: date | None) -> datetime:
    """Always after today: an invoice that starts out overdue could send every parent a reminder on day one."""
    if day is None:
        raise HTTPException(422, "Choose when the opening balances are due.")
    if day <= datetime.now(timezone.utc).date():
        raise HTTPException(422, "Choose a due date after today for the opening balances.")
    return datetime(day.year, day.month, day.day, tzinfo=timezone.utc)


def _opening_term(db: Session, school_id: str) -> str:
    """An invoice needs a term, and a student gets one invoice per term, so what was owed before Ledgr goes in a term
    of its own. It is dated before all the others: screens open on the latest term and must not open on this one."""
    existing = db.scalar(
        select(Term.id).where(Term.school_id == school_id, Term.name == OPENING_TERM_NAME).order_by(Term.created_at).limit(1)
    )
    if existing:
        return existing
    earliest = db.scalar(select(func.min(Term.start_date)).where(Term.school_id == school_id))
    year_ago = datetime.now(timezone.utc) - timedelta(days=365)
    day = min(earliest or year_ago, year_ago) - timedelta(days=1)
    term_id = gen_uuid()
    db.execute(insert(Term), [{"id": term_id, "school_id": school_id, "name": OPENING_TERM_NAME, "start_date": day, "end_date": day}])
    return term_id
