from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, EmailStr, StringConstraints


class CreateStaffRequest(BaseModel):
    full_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=150)]
    email: EmailStr
    role: Literal["BURSAR", "SCHOOL_ADMIN"]


class StaffResponse(BaseModel):
    id: str
    full_name: str
    email: str | None  # None for a teacher who signs in with a phone number only
    role: str
    is_active: bool
    last_login_at: datetime | None
    created_at: datetime
    # Filled in by create and resend: which channels the set-password link went out on.
    invite_channels: list[str] = []
