"""ORM models mirroring supabase/migrations/0001_init.sql (SSD section 3)."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    CHAR,
    Boolean,
    Computed,
    Date,
    DateTime,
    Float,
    Integer,
    Numeric,
    SmallInteger,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, ENUM, JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Profile(Base):
    __tablename__ = "profiles"

    # 1:1 with auth.users, so the primary key is the user id.
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    display_name: Mapped[str | None] = mapped_column(Text)
    household_size: Mapped[int] = mapped_column(SmallInteger, server_default=text("2"))
    zip: Mapped[str | None] = mapped_column(CHAR(5))
    zip3: Mapped[str | None] = mapped_column(CHAR(3), Computed("left(zip, 3)", persisted=True))
    diet: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    allergies: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    dislikes: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID(as_uuid=True)), server_default=text("'{}'")
    )
    cuisine_prefs: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    weekly_budget_cents: Mapped[int | None] = mapped_column(Integer)
    max_cook_minutes: Mapped[int | None] = mapped_column(SmallInteger)
    units: Mapped[str] = mapped_column(Text, server_default=text("'imperial'"))
    onboarded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class UsageCounter(Base):
    __tablename__ = "usage_counters"

    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    imports: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    llm_input_tokens: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    llm_output_tokens: Mapped[int] = mapped_column(Integer, server_default=text("0"))


class Ingredient(Base):
    """Canonical catalog row. Only the columns the pricing code reads are mapped."""

    __tablename__ = "ingredients"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    package_size: Mapped[Decimal | None] = mapped_column(Numeric)
    package_unit: Mapped[str | None] = mapped_column(Text)
    is_staple: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))


_price_source = ENUM("llm", "user", "kroger", name="price_source", create_type=False)


class PriceEstimate(Base):
    """Shared regional cache. Region '000' holds the national seed."""

    __tablename__ = "price_estimates"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    ingredient_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    region: Mapped[str] = mapped_column(CHAR(3))
    unit: Mapped[str | None] = mapped_column(Text)
    unit_price_cents: Mapped[int | None] = mapped_column(Integer)
    package_price_cents: Mapped[int | None] = mapped_column(Integer)
    source: Mapped[str] = mapped_column(_price_source, server_default=text("'llm'"))
    confidence: Mapped[float | None] = mapped_column(Float)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class UserPriceOverride(Base):
    __tablename__ = "user_price_overrides"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    ingredient_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    package_price_cents: Mapped[int] = mapped_column(Integer)
    package_size: Mapped[Decimal | None] = mapped_column(Numeric)
    package_unit: Mapped[str | None] = mapped_column(Text)
    store_label: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
