from decimal import Decimal

from pydantic import BaseModel


class ImportIssue(BaseModel):
    """Something to fix or check, at the row and column Excel shows. Row 0 means the file as a whole."""

    row: int
    column: str
    message: str


class ImportSampleRow(BaseModel):
    row: int
    admission_number: str
    full_name: str
    class_name: str | None
    parent_name: str | None
    parent_phone: str | None
    opening_balance: Decimal


class StudentImportPreview(BaseModel):
    """What saving this file would do. Nothing has been written."""

    can_import: bool
    student_count: int
    parents_to_link: int  # already have an account, so they see the child as soon as the import is saved
    parents_to_invite: int  # connected when they sign up with this phone number
    opening_balance_count: int
    opening_balance_total: Decimal
    new_grades: list[str]
    ignored_columns: list[str]
    error_count: int
    errors: list[ImportIssue]  # the first few hundred; error_count is the full number
    warning_count: int
    warnings: list[ImportIssue]
    sample: list[ImportSampleRow]


class StudentImportResult(BaseModel):
    students_added: int
    parents_linked: int
    parents_invited: int
    grades_added: int
    opening_balance_count: int
    opening_balance_total: Decimal
