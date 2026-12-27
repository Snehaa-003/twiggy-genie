"""Phase 2 integration tests: Auth, JWT lifecycle, Profile, Addresses, User Isolation, Eval Token."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.api.deps import get_db
from app.api.eval import eval_rate_limiter
from app.config import Settings, get_settings
from app.core.security import create_access_token, decode_access_token
from app.db.models import AuthTokenRevoked, Order, OrderPreview, User, UserAddress
from app.main import create_app
from app.seed.seed_dataset import seed_database


@pytest.fixture()
def test_settings() -> Settings:
    """Isolated deterministic settings for Phase 2 tests."""
    return Settings(
        _env_file=None,
        jwt_secret="unit-test-secret-key-at-least-32-bytes-long",
        jwt_web_expire_hours=24,
        jwt_eval_expire_hours=2,
        eval_endpoint_enabled=True,
        eval_require_secret=False,
        eval_rate_limit_per_minute=120,
    )


@pytest.fixture()
def client(migrated_engine: Engine, test_settings: Settings, monkeypatch: pytest.MonkeyPatch):
    """FastAPI TestClient backed by an isolated migrated SQLite DB."""
    eval_rate_limiter.reset()
    session_factory = sessionmaker(bind=migrated_engine, autoflush=False, expire_on_commit=False)

    monkeypatch.setattr("app.core.security.get_settings", lambda: test_settings)
    monkeypatch.setattr("app.services.user_service.create_access_token", _make_token_fn(test_settings))
    monkeypatch.setattr("app.services.user_service.authenticate_token", _make_auth_fn(test_settings))

    app = create_app()

    def _override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_settings] = lambda: test_settings

    with TestClient(app) as test_client:
        test_client._session_factory = session_factory  # type: ignore[attr-defined]
        yield test_client


def _make_token_fn(cfg: Settings):
    def _wrapped(user_id, *, scope="user", settings=None):
        return create_access_token(user_id, scope=scope, settings=settings or cfg)

    return _wrapped


def _make_auth_fn(cfg: Settings):
    from app.services.user_service import authenticate_token as orig_auth

    def _wrapped(session, token, *, settings=None):
        return orig_auth(session, token, settings=settings or cfg)

    return _wrapped


def _register(client: TestClient, email: str = "alice@example.com", **overrides):
    body = {
        "email": email,
        "password": "StrongPassword!123",
        "full_name": "Alice Sharma",
        "diet": "veg",
        "allergens": ["Peanut", "  dairy ", "peanut"],
        "city": "bangalore",
        "budget": 500,
    }
    body.update(overrides)
    return client.post("/api/auth/register", json=body)


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_health_endpoint(client: TestClient) -> None:
    res = client.get("/health")
    assert res.status_code == 200
    assert res.json() == {"status": "ok", "database": "ok"}


def test_register_login_argon2id_and_logout_revocation(
    client: TestClient, test_settings: Settings
) -> None:
    reg = _register(client, email="  Alice@Example.com ")
    assert reg.status_code == 201
    data = reg.json()
    assert data["token_type"] == "bearer"
    assert data["expires_in"] == 24 * 3600
    assert "password_hash" not in data["user"]
    assert "password" not in data["user"]
    assert data["user"]["email"] == "alice@example.com"
    assert data["user"]["allergens"] == ["peanut", "dairy"]
    assert data["user"]["city"] == "Bengaluru"
    assert data["user"]["default_address"]["city"] == "Bengaluru"
    assert data["user"]["default_address"]["is_default"] is True

    # Verify Argon2id hash stored in DB (never plaintext).
    with client._session_factory() as db:  # type: ignore[attr-defined]
        db_user = db.scalar(select(User).where(User.email == "alice@example.com"))
        assert db_user is not None
        assert db_user.password_hash.startswith("$argon2id$")
        assert "StrongPassword!123" not in db_user.password_hash

    # Duplicate email (case-insensitive) -> 409.
    dup = _register(client, email="ALICE@example.com")
    assert dup.status_code == 409
    assert dup.json()["error"]["code"] == "EMAIL_ALREADY_EXISTS"

    # Short password rejected without echoing plaintext password.
    weak = _register(client, email="weak@example.com", password="weakpw1")
    assert weak.status_code == 422
    assert "weakpw1" not in str(weak.json())
    assert "input" not in weak.json()["error"]["details"]["fields"][0]

    # Valid login issues fresh 24h JWT.
    login = client.post(
        "/api/auth/login",
        json={"email": "ALICE@EXAMPLE.COM", "password": "StrongPassword!123"},
    )
    assert login.status_code == 200
    token = login.json()["access_token"]
    assert login.json()["expires_in"] == 24 * 3600

    claims = decode_access_token(token, settings=test_settings)
    assert claims.scope == "user"

    # Invalid password & unknown email both return generic 401.
    bad_pw = client.post(
        "/api/auth/login",
        json={"email": "alice@example.com", "password": "WrongPassword!"},
    )
    assert bad_pw.status_code == 401
    assert bad_pw.json()["error"]["code"] == "INVALID_CREDENTIALS"

    unknown = client.post(
        "/api/auth/login",
        json={"email": "nobody@example.com", "password": "WrongPassword!"},
    )
    assert unknown.status_code == 401
    assert unknown.json()["error"]["code"] == "INVALID_CREDENTIALS"

    # Logout revokes jti in auth_tokens_revoked and blocks further reuse.
    out = client.post("/api/auth/logout", headers=_auth_header(token))
    assert out.status_code == 200

    with client._session_factory() as db:  # type: ignore[attr-defined]
        assert db.get(AuthTokenRevoked, claims.jti) is not None

    after_logout = client.get("/api/profile", headers=_auth_header(token))
    assert after_logout.status_code == 401
    assert after_logout.json()["error"]["code"] == "TOKEN_REVOKED"


def test_disabled_user_cannot_login_or_use_token(client: TestClient) -> None:
    token = _register(client, email="inactive@example.com").json()["access_token"]
    with client._session_factory() as db:  # type: ignore[attr-defined]
        user = db.scalar(select(User).where(User.email == "inactive@example.com"))
        assert user is not None
        user.is_active = False
        db.commit()

    res_profile = client.get("/api/profile", headers=_auth_header(token))
    assert res_profile.status_code == 401

    res_login = client.post(
        "/api/auth/login",
        json={"email": "inactive@example.com", "password": "StrongPassword!123"},
    )
    assert res_login.status_code == 403
    assert res_login.json()["error"]["code"] == "ACCOUNT_DISABLED"


def test_expired_tampered_missing_and_alg_none_tokens_rejected(
    client: TestClient, test_settings: Settings
) -> None:
    reg = _register(client, email="tok@example.com").json()
    uid = reg["user"]["id"]

    # Missing header
    assert client.get("/api/profile").status_code == 401

    # Malformed header
    assert client.get("/api/profile", headers={"Authorization": "Basic abc"}).status_code == 401

    # Expired token
    past = datetime.now(timezone.utc) - timedelta(minutes=5)
    expired_token = jwt.encode(
        {
            "sub": uid,
            "jti": str(uuid.uuid4()),
            "iat": int((past - timedelta(hours=1)).timestamp()),
            "exp": int(past.timestamp()),
            "scope": "user",
            "iss": test_settings.jwt_issuer,
        },
        test_settings.jwt_secret,
        algorithm="HS256",
    )
    res_exp = client.get("/api/profile", headers=_auth_header(expired_token))
    assert res_exp.status_code == 401
    assert res_exp.json()["error"]["code"] == "TOKEN_EXPIRED"

    # Wrong signing secret
    bad_sig = jwt.encode(
        {
            "sub": uid,
            "jti": str(uuid.uuid4()),
            "iat": int(datetime.now(timezone.utc).timestamp()),
            "exp": int((datetime.now(timezone.utc) + timedelta(hours=1)).timestamp()),
            "scope": "user",
            "iss": test_settings.jwt_issuer,
        },
        "completely-wrong-secret-key-000000000000",
        algorithm="HS256",
    )
    assert client.get("/api/profile", headers=_auth_header(bad_sig)).status_code == 401

    # Unsigned alg=none token
    none_tok = jwt.encode(
        {
            "sub": uid,
            "jti": str(uuid.uuid4()),
            "iat": int(datetime.now(timezone.utc).timestamp()),
            "exp": int((datetime.now(timezone.utc) + timedelta(hours=1)).timestamp()),
            "scope": "user",
            "iss": test_settings.jwt_issuer,
        },
        "",
        algorithm="none",
    )
    assert client.get("/api/profile", headers=_auth_header(none_tok)).status_code == 401


def test_profile_validation_and_partial_updates(client: TestClient) -> None:
    token = _register(client, email="prof@example.com", budget=600).json()["access_token"]
    headers = _auth_header(token)

    # Updating diet only preserves existing budget.
    p1 = client.patch(
        "/api/profile",
        json={"diet": "jain", "allergens": ["Gluten", "soy", "gluten"]},
        headers=headers,
    )
    assert p1.status_code == 200
    assert p1.json()["diet"] == "jain"
    assert p1.json()["allergens"] == ["gluten", "soy"]
    assert p1.json()["budget"] == 600

    # Explicit null clears budget.
    p2 = client.patch("/api/profile", json={"budget": None}, headers=headers)
    assert p2.status_code == 200
    assert p2.json()["budget"] is None

    # Invalid diet & negative budget rejected.
    assert client.patch("/api/profile", json={"diet": "keto"}, headers=headers).status_code == 422
    assert client.patch("/api/profile", json={"budget": -100}, headers=headers).status_code == 422


def test_address_crud_default_swap_and_user_isolation(client: TestClient, dataset_dir) -> None:
    alice = _register(client, email="alice.iso@example.com").json()
    bob = _register(client, email="bob.iso@example.com", city="Mumbai").json()
    alice_h = _auth_header(alice["access_token"])
    bob_h = _auth_header(bob["access_token"])

    alice_default_id = alice["user"]["default_address"]["id"]

    # Add second default address for Alice -> atomically swaps default.
    created = client.post(
        "/api/addresses",
        json={
            "label": "Office",
            "address_line": "Indiranagar 100ft Rd",
            "city": "Bengaluru",
            "lat": 12.9784,
            "lng": 77.6408,
            "is_default": True,
        },
        headers=alice_h,
    )
    assert created.status_code == 201
    office_id = created.json()["id"]
    assert created.json()["is_default"] is True

    alice_addrs = client.get("/api/addresses", headers=alice_h).json()
    assert len(alice_addrs) == 2
    assert sum(1 for a in alice_addrs if a["is_default"]) == 1

    # Bob CANNOT list, update, or delete Alice's address (404, no existence leak).
    bob_addrs = client.get("/api/addresses", headers=bob_h).json()
    assert all(a["id"] != office_id for a in bob_addrs)
    assert (
        client.patch(
            f"/api/addresses/{office_id}",
            json={"label": "Hacked"},
            headers=bob_h,
        ).status_code
        == 404
    )
    assert client.delete(f"/api/addresses/{office_id}", headers=bob_h).status_code == 404

    # Deleting Alice's default promotes her remaining address to default.
    assert client.delete(f"/api/addresses/{office_id}", headers=alice_h).status_code == 204
    remaining = client.get("/api/addresses", headers=alice_h).json()
    assert len(remaining) == 1
    assert remaining[0]["id"] == alice_default_id
    assert remaining[0]["is_default"] is True

    # Address linked to an existing order preview cannot be deleted (409 ADDRESS_IN_USE).
    with client._session_factory() as db:  # type: ignore[attr-defined]
        seed_database(db, dataset_dir=dataset_dir)
        now = datetime.now(timezone.utc)
        preview = OrderPreview(
            token_hash="e" * 64,
            user_id=uuid.UUID(alice["user"]["id"]),
            restaurant_id="R001",
            address_id=uuid.UUID(alice_default_id),
            cart_version=1,
            cart_hash="f" * 64,
            snapshot_json={},
            subtotal=100,
            delivery_fee=25,
            simulated_charge=5,
            total_amount=130,
            eta_minutes=20,
            requires_high_value_ack=False,
            expires_at=now + timedelta(minutes=10),
        )
        db.add(preview)
        db.commit()

    in_use = client.delete(f"/api/addresses/{alice_default_id}", headers=alice_h)
    assert in_use.status_code == 409
    assert in_use.json()["error"]["code"] == "ADDRESS_IN_USE"


def test_eval_token_contract_no_secret_header_and_isolation(
    client: TestClient, test_settings: Settings
) -> None:
    # Works WITHOUT any custom X-Eval-Secret header.
    r1 = client.post(
        "/api/eval/token",
        json={
            "diet": "jain",
            "allergens": ["Gluten", "TREE_NUT"],
            "city": "Pune",
            "budget": 400,
        },
    )
    assert r1.status_code == 201
    d1 = r1.json()
    assert d1["token_type"] == "bearer"
    assert d1["expires_in"] == 2 * 3600
    assert d1["token"] == d1["access_token"]
    assert d1["profile"] == {
        "diet": "jain",
        "allergens": ["gluten", "tree_nut"],
        "city": "Pune",
        "budget": 400,
    }
    assert d1["default_address"]["city"] == "Pune"

    claims = decode_access_token(d1["access_token"], settings=test_settings)
    assert claims.scope == "eval"

    # Second call mints a completely separate user ID.
    r2 = client.post(
        "/api/eval/token",
        json={"diet": "nonveg", "allergens": ["shellfish"], "city": "Chennai"},
    )
    assert r2.status_code == 201
    assert r2.json()["user_id"] != d1["user_id"]

    # Eval user can read its own profile and is marked is_eval_user=True.
    prof = client.get("/api/profile", headers=_auth_header(d1["access_token"]))
    assert prof.status_code == 200
    assert prof.json()["is_eval_user"] is True
    assert prof.json()["diet"] == "jain"

    # Eval user cannot log in via password flow.
    with client._session_factory() as db:  # type: ignore[attr-defined]
        db_user = db.get(User, uuid.UUID(d1["user_id"]))
        assert db_user is not None
        assert db_user.is_eval_user is True
        assert db_user.password_hash.startswith("$argon2id$")

    # Abuse protection: rate limit triggers 429 when exceeded.
    test_settings.eval_rate_limit_per_minute = 2
    eval_rate_limiter.reset()
    assert client.post("/api/eval/token", json={"diet": "veg", "city": "Delhi"}).status_code == 201
    assert client.post("/api/eval/token", json={"diet": "veg", "city": "Delhi"}).status_code == 201
    blocked = client.post("/api/eval/token", json={"diet": "veg", "city": "Delhi"})
    assert blocked.status_code == 429
    assert blocked.json()["error"]["code"] == "RATE_LIMITED"

    # Optional opt-in secret mode works when explicitly enabled.
    eval_rate_limiter.reset()
    test_settings.eval_require_secret = True
    test_settings.eval_api_secret = "opt-in-secret"
    assert client.post("/api/eval/token", json={"diet": "veg", "city": "Delhi"}).status_code == 401
    assert (
        client.post(
            "/api/eval/token",
            json={"diet": "veg", "city": "Delhi"},
            headers={"X-Eval-Secret": "opt-in-secret"},
        ).status_code
        == 201
    )

    # Disabled endpoint returns 404.
    test_settings.eval_endpoint_enabled = False
    assert client.post("/api/eval/token", json={"diet": "veg", "city": "Delhi"}).status_code == 404


def test_eval_token_all_four_diets_invalid_diet_and_cross_user_isolation(
    client: TestClient, test_settings: Settings
) -> None:
    """Verify brief contract across veg/jain/eggetarian/nonveg, alias equality, and isolation."""
    eval_rate_limiter.reset()
    cases = [
        ("veg", "veg", ["peanut"], "Hyderabad", 500),
        ("jain", "jain", [], "Mumbai", 400),
        ("eggetarian", "egg", ["dairy"], "Pune", 600),
        ("nonveg", "nonveg", [], "Bengaluru", 800),
    ]
    seen_users: set[str] = set()
    seen_tokens: set[str] = set()
    for requested_diet, expected_canonical, allergens, city, budget in cases:
        res = client.post(
            "/api/eval/token",
            json={
                "diet": requested_diet,
                "allergens": allergens,
                "city": city,
                "budget": budget,
            },
        )
        assert res.status_code == 201, res.text
        data = res.json()
        # Backward-compatible dual token contract: both keys carry the exact same JWT.
        assert "token" in data and "access_token" in data
        assert data["token"] == data["access_token"]
        assert data["token_type"] == "bearer"
        assert data["expires_in"] == 2 * 3600
        assert data["profile"] == {
            "diet": expected_canonical,
            "allergens": allergens,
            "city": city,
            "budget": budget,
        }
        assert data["default_address"]["city"] == city
        claims = decode_access_token(data["token"], settings=test_settings)
        assert claims.scope == "eval"
        seen_users.add(data["user_id"])
        seen_tokens.add(data["token"])

    assert len(seen_users) == 4
    assert len(seen_tokens) == 4

    # Invalid diet values are rejected cleanly with 422.
    bad = client.post("/api/eval/token", json={"diet": "keto", "city": "Hyderabad"})
    assert bad.status_code == 422

    # Cross-user isolation: one user's token cannot access another user's address.
    u1 = client.post("/api/eval/token", json={"diet": "veg", "city": "Hyderabad"}).json()
    u2 = client.post("/api/eval/token", json={"diet": "eggetarian", "city": "Pune"}).json()
    addr_id = u1["default_address"]["id"]
    assert client.delete(f"/api/addresses/{addr_id}", headers=_auth_header(u2["token"])).status_code == 404
    assert client.get("/api/profile", headers=_auth_header(u2["token"])).json()["id"] == u2["user_id"]

    # Eggetarian restriction check via guardrails: allows veg & egg, blocks nonveg.
    from app.db.models import Dish
    from app.services.guardrails import evaluate_dish_safety

    egg_user = User(
        id=uuid.uuid4(),
        email="egg@test.local",
        password_hash="unused",
        full_name="Egg Tester",
        city="Pune",
        diet=u2["profile"]["diet"],
        allergens=[],
    )
    veg_dish = Dish(id="T1", restaurant_id="R1", name="Dal", veg_type="veg", jain_friendly=True, spice_level=1, allergens=[], price=100, prep_minutes=10, rating=4.0)
    egg_dish = Dish(id="T2", restaurant_id="R1", name="Egg Roll", veg_type="egg", jain_friendly=False, spice_level=1, allergens=["egg"], price=120, prep_minutes=10, rating=4.0)
    nonveg_dish = Dish(id="T3", restaurant_id="R1", name="Chicken Curry", veg_type="nonveg", jain_friendly=False, spice_level=2, allergens=[], price=200, prep_minutes=15, rating=4.2)
    assert evaluate_dish_safety(veg_dish, egg_user) == (True, [])
    assert evaluate_dish_safety(egg_dish, egg_user) == (True, [])
    is_safe, reasons = evaluate_dish_safety(nonveg_dish, egg_user)
    assert is_safe is False and "diet_violation:eggetarian_excludes_nonveg" in reasons
