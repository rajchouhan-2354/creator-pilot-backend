import base64
import hashlib
import hmac
import json
import time
import uuid
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.database.session import Base, get_db
from app.main import app
from app.models.instagram_account import InstagramAccount
from app.models.publish_record import PublishRecord
from app.services.instagram_service import InstagramAPIError, create_oauth_state, validate_and_consume_oauth_state

USER_A_UUID = str(uuid.uuid4())
USER_B_UUID = str(uuid.uuid4())


def _make_jwt(sub: str, secret: str, exp_offset: int = 3600, iss: str | None = None) -> str:
    header = base64.urlsafe_b64encode(json.dumps({"alg": "HS256", "typ": "JWT"}).encode()).rstrip(b"=").decode()
    body: dict = {"sub": sub, "exp": int(time.time()) + exp_offset}
    if iss is not None:
        body["iss"] = iss
    payload = base64.urlsafe_b64encode(json.dumps(body).encode()).rstrip(b"=").decode()
    signing_input = f"{header}.{payload}".encode()
    sig = base64.urlsafe_b64encode(hmac.new(secret.encode(), signing_input, hashlib.sha256).digest()).rstrip(b"=").decode()
    return f"{header}.{payload}.{sig}"


def _setup_test_db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    return TestingSessionLocal


def test_missing_malformed_expired_invalid_jwt_and_issuer():
    _setup_test_db()
    settings.SUPABASE_JWT_SECRET = "test-secret-key"
    settings.SUPABASE_URL = "https://example.supabase.co"
    client = TestClient(app)

    # 1. Missing Authorization header
    assert client.get("/api/auth/instagram/status").status_code == 401
    assert client.get("/api/instagram/history").status_code == 401

    # 2. Malformed JWT
    assert client.get("/api/auth/instagram/status", headers={"Authorization": "Bearer not-a-jwt"}).status_code == 401

    # 3. Invalid signature
    wrong_sig = _make_jwt(USER_A_UUID, "wrong-secret", iss="https://example.supabase.co/auth/v1")
    assert client.get("/api/auth/instagram/status", headers={"Authorization": f"Bearer {wrong_sig}"}).status_code == 401

    # 4. Expired JWT
    expired = _make_jwt(USER_A_UUID, "test-secret-key", exp_offset=-60, iss="https://example.supabase.co/auth/v1")
    assert client.get("/api/auth/instagram/status", headers={"Authorization": f"Bearer {expired}"}).status_code == 401

    # 5. Wrong issuer
    wrong_iss = _make_jwt(USER_A_UUID, "test-secret-key", iss="https://evil.example.com/auth/v1")
    assert client.get("/api/auth/instagram/status", headers={"Authorization": f"Bearer {wrong_iss}"}).status_code == 401

    # 6. Invalid UUID subject
    bad_sub = _make_jwt("not-a-uuid", "test-secret-key", iss="https://example.supabase.co/auth/v1")
    assert client.get("/api/auth/instagram/status", headers={"Authorization": f"Bearer {bad_sub}"}).status_code == 401

    # 7. Valid JWT
    valid = _make_jwt(USER_A_UUID, "test-secret-key", iss="https://example.supabase.co/auth/v1")
    assert client.get("/api/auth/instagram/status", headers={"Authorization": f"Bearer {valid}"}).status_code == 200

    settings.SUPABASE_URL = ""
    app.dependency_overrides.clear()


def test_user_a_cannot_access_user_b_account_history_or_publish():
    SessionLocal = _setup_test_db()
    settings.SUPABASE_JWT_SECRET = "test-secret-key"
    settings.SUPABASE_URL = ""
    db = SessionLocal()
    db.add(
        InstagramAccount(
            user_id=USER_B_UUID,
            instagram_user_id="ig-999",
            username="userb_creator",
            access_token_encrypted="enc-token",
            connection_status="connected",
        )
    )
    db.add(
        PublishRecord(
            user_id=USER_B_UUID,
            instagram_user_id="ig-999",
            format="REEL",
            caption="User B private reel",
            status="published",
        )
    )
    db.commit()
    db.close()

    client = TestClient(app)
    token_a = _make_jwt(USER_A_UUID, "test-secret-key")
    token_b = _make_jwt(USER_B_UUID, "test-secret-key")

    # User A cannot see User B's Instagram account
    res_a = client.get("/api/auth/instagram/status", headers={"Authorization": f"Bearer {token_a}"})
    assert res_a.status_code == 200
    assert res_a.json()["connected"] is False

    # User B sees their own account
    res_b = client.get("/api/auth/instagram/status", headers={"Authorization": f"Bearer {token_b}"})
    assert res_b.status_code == 200
    assert res_b.json()["connected"] is True
    assert res_b.json()["username"] == "userb_creator"

    # User A cannot see User B's publishing history
    hist_a = client.get("/api/instagram/history", headers={"Authorization": f"Bearer {token_a}"})
    assert hist_a.status_code == 200
    assert hist_a.json() == []

    # User A cannot publish through User B's Instagram account
    pub_a = client.post(
        "/api/instagram/publish",
        json={"format": "REEL", "media_url": "https://example.com/v.mp4", "caption": "hi"},
        headers={"Authorization": f"Bearer {token_a}"},
    )
    assert pub_a.status_code == 404

    # User A cannot see User B's auto-publisher queue
    queue_a = client.get("/api/auto-publisher/queue", headers={"Authorization": f"Bearer {token_a}"})
    assert queue_a.status_code == 200
    assert queue_a.json() == []

    # User A's auto-publisher settings are isolated from User B
    client.put(
        "/api/auto-publisher/settings",
        json={"enabled": True, "brand_description": "User A Brand"},
        headers={"Authorization": f"Bearer {token_a}"},
    )
    settings_b = client.get("/api/auto-publisher/settings", headers={"Authorization": f"Bearer {token_b}"})
    assert settings_b.status_code == 200
    assert settings_b.json()["brand_description"] != "User A Brand"
    app.dependency_overrides.clear()


def test_oauth_state_bound_and_rejects_invalid():
    SessionLocal = _setup_test_db()
    db = SessionLocal()
    raw_state = create_oauth_state(db, user_id=USER_A_UUID)
    owner = validate_and_consume_oauth_state(db, raw_state)
    assert owner == USER_A_UUID

    with pytest.raises(InstagramAPIError):
        validate_and_consume_oauth_state(db, "invalid-state")
    db.close()
    app.dependency_overrides.clear()
