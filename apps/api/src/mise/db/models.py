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
    plan_generations: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    llm_input_tokens: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    llm_output_tokens: Mapped[int] = mapped_column(Integer, server_default=text("0"))


# --- Ingredients and recipes (SSD section 3). The enum types already exist in the database,
# so create_type=False; tables are created only by supabase/migrations, never from these models.

_ingredient_category = ENUM(
    "produce", "meat_seafood", "dairy_eggs", "bakery", "pantry_dry", "canned_jarred",
    "spices", "frozen", "condiments", "beverages", "other",
    name="ingredient_category", create_type=False,
)  # fmt: skip
_unit_kind = ENUM("mass", "volume", "count", name="unit_kind", create_type=False)
_source_type = ENUM("video", "url", "manual", "ai", name="source_type", create_type=False)
_platform = ENUM(
    "tiktok", "instagram", "facebook", "youtube", "web", "other",
    name="platform", create_type=False,
)  # fmt: skip


class Ingredient(Base):
    """Canonical catalog. Global and read-only: the API never writes this table."""

    __tablename__ = "ingredients"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    aliases: Mapped[list[str]] = mapped_column(ARRAY(Text))
    category: Mapped[str] = mapped_column(_ingredient_category)
    default_unit: Mapped[str | None] = mapped_column(Text)
    unit_kind: Mapped[str | None] = mapped_column(_unit_kind)
    grams_per_unit: Mapped[Decimal | None] = mapped_column(Numeric)
    package_size: Mapped[Decimal | None] = mapped_column(Numeric)
    package_unit: Mapped[str | None] = mapped_column(Text)
    allergens: Mapped[list[str]] = mapped_column(ARRAY(Text))
    shelf_life_days: Mapped[int | None] = mapped_column(SmallInteger)
    is_staple: Mapped[bool] = mapped_column(Boolean)


class PantryItem(Base):
    __tablename__ = "pantry_items"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    ingredient_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    # null = "have some" (treated as covering one recipe's need)
    qty: Mapped[Decimal | None] = mapped_column(Numeric(10, 3))
    unit: Mapped[str | None] = mapped_column(Text)
    expires_on: Mapped[date | None] = mapped_column(Date)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Recipe(Base):
    __tablename__ = "recipes"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    title: Mapped[str] = mapped_column(Text)
    source_type: Mapped[str] = mapped_column(_source_type, server_default=text("'manual'"))
    source_url: Mapped[str | None] = mapped_column(Text)
    source_url_hash: Mapped[str | None] = mapped_column(CHAR(64))
    platform: Mapped[str | None] = mapped_column(_platform)
    author_handle: Mapped[str | None] = mapped_column(Text)
    servings: Mapped[int | None] = mapped_column(SmallInteger)
    cuisine: Mapped[str | None] = mapped_column(Text)
    flavor_tags: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    texture_tags: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    cook_minutes: Mapped[int | None] = mapped_column(SmallInteger)
    yields_leftovers: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    leftover_servings: Mapped[int | None] = mapped_column(SmallInteger)
    leftover_base_tag: Mapped[str | None] = mapped_column(Text)
    consumes_leftover_tag: Mapped[str | None] = mapped_column(Text)
    image_path: Mapped[str | None] = mapped_column(Text)
    extraction_confidence: Mapped[float | None] = mapped_column(Float)
    notes: Mapped[str | None] = mapped_column(Text)
    est_cost_cents: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RecipeIngredient(Base):
    __tablename__ = "recipe_ingredients"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    recipe_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    ingredient_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    raw_text: Mapped[str | None] = mapped_column(Text)
    qty: Mapped[Decimal | None] = mapped_column(Numeric(10, 3))
    unit: Mapped[str | None] = mapped_column(Text)
    prep_note: Mapped[str | None] = mapped_column(Text)
    optional: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    position: Mapped[int | None] = mapped_column(SmallInteger)


class RecipeStep(Base):
    __tablename__ = "recipe_steps"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    recipe_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    position: Mapped[int | None] = mapped_column(SmallInteger)
    text: Mapped[str] = mapped_column(Text)
    timer_seconds: Mapped[int | None] = mapped_column(Integer)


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


_plan_status = ENUM(
    "draft", "generating", "ready", "active", "archived", "infeasible",
    name="plan_status", create_type=False,
)  # fmt: skip


class MealPlan(Base):
    __tablename__ = "meal_plans"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    week_start: Mapped[date] = mapped_column(Date)
    budget_cents: Mapped[int | None] = mapped_column(Integer)
    total_est_cents: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(_plan_status, server_default=text("'draft'"))
    solver: Mapped[str | None] = mapped_column(Text)
    relaxed_constraints: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    explanation: Mapped[str | None] = mapped_column(Text)
    variety_score: Mapped[float | None] = mapped_column(Float)
    job_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    notes_source: Mapped[str | None] = mapped_column(Text)
    infeasible_reason: Mapped[str | None] = mapped_column(Text)
    min_feasible_budget_cents: Mapped[int | None] = mapped_column(Integer)
    feasible_budget_cents: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PlanMeal(Base):
    __tablename__ = "plan_meals"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    plan_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    day: Mapped[int] = mapped_column(SmallInteger)
    slot: Mapped[str] = mapped_column(Text, server_default=text("'dinner'"))
    recipe_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    servings: Mapped[int | None] = mapped_column(SmallInteger)
    is_leftover_of: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    transformation_note: Mapped[str | None] = mapped_column(Text)
    est_cost_cents: Mapped[int | None] = mapped_column(Integer)
    locked: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
