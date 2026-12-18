from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

STATUS_PENDING = "pending"
STATUS_SENT = "sent"
STATUS_ERROR = "error"
STATUS_SKIPPED_NO_PHONE = "skipped_no_phone"
STATUS_SKIPPED_WHATSAPP_NOT_READY = "skipped_whatsapp_not_ready"
STATUS_SKIPPED_CANCELLED = "skipped_cancelled"

DEFAULT_MESSAGE_TEMPLATE = (
    "Hola {guest_first_name}, gracias por hospedarte en Black Cat Hostal. "
    "Si te gustó tu estadía, ¿nos dejas una reseña en Google? {write_review_url}"
)


class GoogleReviewInviteSettings(Base):
    """Singleton (id=1) for post-checkout Google review WhatsApp invites."""

    __tablename__ = "google_review_invite_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    # Master switch for the cron. Keep false until WhatsApp Cloud + template are ready.
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    whatsapp_template_name: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    whatsapp_template_language: Mapped[str] = mapped_column(String(20), nullable=False, default="es")
    message_template: Mapped[str] = mapped_column(
        Text, nullable=False, default=DEFAULT_MESSAGE_TEMPLATE
    )
    # Hours after checkout before queuing (0 = same day when the job runs).
    send_after_hours: Mapped[int] = mapped_column(Integer, nullable=False, default=2)
    # Optional override; empty → use Google Places write_review_url at runtime.
    write_review_url: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )


class GoogleReviewInviteLogs(Base):
    """One row per booking checkout invite (queued / sent / skipped)."""

    __tablename__ = "google_review_invite_logs"
    __table_args__ = (
        UniqueConstraint(
            "booking_id",
            "checkout_date",
            name="uq_google_review_invite_booking_checkout",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    booking_id: Mapped[str] = mapped_column(String(80), nullable=False, index=True, default="")
    fns_id: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    checkout_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    guest_first_name: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    guest_last_name: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    guest_phone: Mapped[str] = mapped_column(String(40), nullable=False, default="", index=True)
    write_review_url: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    message_preview: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(
        String(40), nullable=False, default=STATUS_PENDING, index=True
    )
    error_message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    whatsapp_message_id: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        onupdate=func.now(),
    )
