from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class IssuedDocumentAccountMappingsBase(BaseModel):
    identification_number: str = Field(min_length=1, max_length=80)
    company_name: str = ""
    accounting_account_id: int
    high_amount_threshold: float | None = None
    high_amount_accounting_account_id: int | None = None
    notes: str | None = None
    is_active: bool = True


class IssuedDocumentAccountMappingsCreate(IssuedDocumentAccountMappingsBase):
    pass


class IssuedDocumentAccountMappingsUpdate(BaseModel):
    identification_number: str | None = Field(default=None, min_length=1, max_length=80)
    company_name: str | None = None
    accounting_account_id: int | None = None
    high_amount_threshold: float | None = None
    high_amount_accounting_account_id: int | None = None
    notes: str | None = None
    is_active: bool | None = None


class IssuedDocumentAccountMappingsOut(IssuedDocumentAccountMappingsBase):
    model_config = ConfigDict(from_attributes=True)

    id: int
    account_code: str = ""
    account_name: str = ""
    high_amount_account_code: str = ""
    high_amount_account_name: str = ""
    created_at: datetime | None = None
    updated_at: datetime | None = None
