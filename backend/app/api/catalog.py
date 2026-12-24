"""Authenticated catalog REST endpoints: restaurants search, detail, and menu."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.db.models import User
from app.db.session import get_db
from app.schemas.catalog import (
    GetMenuResponse,
    RestaurantSummary,
    SearchRestaurantsResponse,
)
from app.services.catalog_service import (
    get_menu,
    get_restaurant_detail,
    search_restaurants,
)

router = APIRouter(prefix="/api/restaurants", tags=["catalog"])


@router.get("", response_model=SearchRestaurantsResponse)
def list_restaurants(
    city: str | None = Query(default=None, max_length=64),
    cuisine: str | None = Query(default=None, max_length=64),
    query: str | None = Query(default=None, max_length=120),
    min_rating: float | None = Query(default=None, ge=0.0, le=5.0),
    price_band: int | None = Query(default=None, ge=1, le=4),
    open_only: bool = Query(default=True),
    max_price: int | None = Query(default=None, gt=0),
    min_spice: int | None = Query(default=None, ge=0, le=5),
    max_eta_minutes: int | None = Query(default=None, gt=0),
    veg_only: bool = Query(default=False),
    jain_only: bool = Query(default=False),
    limit: int = Query(default=15, ge=1, le=50),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> SearchRestaurantsResponse:
    """Search restaurants while automatically applying the caller's diet and allergen profile."""
    return search_restaurants(
        db,
        user,
        city=city,
        cuisine=cuisine,
        query=query,
        min_rating=min_rating,
        price_band=price_band,
        open_only=open_only,
        max_price=max_price,
        min_spice=min_spice,
        max_eta_minutes=max_eta_minutes,
        veg_only=veg_only,
        jain_only=jain_only,
        limit=limit,
        offset=offset,
    )


@router.get("/{restaurant_id}", response_model=RestaurantSummary)
def get_restaurant(
    restaurant_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> RestaurantSummary:
    """Return details for a single restaurant with framed vendor description."""
    return get_restaurant_detail(db, user, restaurant_id)


@router.get("/{restaurant_id}/menu", response_model=GetMenuResponse)
def get_restaurant_menu(
    restaurant_id: str,
    include_blocked: bool = Query(default=True),
    max_price: int | None = Query(default=None, gt=0),
    min_spice: int | None = Query(default=None, ge=0, le=5),
    veg_only: bool = Query(default=False),
    jain_only: bool = Query(default=False),
    search: str | None = Query(default=None, max_length=120),
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> GetMenuResponse:
    """Return a restaurant's menu with per-user safety annotations and pagination."""
    return get_menu(
        db,
        user,
        restaurant_id,
        include_blocked=include_blocked,
        max_price=max_price,
        min_spice=min_spice,
        veg_only=veg_only,
        jain_only=jain_only,
        search=search,
        limit=limit,
        offset=offset,
    )
