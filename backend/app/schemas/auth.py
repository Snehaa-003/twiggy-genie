"""Pydantic schemas for signup, login, logout, and /api/eval/token."""

from __future__ import annotations

import math
import uuid
from typing import Literal

from pydantic import BaseModel, EmailStr, Field, field_validator

from app.core.cities import normalize_city
from app.schemas.profile import AddressView, DietType, UserProfileView, normalize_allergens


class RegisterRequest(BaseModel):
    """Create a standard web user account."""

    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    full_name: str = Field(min_length=1, max_length=120)
    diet: DietType = "veg"
    allergens: list[str] = Field(default_factory=list)
    city: str = Field(default="Bengaluru", min_length=1, max_length=64)
    budget: int | None = Field(default=None, gt=0)
    address_line: str | None = Field(default=None, max_length=500)

    @field_validator("email")
    @classmethod
    def _lowercase_email(cls, value: EmailStr) -> str:
        return str(value).strip().lower()

    @field_validator("full_name")
    @classmethod
    def _clean_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Full name cannot be blank.")
        return cleaned

    @field_validator("allergens")
    @classmethod
    def _clean_allergens(cls, value: list[str]) -> list[str]:
        return normalize_allergens(value)

    @field_validator("city")
    @classmethod
    def _clean_city(cls, value: str) -> str:
        return normalize_city(value)


class LoginRequest(BaseModel):
    """Authenticate an existing web user."""

    email: EmailStr
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def _lowercase_email(cls, value: EmailStr) -> str:
        return str(value).strip().lower()


class TokenResponse(BaseModel):
    """JWT Bearer response returned on signup and login."""

    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    user: UserProfileView


class EvalTokenRequest(BaseModel):
    """Request body for POST /api/eval/token matching automated eval profiles."""

    diet: DietType = "veg"
    allergens: list[str] = Field(default_factory=list)
    city: str = Field(default="Bengaluru", min_length=1, max_length=64)
    budget: int | None = Field(default=None, gt=0)
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)

    @field_validator("allergens")
    @classmethod
    def _clean_allergens(cls, value: list[str]) -> list[str]:
        return normalize_allergens(value)

    @field_validator("city")
    @classmethod
    def _clean_city(cls, value: str) -> str:
        return normalize_city(value)

    @field_validator("lat", "lng")
    @classmethod
    def _ensure_finite(cls, value: float | None) -> float | None:
        if value is not None and not math.isfinite(value):
            raise ValueError("Coordinate must be finite.")
        return value


class EvalProfileEcho(BaseModel):
    """Echoed profile assigned to the freshly minted evaluation user."""

    diet: DietType
    allergens: list[str]
    city: str
    budget: int | None


class EvalTokenResponse(BaseModel):
    """Bearer token response returned by POST /api/eval/token.

    Exposes both ``token`` (exact challenge brief contract) and ``access_token``
    (backward-compatible OAuth-style alias) carrying the exact same JWT.
    """

    token: str
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    user_id: uuid.UUID
    profile: EvalProfileEcho
    default_address: AddressView


class LogoutResponse(BaseModel):
    """Logout acknowledgement."""

    message: str = "Logged out successfully."
