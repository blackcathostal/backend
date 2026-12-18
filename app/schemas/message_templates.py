from datetime import datetime

from pydantic import BaseModel, Field


class MessageTemplateOut(BaseModel):
    id: int
    channel: str
    code: str
    name: str
    trigger_event: str = ""
    subject: str = ""
    body_text: str = ""
    body_html: str = ""
    whatsapp_meta_template_name: str = ""
    whatsapp_template_language: str = "es"
    variables_hint: str = ""
    sort_order: int = 0
    is_active: bool = True
    created_at: datetime | None = None
    updated_at: datetime | None = None

    model_config = {"from_attributes": True}


class MessageTemplateCreate(BaseModel):
    channel: str = Field(pattern="^(whatsapp|email)$")
    code: str = Field(min_length=2, max_length=80)
    name: str = Field(min_length=1, max_length=160)
    trigger_event: str = ""
    subject: str = ""
    body_text: str = ""
    body_html: str = ""
    whatsapp_meta_template_name: str = ""
    whatsapp_template_language: str = "es"
    variables_hint: str = ""
    sort_order: int = 0
    is_active: bool = True


class MessageTemplateUpdate(BaseModel):
    code: str | None = Field(default=None, min_length=2, max_length=80)
    name: str | None = Field(default=None, min_length=1, max_length=160)
    trigger_event: str | None = None
    subject: str | None = None
    body_text: str | None = None
    body_html: str | None = None
    whatsapp_meta_template_name: str | None = None
    whatsapp_template_language: str | None = None
    variables_hint: str | None = None
    sort_order: int | None = None
    is_active: bool | None = None


class MessageTemplateListOut(BaseModel):
    items: list[MessageTemplateOut] = Field(default_factory=list)
    count: int = 0
