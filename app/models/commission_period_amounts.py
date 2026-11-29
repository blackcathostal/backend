from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class CommissionPeriodAmounts(Base):
    """
    Monthly OTA commission fees downloaded from FNS Informes/Comisiones.

    Populated when Actualizar Recibidas runs (12-month window).
    EERR reads these rows from DB — no live FNS call at report time.
    """

    __tablename__ = "commission_period_amounts"
    __table_args__ = (
        UniqueConstraint(
            "period",
            "accounting_account_id",
            "channel",
            name="uq_commission_period_account_channel",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    period: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    accounting_account_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("accounting_accounts.id"),
        nullable=False,
        index=True,
    )
    channel: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    amount: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    accounting_account = relationship("AccountingAccounts")
