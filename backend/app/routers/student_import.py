import hashlib
from datetime import date

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Request, Response, UploadFile
from sqlalchemy.orm import Session

from app.core import cache
from app.core.database import get_db
from app.core.deps import CurrentUser, get_current_user, get_school_scope, require_roles
from app.core.idempotency import run_idempotent
from app.core.rate_limit import limiter
from app.schemas.student_import import StudentImportPreview, StudentImportResult
from app.services import student_import_service
from app.services.student_import_file import MAX_FILE_BYTES, ImportFileError, ParsedFile, build_template, read_students

router = APIRouter(prefix="/api/students/import", tags=["students"], dependencies=[Depends(get_current_user)])


def _read(file: UploadFile) -> tuple[bytes, ParsedFile]:
    content = file.file.read(MAX_FILE_BYTES + 1)
    try:
        return content, read_students(content)
    except ImportFileError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/template")
@limiter.limit("30/minute")
def download_template(request: Request, _user: CurrentUser = Depends(require_roles("SCHOOL_ADMIN", "BURSAR"))):
    return Response(
        content=build_template(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="ledgr-students-template.xlsx"'},
    )


# Both paths end in /upload because that is what lets a request carry a file (core/body_limit.py).
@router.post("/preview/upload", response_model=StudentImportPreview)
@limiter.limit("20/minute")
def preview_import(
    request: Request,
    file: UploadFile = File(...),
    school_id: str = Depends(get_school_scope),
    db: Session = Depends(get_db),
    _user: CurrentUser = Depends(require_roles("SCHOOL_ADMIN", "BURSAR")),
):
    """Checks a filled-in file and says what saving it would do. Writes nothing."""
    _, parsed = _read(file)
    return student_import_service.preview(db, school_id, parsed)


@router.post("/upload", response_model=StudentImportResult, status_code=201)
@limiter.limit("10/minute")
def import_students(
    request: Request,
    file: UploadFile = File(...),
    balances_due: date | None = Form(default=None),
    create_grades: bool = Form(default=False),
    school_id: str = Depends(get_school_scope),
    db: Session = Depends(get_db),
    user: CurrentUser = Depends(require_roles("SCHOOL_ADMIN", "BURSAR")),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    """Adds every student in the file, or none. The file is checked again here: the preview is for the person, not
    proof that the file is good. With an Idempotency-Key, a retry after a lost reply gets the first answer back."""
    content, parsed = _read(file)
    return run_idempotent(
        db,
        school_id=school_id,
        user_id=user.user_id,
        scope="students.import",
        key=idempotency_key,
        request_body={"file": hashlib.sha256(content).hexdigest(), "balances_due": balances_due, "create_grades": create_grades},
        action=lambda: (
            201,
            student_import_service.import_students(
                db, school_id, user.user_id, parsed, balances_due=balances_due, create_grades=create_grades
            ).model_dump(mode="json"),
        ),
        on_commit=lambda: cache.bump(school_id, "fin"),
    )
