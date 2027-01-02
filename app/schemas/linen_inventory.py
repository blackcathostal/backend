from datetime import date

from pydantic import BaseModel, Field


class LinenInventoryLineOut(BaseModel):
    linen_item_id: int
    code: str = ""
    name: str = ""
    category: str = ""
    previous_quantity: int | None = None
    quantity: int | None = None


class LinenInventoryOut(BaseModel):
    counted_on: date
    previous_counted_on: date | None = None
    dates: list[date] = Field(default_factory=list)
    lines: list[LinenInventoryLineOut] = Field(default_factory=list)


class LinenInventoryLineIn(BaseModel):
    linen_item_id: int
    quantity: int = 0


class LinenInventoryUpdate(BaseModel):
    counted_on: date
    lines: list[LinenInventoryLineIn] = Field(default_factory=list)


class LinenItemOut(BaseModel):
    id: int
    code: str = ""
    name: str = ""
    category: str = ""
    sort_order: int = 0
    is_active: bool = True


class LinenItemIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    category: str = Field(min_length=1, max_length=80)
    sort_order: int | None = None
    is_active: bool = True


class LinenInventoryCountSummary(BaseModel):
    counted_on: date
    item_count: int = 0
    total_quantity: int = 0


class LinenInventoryWeekDiffOut(BaseModel):
    counted_on: date
    previous_counted_on: date | None = None
    item_count: int = 0
    total_quantity: int = 0
    previous_total_quantity: int | None = None
    difference: int | None = None
    trend: str = "none"
    increased_count: int = 0
    decreased_count: int = 0
    unchanged_count: int = 0


class LinenInventoryItemDiffOut(BaseModel):
    linen_item_id: int
    name: str = ""
    category: str = ""
    previous_quantity: int | None = None
    quantity: int | None = None
    difference: int | None = None
    trend: str = "none"


class LinenInventoryReportOut(BaseModel):
    counted_on: date | None = None
    previous_counted_on: date | None = None
    from_counted_on: date | None = None
    to_counted_on: date | None = None
    available_dates: list[date] = Field(default_factory=list)
    weeks: list[LinenInventoryWeekDiffOut] = Field(default_factory=list)
    lines: list[LinenInventoryItemDiffOut] = Field(default_factory=list)
    total_quantity: int = 0
    previous_total_quantity: int | None = None
    difference: int | None = None
    trend: str = "none"
    increased_count: int = 0
    decreased_count: int = 0
    unchanged_count: int = 0
