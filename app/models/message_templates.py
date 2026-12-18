from datetime import datetime

from sqlalchemy import Boolean, DateTime, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

CHANNEL_WHATSAPP = "whatsapp"
CHANNEL_EMAIL = "email"


class MessageTemplates(Base):
    """Reusable WhatsApp / email templates used by automated triggers and campaigns."""

    __tablename__ = "message_templates"
    __table_args__ = (
        UniqueConstraint("channel", "code", name="uq_message_templates_channel_code"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    # whatsapp | email
    channel: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    # Stable key for triggers, e.g. google_review_invite, welcome, checkout_thanks
    code: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    # Optional trigger label for ops (same as code or freer text)
    trigger_event: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    subject: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    body_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    body_html: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # Meta Cloud API approved template name (WhatsApp only)
    whatsapp_meta_template_name: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    whatsapp_template_language: Mapped[str] = mapped_column(String(20), nullable=False, default="es")
    variables_hint: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        default="{guest_first_name}, {write_review_url}",
    )
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )
