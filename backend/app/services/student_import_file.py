"""The Excel side of the student import: the template a school fills in, and reading a filled-in file back.

Nothing here touches the database. `read_students` turns a workbook into plain rows plus a list of problems, each
with its Excel row number, so a bursar can go straight to the cell. student_import_service.py then checks those rows
against the school's own records and saves them.

The file is untrusted: its size, its unzipped size and the number of rows and columns read are all capped.
"""

import io
import re
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation
from pydantic import EmailStr, TypeAdapter, ValidationError

from app.core.emails import normalize_email
from app.core.phone import normalize_phone
from app.services.spreadsheet_style import INK_600, INK_900

MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_UNZIPPED_BYTES = 25 * 1024 * 1024
MAX_STUDENTS = 3000
_MAX_COLUMNS = 40
_MAX_SHEET_ROWS = 1_048_576  # Excel's own limit; a file claiming a higher row number stops here
_HEADER_SEARCH_ROWS = 15
_MAX_BALANCE = Decimal("9999999.99")

_UNREADABLE = "This file couldn't be read. Open it in Excel, save it as .xlsx and try again."
_NOT_XLSX = "This isn't an Excel .xlsx file. In Excel choose Save As, then Excel Workbook (.xlsx)."


class ImportFileError(ValueError):
    """The file as a whole can't be used. The message is shown to the person who uploaded it."""


@dataclass
class Issue:
    row: int  # 0 means the file as a whole
    column: str
    message: str


@dataclass
class StudentRow:
    row: int  # the row number Excel shows
    admission_number: str
    full_name: str
    class_name: str | None = None
    date_of_birth: datetime | None = None
    parent_name: str | None = None
    parent_phone: str | None = None  # E.164
    parent_email: str | None = None
    relationship: str = "guardian"
    opening_balance: Decimal = Decimal("0")


@dataclass
class ParsedFile:
    rows: list[StudentRow] = field(default_factory=list)  # only rows with no errors of their own
    row_count: int = 0  # every row with something in it
    errors: list[Issue] = field(default_factory=list)
    ignored_columns: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _Field:
    key: str
    title: str
    width: int
    example: str
    help: str
    aliases: tuple[str, ...]


FIELDS = (
    _Field("admission_number", "Admission number", 18, "0457", "Required. Each student needs a different one.",
           ("admissionno", "admno", "adm", "admission", "regno", "registrationnumber")),
    _Field("full_name", "Student name", 30, "Amani Otieno", "Required.",
           ("fullname", "name", "studentfullname", "studentsname", "learnername", "pupilname", "student", "learner")),
    _Field("class_name", "Grade", 14, "Grade 4", "Leave blank if the student has no grade yet.",
           ("class", "form", "gradeclass", "classgrade", "classname")),
    _Field("date_of_birth", "Date of birth", 15, "25/03/2016", "Day first: 25/03/2016.", ("dob", "birthdate")),
    _Field("parent_name", "Parent name", 28, "Wanjiru Otieno", "Fill in the name and phone together, or leave both blank.",
           ("guardianname", "parentguardianname", "parentfullname", "parentsname", "parent", "guardian")),
    _Field("parent_phone", "Parent phone", 18, "0712345678", "One mobile number. Parents are matched by it when they sign up.",
           ("guardianphone", "parentphonenumber", "phonenumber", "phone", "mobile", "mobilenumber", "contact", "telephone")),
    _Field("parent_email", "Parent email", 28, "wanjiru@example.com", "Optional.",
           ("guardianemail", "email", "emailaddress")),
    _Field("relationship", "Relationship", 14, "mother", "mother, father or guardian. Blank means guardian.",
           ("relation", "relationshiptostudent")),
    _Field("opening_balance", "Opening balance", 17, "4500",
           "Fees still owed from before Ledgr. Leave blank if nothing is owed.",
           ("balance", "feebalance", "balancebroughtforward", "balancebf", "balbf", "arrears", "openingbalancekes")),
)
_TITLES = {f.key: f.title for f in FIELDS}
_REQUIRED = ("admission_number", "full_name")


def _header_key(value) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


_BY_HEADER = {alias: f.key for f in FIELDS for alias in (_header_key(f.title), *f.aliases)}


# --- the template -----------------------------------------------------------------------------------------------------


