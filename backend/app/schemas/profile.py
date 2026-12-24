"""Pydantic schemas for user profiles and delivery addresses."""

from __future__ import annotations

import math
import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator

from app.core.cities import normalize_city

_DIET_ALIASES: dict[str, str] = {
    "veg": "veg",
    "vegetarian": "veg",
    "egg": "egg",
    "eggetarian": "egg",
    "eggitarian": "egg",
    "nonveg": "nonveg",
    "non-veg": "nonveg",
    "non_veg": "nonveg",
    "jain": "jain",
}


def normalize_diet(value: object) -> object:
    """Normalize common diet aliases (e.g., 'eggetarian' -> 'egg') before Literal validation."""
    if isinstance(value, str):
        key = value.strip().lower()
        return _DIET_ALIASES.get(key, key)
    return value


DietType = Annotated[Literal["veg", "egg", "nonveg", "jain"], BeforeValidator(normalize_diet)]


def normalize_allergens(values: list[str]) -> list[str]:
    """Lowercase, trim, deduplicate, and validate allergen tags."""
    if len(values) > 20:
        raise ValueError("At most 20 allergens may be specified.")
    seen: set[str] = set()
    cleaned: list[str] = []
    for item in values:
        tag = item.strip().lower()
        if not tag:
            continue
        if len(tag) > 32:
            raise ValueError("Allergen tag must be 32 characters or fewer.")
        if tag not in seen:
            seen.add(tag)
            cleaned.append(tag)
    return cleaned


class AddressView(BaseModel):
    """Public delivery address representation."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    label: str
    address_line: str
    city: str
    lat: float
    lng: float
    is_default: bool
    created_at: datetime


class AddressCreateRequest(BaseModel):
    """Create a new saved delivery address."""

    label: str = Field(min_length=1, max_length=64)
    address_line: str = Field(min_length=3, max_length=500)
    city: str = Field(min_length=1, max_length=64)
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)
    is_default: bool = False

    @field_validator("city")
    @classmethod
    def _clean_city(cls, value: str) -> str:
        return normalize_city(value)

    @field_validator("label", "address_line")
    @classmethod
    def _strip_text(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field cannot be blank.")
        return cleaned

    @field_validator("lat", "lng")
    @classmethod
    def _ensure_finite(cls, value: float | None) -> float | None:
        if value is not None and not math.isfinite(value):
            raise ValueError("Coordinate must be finite.")
        return value


class AddressUpdateRequest(BaseModel):
    """Update fields on an existing user-owned delivery address."""

    label: str | None = Field(default=None, min_length=1, max_length=64)
    address_line: str | None = Field(default=None, min_length=3, max_length=500)
    city: str | None = Field(default=None, min_length=1, max_length=64)
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)
    is_default: bool | None = None

    @field_validator("city")
    @classmethod
    def _clean_city(cls, value: str | None) -> str | None:
        return normalize_city(value) if value is not None else None

    @field_validator("label", "address_line")
    @classmethod
    def _strip_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field cannot be blank.")
        return cleaned

    @field_validator("lat", "lng")
    @classmethod
    def _ensure_finite(cls, value: float | None) -> float | None:
        if value is not None and not math.isfinite(value):
            raise ValueError("Coordinate must be finite.")
        return value


class UserProfileView(BaseModel):
    """Authenticated user profile (never exposes password_hash)."""

    id: uuid.UUID
    email: str
    full_name: str
    diet: DietType
    allergens: list[str]
    city: str
    budget: int | None
    is_eval_user: bool
    default_address: AddressView | None = None
    created_at: datetime
    updated_at: datetime


class ProfileUpdateRequest(BaseModel):
    """Update authenticated user's profile and safety preferences."""

    full_name: str | None = Field(default=None, min_length=1, max_length=120)
    diet: DietType | None = None
    allergens: list[str] | None = None
    city: str | None = Field(default=None, min_length=1, max_length=64)
    budget: int | None = Field(default=None, gt=0)

    @field_validator("full_name")
    @classmethod
    def _clean_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Full name cannot be blank.")
        return cleaned

    @field_validator("allergens")
    @classmethod
    def _clean_allergens(cls, value: list[str] | None) -> list[str] | None:
        return normalize_allergens(value) if value is not None else None

    @field_validator("city")
    @classmethod
    def _clean_city(cls, value: str | None) -> str | None:
        return normalize_city(value) if value is not None else None
