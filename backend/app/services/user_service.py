"""User authentication, profile, address management, and eval-user provisioning."""

from __future__ import annotations

import secrets
import uuid

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import Settings
from app.core.cities import get_city_centroid
from app.core.errors import AppError
from app.core.security import (
    TokenPayload,
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)
from app.db.models import AuthTokenRevoked, User, UserAddress
from app.schemas.auth import (
    EvalProfileEcho,
    EvalTokenRequest,
    EvalTokenResponse,
    LoginRequest,
    RegisterRequest,
    TokenResponse,
)
from app.schemas.profile import (
    AddressCreateRequest,
    AddressUpdateRequest,
    AddressView,
    ProfileUpdateRequest,
    UserProfileView,
)

# Pre-computed dummy hash for constant-time login failure when email does not exist.
_DUMMY_PASSWORD_HASH = hash_password(secrets.token_urlsafe(32))


def get_default_address(session: Session, user_id: uuid.UUID) -> UserAddress | None:
    """Return the user's default delivery address, if any."""
    return session.scalar(
        select(UserAddress).where(
            UserAddress.user_id == user_id,
            UserAddress.is_default.is_(True),
        )
    )


def build_profile_view(session: Session, user: User) -> UserProfileView:
    """Build safe public UserProfileView (never exposes password_hash)."""
    default_addr = get_default_address(session, user.id)
    return UserProfileView(
        id=user.id,
        email=user.email,
        full_name=user.full_name,
        diet=user.diet,
        allergens=list(user.allergens or []),
        city=user.city,
        budget=user.budget,
        is_eval_user=user.is_eval_user,
        default_address=AddressView.model_validate(default_addr) if default_addr else None,
        created_at=user.created_at,
        updated_at=user.updated_at,
    )


def _unset_existing_default_address(session: Session, user_id: uuid.UUID) -> None:
    session.execute(
        update(UserAddress)
        .where(UserAddress.user_id == user_id, UserAddress.is_default.is_(True))
        .values(is_default=False)
    )
    session.flush()


def register_user(
    session: Session,
    payload: RegisterRequest,
    *,
    settings: Settings | None = None,
) -> TokenResponse:
    """Create a new web user, default city address, and 24-hour JWT."""
    existing = session.scalar(select(User.id).where(User.email == payload.email))
    if existing is not None:
        raise AppError(
            "EMAIL_ALREADY_EXISTS",
            "An account with this email already exists.",
            status_code=409,
        )

    user = User(
        email=payload.email,
        password_hash=hash_password(payload.password),
        full_name=payload.full_name,
        diet=payload.diet,
        allergens=list(payload.allergens),
        city=payload.city,
        budget=payload.budget,
        is_eval_user=False,
        is_active=True,
    )
    session.add(user)
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise AppError(
            "EMAIL_ALREADY_EXISTS",
            "An account with this email already exists.",
            status_code=409,
        ) from exc

    lat, lng = get_city_centroid(payload.city)
    default_addr = UserAddress(
        user_id=user.id,
        label="Default",
        address_line=(payload.address_line or f"Central {payload.city}").strip(),
        city=payload.city,
        lat=lat,
        lng=lng,
        is_default=True,
    )
    session.add(default_addr)
    session.commit()
    session.refresh(user)

    token, _jti, expires_in = create_access_token(user.id, scope="user", settings=settings)
    return TokenResponse(
        access_token=token,
        expires_in=expires_in,
        user=build_profile_view(session, user),
    )


def login_user(
    session: Session,
    payload: LoginRequest,
    *,
    settings: Settings | None = None,
) -> TokenResponse:
    """Verify email/password with Argon2id and return a 24-hour JWT."""
    user = session.scalar(select(User).where(User.email == payload.email))
    if user is None:
        verify_password(_DUMMY_PASSWORD_HASH, payload.password)
        raise AppError(
            "INVALID_CREDENTIALS",
            "Invalid email or password.",
            status_code=401,
        )

    if not verify_password(user.password_hash, payload.password):
        raise AppError(
            "INVALID_CREDENTIALS",
            "Invalid email or password.",
            status_code=401,
        )

    if not user.is_active:
        raise AppError(
            "ACCOUNT_DISABLED",
            "This account is inactive.",
            status_code=403,
        )

    token, _jti, expires_in = create_access_token(user.id, scope="user", settings=settings)
    return TokenResponse(
        access_token=token,
        expires_in=expires_in,
        user=build_profile_view(session, user),
    )


def authenticate_token(
    session: Session,
    token: str,
    *,
    settings: Settings | None = None,
) -> tuple[User, TokenPayload]:
    """Verify JWT signature/expiry, revocation status, and active user record."""
    claims = decode_access_token(token, settings=settings)

    revoked = session.get(AuthTokenRevoked, claims.jti)
    if revoked is not None:
        raise AppError(
            "TOKEN_REVOKED",
            "Authentication token has been revoked.",
            status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
        )

    user = session.get(User, claims.sub)
    if user is None or not user.is_active:
        raise AppError(
            "INVALID_TOKEN",
            "User account for this token is unavailable.",
            status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
        )

    return user, claims


def revoke_token(session: Session, claims: TokenPayload) -> None:
    """Persist a JWT jti in auth_tokens_revoked so it cannot be reused."""
    existing = session.get(AuthTokenRevoked, claims.jti)
    if existing is None:
        session.add(
            AuthTokenRevoked(
                jti=claims.jti,
                user_id=claims.sub,
                expires_at=claims.exp,
            )
        )
        session.commit()


