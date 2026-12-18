from datetime import date, datetime

from pydantic import BaseModel, Field


class GoogleReviewInviteSettingsOut(BaseModel):
    id: int = 1
    enabled: bool = False
    whatsapp_template_name: str = ""
    whatsapp_template_language: str = "es"
    message_template: str = ""
    send_after_hours: int = 2
    write_review_url: str = ""
    whatsapp_ready: bool = False
    whatsapp_ready_detail: str = ""
    resolved_write_review_url: str = ""
    updated_at: datetime | None = None

    model_config = {"from_attributes": True}


class GoogleReviewInviteSettingsUpdate(BaseModel):
    enabled: bool | None = None
    whatsapp_template_name: str | None = None
    whatsapp_template_language: str | None = None
    message_template: str | None = None
    send_after_hours: int | None = Field(default=None, ge=0, le=168)
    write_review_url: str | None = None


class GoogleReviewInviteLogOut(BaseModel):
    id: int
    booking_id: str
    fns_id: str
    checkout_date: date
    guest_first_name: str
    guest_last_name: str
    guest_phone: str
    write_review_url: str
    message_preview: str
    status: str
    error_message: str
    whatsapp_message_id: str
    sent_at: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    model_config = {"from_attributes": True}


class GoogleReviewInviteLogsResult(BaseModel):
    items: list[GoogleReviewInviteLogOut] = Field(default_factory=list)
    total: int = 0


class GoogleReviewInviteRunBody(BaseModel):
    """Manual run. Never sends WhatsApp unless Cloud API + template are ready."""

    checkout_date: date | None = None
    # When True, queue rows even if the master switch is off (still no send).
    force_queue: bool = True
    # When True, only discover and report without writing new log rows.
    dry_run: bool = False


class GoogleReviewInviteRunResult(BaseModel):
    checkout_date: date
    enabled: bool
    whatsapp_ready: bool
    discovered: int = 0
    queued: int = 0
    already_queued: int = 0
    skipped_no_phone: int = 0
    skipped_cancelled: int = 0
    send_attempted: int = 0
    send_blocked_reason: str = ""
    items: list[GoogleReviewInviteLogOut] = Field(default_factory=list)