def build_template() -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Students"
    # Text columns, or Excel turns 0457 into 457 and 0712... into 712...
    formats = {"date_of_birth": "DD/MM/YYYY", "opening_balance": "#,##0.00"}
    for col, f in enumerate(FIELDS, start=1):
        letter = get_column_letter(col)
        _heading(sheet.cell(row=1, column=col, value=f.title))
        sheet.column_dimensions[letter].width = f.width
        sheet.column_dimensions[letter].number_format = formats.get(f.key, "@")
        if f.key == "relationship":
            choices = DataValidation(type="list", formula1='"mother,father,guardian"', allow_blank=True, showErrorMessage=False)
            choices.add(f"{letter}2:{letter}{MAX_STUDENTS + 1}")
            sheet.add_data_validation(choices)
    sheet.row_dimensions[1].height = 24
    sheet.freeze_panes = "A2"

    # The example lives on its own sheet, so nobody imports it by forgetting to delete it.
    guide = workbook.create_sheet("How to fill this in")
    guide.append(["Fill in the Students sheet, one student per row. Keep the headings in the first row."])
    guide.append([f"Up to {MAX_STUDENTS:,} students per file. Ledgr shows you what it found before anything is saved."])
    guide.append([])
    guide.append(["Column", "Example", "What to enter"])
    for f in FIELDS:
        guide.append([f.title, f.example, f.help])
    guide["A1"].font = Font(bold=True, color=INK_900)
    guide["A2"].font = Font(color=INK_600)
    for cell in guide[4]:
        _heading(cell)
    for letter, width in (("A", 20), ("B", 24), ("C", 70)):
        guide.column_dimensions[letter].width = width

    out = io.BytesIO()
    workbook.save(out)
    return out.getvalue()


def _heading(cell) -> None:
    cell.font = Font(bold=True, color="FFFFFF")
    cell.fill = PatternFill("solid", fgColor=INK_900)
    cell.alignment = Alignment(vertical="center")


# --- reading a file ---------------------------------------------------------------------------------------------------


def read_students(content: bytes) -> ParsedFile:
    """Raises ImportFileError when the file can't be used at all; otherwise every problem is in `.errors`."""
    _check_archive(content)
    try:
        workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True, keep_links=False)
        try:
            for sheet in workbook.worksheets:
                parsed = _read_sheet(sheet)
                if parsed is not None:
                    return parsed
        finally:
            workbook.close()
    except ImportFileError:
        raise
    except Exception as exc:  # openpyxl raises many different types for a damaged file
        raise ImportFileError(_UNREADABLE) from exc
    raise ImportFileError('No sheet has the headings "Admission number" and "Student name". Use the template, or add those headings.')


def _check_archive(content: bytes) -> None:
    if len(content) > MAX_FILE_BYTES:
        raise ImportFileError(f"This file is over {MAX_FILE_BYTES // (1024 * 1024)} MB. Split it into smaller files.")
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            entries = archive.infolist()
    except zipfile.BadZipFile as exc:
        raise ImportFileError(_NOT_XLSX) from exc
    if not any(entry.filename == "[Content_Types].xml" for entry in entries):
        raise ImportFileError(_NOT_XLSX)
    # zipfile never reads past an entry's declared size, so this total is a real ceiling on memory.
    if sum(entry.file_size for entry in entries) > MAX_UNZIPPED_BYTES:
        raise ImportFileError("This file holds too much data. Copy just the student list into the template.")


def _read_sheet(sheet) -> ParsedFile | None:
    """None when this sheet has no student headings."""
    sheet.reset_dimensions()  # the size a file declares can be wrong; read what is really there
    columns: dict[str, int] | None = None
    parsed = ParsedFile()
    first_row: dict[str, int] = {}  # admission number -> the first row that has it
    cells = sheet.iter_rows(max_row=_MAX_SHEET_ROWS, max_col=_MAX_COLUMNS, values_only=True)
    for number, values in enumerate(cells, start=1):
        if columns is None:
            if number > _HEADER_SEARCH_ROWS:
                return None
            columns = _find_columns(values, parsed)
            continue
        if all(v is None or (isinstance(v, str) and not v.strip()) for v in values):
            continue
        parsed.row_count += 1
        if parsed.row_count > MAX_STUDENTS:
            raise ImportFileError(f"This file has more than {MAX_STUDENTS:,} students. Split it into smaller files.")
        row = _read_row(number, {key: values[index] for key, index in columns.items()}, first_row, parsed.errors)
        if row:
            parsed.rows.append(row)
    return parsed if columns is not None else None


def _find_columns(values: tuple, parsed: ParsedFile) -> dict[str, int] | None:
    found: dict[str, int] = {}
    ignored: list[str] = []
    repeated: str | None = None
    for index, value in enumerate(values):
        header = _header_key(value)
        if not header:
            continue
        key = _BY_HEADER.get(header)
        if key is None:
            ignored.append(str(value).strip()[:60])
        elif key in found:
            repeated = _TITLES[key]
        else:
            found[key] = index
    if any(key not in found for key in _REQUIRED):
        return None
    if repeated:
        raise ImportFileError(f'Two columns look like "{repeated}". Keep one and rename or delete the other.')
    parsed.ignored_columns = ignored
    return found


