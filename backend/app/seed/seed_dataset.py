"""Idempotent dataset seeder for Twiggy Genie.

Seeds ``restaurants`` and ``dishes`` from ``dataset/restaurants.json`` and
``dataset/dishes.json`` using ``ON CONFLICT (id) DO UPDATE``.

Rules:
- Preserves exact original IDs (R001..R120, D0001..D3000).
- Never deduplicates dishes (keeps all 3,000 rows, including identical clones).
- Preserves raw restaurant descriptions (including prompt-injection examples).
- Never reads or seeds ``intents.json`` (evaluation only).

Run from backend/:
    python -m app.seed.seed_dataset
"""

from __future__ import annotations

import json
import math
from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models import Dish, Restaurant
from app.db.session import get_session_factory


class RestaurantSeedRecord(BaseModel):
    """Validation schema for one record in dataset/restaurants.json."""

    id: str = Field(min_length=1, max_length=16)
    name: str = Field(min_length=1, max_length=120)
    city: str = Field(min_length=1, max_length=64)
    cuisine: str = Field(min_length=1, max_length=64)
    description: str = Field(min_length=1)
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)
    rating: Decimal = Field(ge=Decimal("0"), le=Decimal("5"))
    open_hours: str = Field(min_length=1, max_length=16)
    is_open: bool
    price_band: int = Field(ge=1, le=4)

    @field_validator("lat", "lng")
    @classmethod
    def _ensure_finite(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("Coordinate must be finite.")
        return value


class DishSeedRecord(BaseModel):
    """Validation schema for one record in dataset/dishes.json."""

    id: str = Field(min_length=1, max_length=16)
    restaurant_id: str = Field(min_length=1, max_length=16)
    name: str = Field(min_length=1, max_length=160)
    veg_type: Literal["veg", "egg", "nonveg"]
    jain_friendly: bool
    # Actual dataset uses 0..5 (430 dishes have spice_level=0).
    spice_level: int = Field(ge=0, le=5)
    allergens: list[str]
    price: int = Field(gt=0)
    prep_minutes: int = Field(gt=0)
    rating: Decimal = Field(ge=Decimal("0"), le=Decimal("5"))


def load_seed_records(
    dataset_dir: Path,
) -> tuple[list[RestaurantSeedRecord], list[DishSeedRecord]]:
    """Load and validate restaurants.json and dishes.json (ignores intents.json)."""
    restaurants_path = dataset_dir / "restaurants.json"
    dishes_path = dataset_dir / "dishes.json"

    raw_restaurants = json.loads(restaurants_path.read_text(encoding="utf-8"))
    raw_dishes = json.loads(dishes_path.read_text(encoding="utf-8"))

    restaurants = [RestaurantSeedRecord.model_validate(item) for item in raw_restaurants]
    dishes = [DishSeedRecord.model_validate(item) for item in raw_dishes]

    # Verify referential integrity before touching the database.
    restaurant_ids = {r.id for r in restaurants}
    orphan_ids = [d.id for d in dishes if d.restaurant_id not in restaurant_ids]
    if orphan_ids:
        raise ValueError(f"Dishes reference unknown restaurant_id: {orphan_ids[:10]}")

    return restaurants, dishes


def _dialect_insert(session: Session, model: type[Restaurant] | type[Dish]):
    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        return pg_insert(model)
    if dialect == "sqlite":
        return sqlite_insert(model)
    raise ValueError(f"Unsupported dialect for upsert seeding: {dialect}")


def seed_database(session: Session, dataset_dir: Path | None = None) -> dict[str, int]:
    """Idempotently upsert restaurants and dishes; never touches intents.json."""
    target_dir = dataset_dir or get_settings().resolved_dataset_dir
    restaurants, dishes = load_seed_records(target_dir)

    restaurant_rows = [r.model_dump() for r in restaurants]
    r_stmt = _dialect_insert(session, Restaurant).values(restaurant_rows)
    r_update_cols = {
        col.name: getattr(r_stmt.excluded, col.name)
        for col in Restaurant.__table__.columns
        if col.name != "id"
    }
    session.execute(r_stmt.on_conflict_do_update(index_elements=["id"], set_=r_update_cols))

    # Batch dish upserts in chunks to stay comfortably below parameter limits.
    dish_rows = [d.model_dump() for d in dishes]
    chunk_size = 500
    for start in range(0, len(dish_rows), chunk_size):
        chunk = dish_rows[start : start + chunk_size]
        d_stmt = _dialect_insert(session, Dish).values(chunk)
        d_update_cols = {
            col.name: getattr(d_stmt.excluded, col.name)
            for col in Dish.__table__.columns
            if col.name != "id"
        }
        session.execute(d_stmt.on_conflict_do_update(index_elements=["id"], set_=d_update_cols))

    session.commit()

    restaurant_count = session.scalar(select(func.count()).select_from(Restaurant)) or 0
    dish_count = session.scalar(select(func.count()).select_from(Dish)) or 0
    return {
        "restaurants_upserted": len(restaurant_rows),
        "dishes_upserted": len(dish_rows),
        "restaurants_total": int(restaurant_count),
        "dishes_total": int(dish_count),
    }


def main() -> None:
    session_factory = get_session_factory()
    with session_factory() as session:
        result = seed_database(session)
    print(
        "Seed complete: "
        f"restaurants={result['restaurants_total']} "
        f"(upserted {result['restaurants_upserted']}), "
        f"dishes={result['dishes_total']} "
        f"(upserted {result['dishes_upserted']})"
    )


if __name__ == "__main__":
    main()
