from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.auth import get_current_user_id
from app.core.config import settings
from app.core.security import decrypt_token, encrypt_token
from app.database.session import Base, get_db
from app.integrations.instagram.oauth import InstagramAPIError
from app.main import app
from app.models.instagram_account import InstagramAccount
from app.models.oauth_state import OAuthState
from app.services.instagram_service import create_oauth_state, validate_and_consume_oauth_state


@pytest.fixture()
def db_session(tmp_path):
    db_file = tmp_path / "test_creatorpilot.db"
    engine = create_engine(f"sqlite:///{db_file.as_posix()}", connect_args={"check_same_thread": False})
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture()
def client(db_session, monkeypatch):
    monkeypatch.setattr(settings, "FERNET_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(settings, "META_APP_ID", "1709361934089323")
    monkeypatch.setattr(settings, "META_APP_SECRET", "test_app_secret")
    monkeypatch.setattr(settings, "META_CONFIG_ID", "1142034722058607")
    monkeypatch.setattr(settings, "INSTAGRAM_REDIRECT_URI", "http://localhost:8000/api/auth/instagram/callback")

    def override_get_db():
        try:
            yield db_session
        finally:
            pass

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user_id] = lambda: "local-user"
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def test_health_endpoint(client):
    resp = client.get("/api/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["meta_oauth_configured"] is True
    assert data["fernet_configured"] is True


def test_fernet_token_encryption_roundtrip(monkeypatch):
    monkeypatch.setattr(settings, "FERNET_KEY", Fernet.generate_key().decode())
    raw = "IGQWRP_test_access_token_value"
    encrypted = encrypt_token(raw)
    assert encrypted != raw
    assert decrypt_token(encrypted) == raw


def test_oauth_state_validation_and_single_use(db_session):
    raw_state = create_oauth_state(db_session)
    validate_and_consume_oauth_state(db_session, raw_state)

    with pytest.raises(InstagramAPIError) as exc_info:
        validate_and_consume_oauth_state(db_session, raw_state)
    assert exc_info.value.error_code == "invalid_state"


def test_oauth_state_expiration(db_session):
    raw_state = create_oauth_state(db_session)
    record = db_session.query(OAuthState).first()
    record.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db_session.commit()

    with pytest.raises(InstagramAPIError) as exc_info:
        validate_and_consume_oauth_state(db_session, raw_state)
    assert exc_info.value.error_code == "invalid_state"


def test_oauth_callback_persists_encrypted_token_and_disconnect_clears(client, db_session):
    connect_resp = client.get("/api/auth/instagram/connect")
    assert connect_resp.status_code == 200
    auth_url = connect_resp.json()["authorization_url"]
    assert "https://www.facebook.com/dialog/oauth" in auth_url
    assert "config_id=1142034722058607" in auth_url
    state = auth_url.split("state=")[1].split("&")[0]

    with (
        patch(
            "app.services.instagram_service.exchange_code_for_short_lived_token",
            new=AsyncMock(return_value={"access_token": "short_tok_123", "user_id": 999}),
        ),
        patch(
            "app.services.instagram_service.exchange_for_long_lived_token",
            new=AsyncMock(return_value={"access_token": "long_tok_456", "expires_in": 5184000}),
        ),
        patch(
            "app.services.instagram_service.fetch_permissions",
            new=AsyncMock(return_value={"granted": ["instagram_basic", "instagram_content_publish"], "declined": [], "missing": ["instagram_manage_insights"]}),
        ),
        patch(
            "app.services.instagram_service.fetch_instagram_profile",
            new=AsyncMock(
                return_value=type(
                    "Profile",
                    (),
                    {
                        "instagram_user_id": "17841400000000001",
                        "username": "creatorpilot_test",
                        "account_type": "BUSINESS",
                        "profile_picture_url": "https://example.com/pic.jpg",
                    },
                )()
            ),
        ),
    ):
        cb_resp = client.get(
            f"/api/auth/instagram/callback?code=auth_code_abc&state={state}",
            follow_redirects=False,
        )
        assert cb_resp.status_code == 302
        assert "ig_status=connected" in cb_resp.headers["location"]

    stored = db_session.query(InstagramAccount).first()
    assert stored is not None
    assert stored.username == "creatorpilot_test"
    assert stored.access_token_encrypted != "long_tok_456"
    assert decrypt_token(stored.access_token_encrypted) == "long_tok_456"

    status_resp = client.get("/api/auth/instagram/status")
    assert status_resp.status_code == 200
    assert status_resp.json()["connected"] is True

    with patch(
        "app.services.instagram_service.revoke_instagram_permissions",
        new=AsyncMock(return_value=(True, None)),
    ):
        del_resp = client.delete("/api/auth/instagram/disconnect")
        assert del_resp.status_code == 200
        assert del_resp.json()["local_removed"] is True

    assert db_session.query(InstagramAccount).count() == 0


import asyncio

def test_instagram_long_lived_exchange_success(monkeypatch):
    from app.integrations.instagram.oauth import exchange_for_long_lived_token

    monkeypatch.setattr(settings, "META_APP_SECRET", "test_secret")

    class MockResp:
        status_code = 200
        def json(self):
            return {"access_token": "long_ig_tok", "token_type": "bearer", "expires_in": 5184000}

    with patch("httpx.AsyncClient.get", new=AsyncMock(return_value=MockResp())):
        res = asyncio.run(exchange_for_long_lived_token("short_ig_tok"))
        assert res["access_token"] == "long_ig_tok"
        assert res["expires_in"] == 5184000


def test_ai_caption_and_best_time_recommendations(client):
    cap_resp = client.post(
        "/api/ai/captions",
        json={"topic": "Reels growth", "post_type": "REEL", "language": "Hinglish", "tone": "Engaging", "target_audience": "Creators"},
    )
    assert cap_resp.status_code == 200
    assert "main_caption" in cap_resp.json()
    assert "#" in cap_resp.json()["hashtags"]

    rec_resp = client.get("/api/auto-publisher/recommendations?timezone=Asia/Kolkata&content_type=REEL")
    assert rec_resp.status_code == 200
    assert rec_resp.json()["source"] == "estimated"
    assert len(rec_resp.json()["recommended_times"]) > 0


def test_auto_publisher_schedule_pause_and_duplicate_protection(client, db_session):
    from app.models.auto_publisher import ScheduledPost
    from app.services.auto_publisher_service import execute_scheduled_post, process_due_scheduled_posts

    sched_resp = client.post(
        "/api/auto-publisher/schedule",
        json={
            "format": "REEL",
            "media_url": "https://example.com/reel.mp4",
            "caption": "Test scheduled reel",
            "scheduled_for": "2020-01-01T00:00:00Z",
        },
    )
    assert sched_resp.status_code == 200
    post_id = sched_resp.json()["id"]

    # Paused by default -> processes 0
    assert asyncio.run(process_due_scheduled_posts(db_session)) == 0

    # Duplicate protection: if media_id is already set, execute_scheduled_post does not republish
    post = db_session.query(ScheduledPost).filter(ScheduledPost.id == post_id).first()
    post.media_id = "already_published_123"
    post.status = "published"
    db_session.commit()
    res = asyncio.run(execute_scheduled_post(db_session, post))
    assert res.attempts == 0


def test_calendar_edit_reschedule_and_cancel(client):
    sched = client.post(
        "/api/auto-publisher/schedule",
        json={
            "format": "IMAGE",
            "media_url": "https://example.com/img.jpg",
            "caption": "Initial caption",
            "scheduled_for": "2026-12-10T10:00:00Z",
        },
    )
    assert sched.status_code == 200
    pid = sched.json()["id"]

    cal = client.get("/api/calendar")
    assert cal.status_code == 200
    assert any(p["id"] == pid for p in cal.json())

    patch_resp = client.patch(f"/api/posts/{pid}", json={"caption": "Updated caption"})
    assert patch_resp.status_code == 200

    resched = client.post(f"/api/posts/{pid}/reschedule", json={"scheduled_for": "2026-12-11T12:00:00Z"})
    assert resched.status_code == 200

    cancel_resp = client.post(f"/api/posts/{pid}/cancel")
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["status"] == "cancelled"


def test_video_transcription_and_caption_from_transcript(client, tmp_path):
    with (
        patch("app.services.transcription_service.extract_audio_with_ffmpeg"),
        patch(
            "app.services.transcription_service.call_transcription_api",
            new=AsyncMock(return_value={"text": "Aaj hum dekhenge 3 Instagram Reels growth tips.", "language": "hi", "duration": 28}),
        ),
    ):
        tr_resp = client.post("/api/ai/transcribe", json={"filename": "sample_reel.mp4"})
        assert tr_resp.status_code == 200
        data = tr_resp.json()
        assert data["status"] == "completed"
        assert "Instagram Reels" in data["transcript_text"]
        tid = data["id"]

        patch_resp = client.patch(f"/api/ai/transcriptions/{tid}", json={"transcript_text": "Updated Hinglish transcript about Reels."})
        assert patch_resp.status_code == 200

        cap_resp = client.post(
            "/api/ai/captions-from-transcript",
            json={"transcript_text": "Updated Hinglish transcript about Reels.", "language": "Hinglish", "tone": "Engaging"},
        )
        assert cap_resp.status_code == 200
        assert "main_caption" in cap_resp.json()


def test_clean_transcript_removes_leaked_env_and_model_strings():
    from app.services.transcription_service import clean_transcript

    dirty = "seedAI_MODEL=gemini-2.5-flash Ravana ko apni shakti par itna ghamand tha."
    cleaned = clean_transcript(dirty)
    assert "AI_MODEL" not in cleaned
    assert "gemini-2.5-flash" not in cleaned
    assert "Ravana ko apni shakti par itna ghamand tha." in cleaned


def test_strategy_best_time_ideas_and_plan(client):
    bt = client.get("/api/strategy/best-time?timezone=Asia/Kolkata&content_type=REEL")
    assert bt.status_code == 200
    assert bt.json()["source"] == "Estimated"
    assert bt.json()["timezone"] == "Asia/Kolkata"

    ideas = client.get("/api/strategy/ideas?niche=Technology&language=Hinglish&count=3")
    assert ideas.status_code == 200
    assert len(ideas.json()["ideas"]) == 3

    save = client.post("/api/strategy/ideas/save", json=ideas.json()["ideas"][0])
    assert save.status_code == 200
    assert save.json()["success"] is True

    plan = client.get("/api/strategy/plan?days=7&niche=Technology&language=Hinglish")
    assert plan.status_code == 200
    assert len(plan.json()["plan"]) == 7