def _read_row(number: int, raw: dict, first_row: dict[str, int], errors: list[Issue]) -> StudentRow | None:
    before = len(errors)

    def read(key: str, parse):
        try:
            return parse(raw.get(key))
        except ValueError as exc:
            errors.append(Issue(number, _TITLES[key], str(exc)))
            return None

    admission_number = read("admission_number", lambda v: _text(v, 1, 50, "Enter an admission number."))
    full_name = read("full_name", lambda v: _text(v, 2, 150, "Enter the student's name."))
    class_name = read("class_name", lambda v: _text(v, 1, 150))
    date_of_birth = read("date_of_birth", _birth_date)
    parent_name = read("parent_name", lambda v: _text(v, 2, 150))
    parent_phone = read("parent_phone", _phone)
    parent_email = read("parent_email", _email)
    relationship = read("relationship", lambda v: _text(v, 2, 40))
    opening_balance = read("opening_balance", _money)

    if admission_number:
        # Ignoring case, because parents and M-Pesa payments find a student by this number.
        earlier = first_row.setdefault(admission_number.lower(), number)
        if earlier != number:
            errors.append(Issue(number, _TITLES["admission_number"], f"{admission_number} is also on row {earlier}."))
    if not any(e.column.startswith("Parent") for e in errors[before:]):
        if parent_phone and not parent_name:
            errors.append(Issue(number, _TITLES["parent_name"], "Add the parent's name to go with the phone number."))
        elif (parent_name or parent_email) and not parent_phone:
            errors.append(Issue(number, _TITLES["parent_phone"], "Add the parent's phone number, or clear the parent's details."))
    if len(errors) > before:
        return None
    return StudentRow(
        row=number,
        admission_number=admission_number,
        full_name=full_name,
        class_name=class_name,
        date_of_birth=date_of_birth,
        parent_name=parent_name,
        parent_phone=parent_phone,
        parent_email=parent_email,
        relationship=(relationship or "guardian").lower(),
        opening_balance=opening_balance or Decimal("0"),
    )


# --- one cell at a time: the clean value, None for blank, or a ValueError carrying the message to show ---------------

_EXCEL_ERRORS = {"#N/A", "#REF!", "#VALUE!", "#NAME?", "#DIV/0!", "#NUM!", "#NULL!"}
_email_rule = TypeAdapter(EmailStr)


def _plain(value) -> str:
    """Cell contents as typed. Excel stores 457 as a number, sometimes as 457.0."""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    # Also turns line breaks and non-breaking spaces into one ordinary space. Postgres can't store a NUL.
    text = " ".join(str(value).replace("\x00", "").split())
    if text in _EXCEL_ERRORS:
        raise ValueError(f"This cell has an Excel error ({text}).")
    return text


def _text(value, shortest: int, longest: int, required: str | None = None) -> str | None:
    if isinstance(value, date):  # datetime is a date too
        raise ValueError("Excel turned this into a date. Format the column as Text and type it again.")
    text = _plain(value)
    if not text:
        if required:
            raise ValueError(required)
        return None
    if len(text) < shortest:
        raise ValueError(f"Too short (at least {shortest} characters).")
    if len(text) > longest:
        raise ValueError(f"Too long (at most {longest} characters).")
    return text


def _phone(value) -> str | None:
    text = _plain(value)
    if not text:
        return None
    phone = normalize_phone(text)
    if phone and phone.startswith("+254"):
        if re.fullmatch(r"\+254[17]\d{8}", phone):
            return phone
    elif phone and text.startswith(("+", "00")):
        return phone  # a foreign number, written with its country code
    raise ValueError("Not a valid mobile number. Enter one number, like 0712345678.")


def _email(value) -> str | None:
    text = _plain(value)
    if not text:
        return None
    try:
        return normalize_email(_email_rule.validate_python(text))
    except ValidationError as exc:
        raise ValueError("Not a valid email address.") from exc


def _birth_date(value) -> datetime | None:
    if isinstance(value, datetime):
        day = value.date()
    elif isinstance(value, date):
        day = value
    else:
        text = _plain(value)
        if not text:
            return None
        day = _parse_day_first(text)
    tomorrow = (datetime.now(timezone.utc) + timedelta(days=1)).date()
    if not date(1900, 1, 1) < day <= tomorrow:
        raise ValueError("This date of birth can't be right.")
    return datetime(day.year, day.month, day.day, tzinfo=timezone.utc)


def _parse_day_first(text: str) -> date:
    for pattern in ("%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%Y-%m-%d", "%d %b %Y", "%d %B %Y"):
        try:
            return datetime.strptime(text, pattern).date()
        except ValueError:
            continue
    raise ValueError("Not a date. Enter it day first, like 25/03/2016.")


def _money(value) -> Decimal | None:
    if isinstance(value, (bool, date)):
        raise ValueError("Not an amount.")
    if isinstance(value, (int, float)):
        amount = Decimal(str(value))
    else:
        text = re.sub(r"(?i)^(kes|kshs?)\.?\s*|\s*(/=|/-)$", "", _plain(value))
        if text in ("", "-"):
            return None
        if not re.fullmatch(r"-?(\d{1,3}(,\d{3})+|\d+)(\.\d{1,2})?", text, re.ASCII):
            raise ValueError("Not an amount. Enter numbers only, like 4500.")
        amount = Decimal(text.replace(",", ""))
    if amount < 0:
        raise ValueError("Opening balances can't be negative. Leave it blank and record the credit as a payment.")
    if amount > _MAX_BALANCE:
        raise ValueError("This amount is too large.")
    return amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
