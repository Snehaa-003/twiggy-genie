"""Authenticated user profile and delivery address endpoints."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.db.models import User
from app.db.session import get_db
from app.schemas.profile import (
    AddressCreateRequest,
    AddressUpdateRequest,
    AddressView,
    ProfileUpdateRequest,
    UserProfileView,
)
from app.services.user_service import (
    build_profile_view,
    create_address,
    delete_address,
    list_addresses,
    update_address,
    update_profile,
)

router = APIRouter(prefix="/api", tags=["profile", "addresses"])


@router.get("/profile", response_model=UserProfileView)
def get_profile(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> UserProfileView:
    """Return the authenticated user's profile and default address."""
    return build_profile_view(db, user)


@router.patch("/profile", response_model=UserProfileView)
def patch_profile(
    payload: ProfileUpdateRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> UserProfileView:
    """Update the authenticated user's profile and safety preferences."""
    return update_profile(db, user, payload)


@router.get("/addresses", response_model=list[AddressView])
def get_addresses(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[AddressView]:
    """List delivery addresses owned by the authenticated user."""
    return list_addresses(db, user)


@router.post("/addresses", response_model=AddressView, status_code=status.HTTP_201_CREATED)
def post_address(
    payload: AddressCreateRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> AddressView:
    """Add a delivery address for the authenticated user."""
    return create_address(db, user, payload)


@router.patch("/addresses/{address_id}", response_model=AddressView)
def patch_address(
    address_id: uuid.UUID,
    payload: AddressUpdateRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> AddressView:
    """Update an existing delivery address owned by the authenticated user."""
    return update_address(db, user, address_id, payload)


@router.delete("/addresses/{address_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_address(
    address_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response:
    """Delete a delivery address owned by the authenticated user."""
    delete_address(db, user, address_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
