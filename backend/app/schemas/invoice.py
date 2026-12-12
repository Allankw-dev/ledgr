from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, Field


class GenerateInvoiceRequest(BaseModel):
    student_id: str = Field(max_length=64)
    term_id: str = Field(max_length=64)
    due_date: datetime


class BulkGenerateRequest(BaseModel):
    term_id: str = Field(max_length=64)
    class_id: str | None = Field(default=None, max_length=64)  # a single grade (kept for older clients)
    # One or more grades. Empty/omitted (and no class_id) = every active student in the school.
    class_ids: list[str] = Field(default_factory=list, max_length=100)
    due_date: datetime

    def target_class_ids(self) -> list[str]:
        return list(dict.fromkeys([*self.class_ids, *([self.class_id] if self.class_id else [])]))


class BulkGenerateResult(BaseModel):
    created: int
    skipped: int
    errors: list[dict]


class InvoiceResponse(BaseModel):
    id: str
    student_id: str
    term_id: str
    total_amount: Decimal
    amount_paid: Decimal
    due_date: datetime
    status: str

    class Config:
        from_attributes = True


class InvoiceListItem(InvoiceResponse):
    """Same as InvoiceResponse but with the student/class names already
    joined in, so a paginated list page doesn't also need to fetch every
    student just to display who each invoice belongs to."""

    student_name: str
    class_name: str
    has_active_payment_plan: bool = False
    # A voided invoice nobody has replaced yet, for a student still at the school.
    can_replace: bool = False


class UpdateInvoiceRequest(BaseModel):
    # Deliberately narrow: due_date is the one field safe to correct after
    # the fact without touching money already recorded against the invoice.
    # Amount/items aren't editable here — void and reissue instead if those
    # are wrong, so amount_paid can never end up out of sync with reality.
    due_date: datetime