def update_profile(
    session: Session,
    user: User,
    payload: ProfileUpdateRequest,
) -> UserProfileView:
    """Update only explicitly provided fields on the authenticated user's profile."""
    fields_set = payload.model_fields_set
    if "full_name" in fields_set and payload.full_name is not None:
        user.full_name = payload.full_name
    if "diet" in fields_set and payload.diet is not None:
        user.diet = payload.diet
    if "allergens" in fields_set and payload.allergens is not None:
        user.allergens = list(payload.allergens)
    if "city" in fields_set and payload.city is not None:
        user.city = payload.city
    if "budget" in fields_set:
        user.budget = payload.budget

    session.add(user)
    session.commit()
    session.refresh(user)
    return build_profile_view(session, user)


def list_addresses(session: Session, user: User) -> list[AddressView]:
    """List addresses belonging strictly to the authenticated user."""
    rows = session.scalars(
        select(UserAddress)
        .where(UserAddress.user_id == user.id)
        .order_by(UserAddress.is_default.desc(), UserAddress.created_at.desc())
    ).all()
    return [AddressView.model_validate(row) for row in rows]


def create_address(
    session: Session,
    user: User,
    payload: AddressCreateRequest,
) -> AddressView:
    """Create a saved address owned by the authenticated user."""
    has_existing = session.scalar(
        select(UserAddress.id).where(UserAddress.user_id == user.id).limit(1)
    )
    make_default = payload.is_default or (has_existing is None)

    if make_default:
        _unset_existing_default_address(session, user.id)

    default_lat, default_lng = get_city_centroid(payload.city)
    address = UserAddress(
        user_id=user.id,
        label=payload.label,
        address_line=payload.address_line,
        city=payload.city,
        lat=payload.lat if payload.lat is not None else default_lat,
        lng=payload.lng if payload.lng is not None else default_lng,
        is_default=make_default,
    )
    session.add(address)
    session.commit()
    session.refresh(address)
    return AddressView.model_validate(address)


def _get_owned_address(session: Session, user: User, address_id: uuid.UUID) -> UserAddress:
    address = session.scalar(
        select(UserAddress).where(
            UserAddress.id == address_id,
            UserAddress.user_id == user.id,
        )
    )
    if address is None:
        # Return 404 for both missing and cross-user IDs to avoid leaking existence.
        raise AppError("ADDRESS_NOT_FOUND", "Delivery address not found.", status_code=404)
    return address


def update_address(
    session: Session,
    user: User,
    address_id: uuid.UUID,
    payload: AddressUpdateRequest,
) -> AddressView:
    """Update a user-owned delivery address."""
    address = _get_owned_address(session, user, address_id)
    fields_set = payload.model_fields_set

    if "label" in fields_set and payload.label is not None:
        address.label = payload.label
    if "address_line" in fields_set and payload.address_line is not None:
        address.address_line = payload.address_line
    if "city" in fields_set and payload.city is not None:
        address.city = payload.city
    if "lat" in fields_set and payload.lat is not None:
        address.lat = payload.lat
    if "lng" in fields_set and payload.lng is not None:
        address.lng = payload.lng
    if "is_default" in fields_set and payload.is_default is True and not address.is_default:
        _unset_existing_default_address(session, user.id)
        address.is_default = True
    elif "is_default" in fields_set and payload.is_default is False:
        address.is_default = False

    session.add(address)
    session.commit()
    session.refresh(address)
    return AddressView.model_validate(address)


def delete_address(session: Session, user: User, address_id: uuid.UUID) -> None:
    """Delete a user-owned address unless referenced by an existing order."""
    address = _get_owned_address(session, user, address_id)
    was_default = address.is_default

    session.delete(address)
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise AppError(
            "ADDRESS_IN_USE",
            "Cannot delete an address linked to an existing order or preview.",
            status_code=409,
        ) from exc

    if was_default:
        replacement = session.scalar(
            select(UserAddress)
            .where(UserAddress.user_id == user.id)
            .order_by(UserAddress.created_at.desc())
            .limit(1)
        )
        if replacement is not None:
            replacement.is_default = True
            session.add(replacement)

    session.commit()


def provision_eval_user(
    session: Session,
    payload: EvalTokenRequest,
    *,
    settings: Settings | None = None,
) -> EvalTokenResponse:
    """Create a fresh isolated eval user with the exact supplied profile and 2h JWT."""
    eval_uid = uuid.uuid4()
    user = User(
        id=eval_uid,
        email=f"eval-{eval_uid.hex}@eval.example.com",
        # Random unusable password hash so eval accounts cannot log in via password flow.
        password_hash=hash_password(secrets.token_urlsafe(32)),
        full_name="Eval User",
        diet=payload.diet,
        allergens=list(payload.allergens),
        city=payload.city,
        budget=payload.budget,
        is_eval_user=True,
        is_active=True,
    )
    session.add(user)
    session.flush()

    default_lat, default_lng = get_city_centroid(payload.city)
    default_addr = UserAddress(
        user_id=user.id,
        label="Eval Default",
        address_line=f"Eval Address, {payload.city}",
        city=payload.city,
        lat=payload.lat if payload.lat is not None else default_lat,
        lng=payload.lng if payload.lng is not None else default_lng,
        is_default=True,
    )
    session.add(default_addr)
    session.commit()
    session.refresh(default_addr)

    token, _jti, expires_in = create_access_token(user.id, scope="eval", settings=settings)
    return EvalTokenResponse(
        token=token,
        access_token=token,
        expires_in=expires_in,
        user_id=user.id,
        profile=EvalProfileEcho(
            diet=user.diet,
            allergens=list(user.allergens or []),
            city=user.city,
            budget=user.budget,
        ),
        default_address=AddressView.model_validate(default_addr),
    )
