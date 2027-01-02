from datetime import date, datetime

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Integer, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class LinenItems(Base):
    """Catalog of linen and towel pieces counted in weekly inventory."""

    __tablename__ = "linen_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    code: Mapped[str] = mapped_column(String(80), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    category: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    counts = relationship("LinenInventoryCounts", back_populates="item")


class LinenInventoryCounts(Base):
    """Quantity counted for one linen item on one inventory date."""

    __tablename__ = "linen_inventory_counts"
    __table_args__ = (
        UniqueConstraint("counted_on", "linen_item_id", name="uq_linen_inventory_date_item"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    counted_on: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    linen_item_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("linen_items.id"),
        nullable=False,
        index=True,
    )
    quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    counted_by_user_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("users.id"),
        nullable=True,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    item = relationship("LinenItems", back_populates="counts")
