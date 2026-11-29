from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class IssuedDocumentAccountMappings(Base):
    """Maps issued-document customers (RUT) to accounting accounts."""

    __tablename__ = "issued_document_account_mappings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    identification_number: Mapped[str] = mapped_column(
        String(80), unique=True, nullable=False, index=True
    )
    company_name: Mapped[str] = mapped_column(String(180), nullable=False, default="")
    accounting_account_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("accounting_accounts.id"),
        nullable=False,
        index=True,
    )
    # Optional: when total_amount >= threshold, use high_amount_accounting_account_id.
    high_amount_threshold: Mapped[float | None] = mapped_column(Float, nullable=True)
    high_amount_accounting_account_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("accounting_accounts.id"),
        nullable=True,
        index=True,
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    accounting_account = relationship(
        "AccountingAccounts",
        foreign_keys=[accounting_account_id],
    )
    high_amount_accounting_account = relationship(
        "AccountingAccounts",
        foreign_keys=[high_amount_accounting_account_id],
    )
