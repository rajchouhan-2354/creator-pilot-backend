from urllib.parse import urlencode
from fastapi import APIRouter, Depends, File, Query, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from sqlalchemy.orm import Session
from app.core.config import settings
from app.core.auth import get_current_user_id
from app.database.session import get_db
from app.integrations.instagram.oauth import InstagramAPIError
from app.schemas.instagram import (
    ActionResult,
    DisconnectResponse,
    HealthResponse,
    InstagramAccountStatus,
    InstagramProfileInfo,
    OAuthConnectResponse,
)
from app.services import instagram_service


router = APIRouter(prefix="/api", tags=["instagram"])


@router.get("/health", response_model=HealthResponse)
def health_check() -> HealthResponse:
    return HealthResponse(
        status="ok",
        service="creatorpilot-instagram-tester",
        environment="local",
        meta_oauth_configured=settings.is_meta_oauth_configured,
        fernet_configured=settings.is_fernet_configured,
        redirect_uri=settings.INSTAGRAM_REDIRECT_URI,
    )


@router.get("/auth/instagram/status", response_model=InstagramAccountStatus)
def auth_status(
    db: Session = Depends(get_db),
    user_id: str = Depends(get_current_user_id),
) -> InstagramAccountStatus:
    return instagram_service.get_account_status(db, user_id=user_id)


@router.get("/auth/instagram/connect", response_model=OAuthConnectResponse)
def auth_connect(
    db: Session = Depends(get_db),
    user_id: str = Depends(get_current_user_id),
):
    try:
        url = instagram_service.initiate_oauth_connect(db, user_id=user_id)
        return OAuthConnectResponse(authorization_url=url)
    except InstagramAPIError as exc:
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "success": False,
                "error_code": exc.error_code,
                "message": exc.message,
                "resolution": exc.resolution,
            },
        )


@router.get("/auth/instagram/callback")
async def auth_callback(
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
    error_reason: str | None = Query(default=None),
    error_description: str | None = Query(default=None),
    db: Session = Depends(get_db),
):
    frontend_base = settings.FRONTEND_URL.rstrip("/")
    try:
        account = await instagram_service.handle_oauth_callback(
            db=db,
            code=code,
            state=state,
            error=error,
            error_reason=error_reason,
            error_description=error_description,
        )
        query = urlencode({"ig_status": "connected", "username": account.username})
        return RedirectResponse(url=f"{frontend_base}/?{query}", status_code=302)
    except InstagramAPIError as exc:
        query = urlencode(
            {
                "ig_status": "error",
                "error_code": exc.error_code,
                "message": exc.message,
                "resolution": exc.resolution,
            }
        )
        return RedirectResponse(url=f"{frontend_base}/?{query}", status_code=302)


@router.post("/auth/instagram/verify", response_model=ActionResult)
async def auth_verify(
    db: Session = Depends(get_db),
    user_id: str = Depends(get_current_user_id),
) -> ActionResult:
    return await instagram_service.verify_connected_account(db, user_id=user_id)


@router.post("/auth/instagram/refresh", response_model=ActionResult)
async def auth_refresh(
    db: Session = Depends(get_db),
    user_id: str = Depends(get_current_user_id),
) -> ActionResult:
    return await instagram_service.refresh_connected_account(db, user_id=user_id)


@router.delete("/auth/instagram/disconnect", response_model=DisconnectResponse)
async def auth_disconnect(
    db: Session = Depends(get_db),
    user_id: str = Depends(get_current_user_id),
) -> DisconnectResponse:
    return await instagram_service.disconnect_account(db, user_id=user_id)


@router.get("/instagram/profile", response_model=InstagramProfileInfo)
async def get_profile(
    db: Session = Depends(get_db),
    user_id: str = Depends(get_current_user_id),
):
    try:
        return await instagram_service.get_live_profile(db, user_id=user_id)
    except InstagramAPIError as exc:
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "success": False,
                "error_code": exc.error_code,
                "message": exc.message,
                "resolution": exc.resolution,
            },
        )


@router.get("/instagram/connection-check", response_model=ActionResult)
async def connection_check(db: Session = Depends(get_db)) -> ActionResult:
    return await instagram_service.verify_connected_account(db)


@router.get("/instagram/diagnostics")
async def instagram_diagnostics(db: Session = Depends(get_db)) -> dict:
    """Safe, credential-free diagnostic snapshot of Meta Unified Login config, permissions, and DB state."""
    from app.integrations.instagram.client import fetch_assigned_instagram_accounts, fetch_permissions
    from app.integrations.instagram.token_manager import get_decrypted_access_token, is_token_expired
    from app.models.instagram_account import InstagramAccount
    from app.models.oauth_state import OAuthState

    account = instagram_service.get_primary_account(db)
    token_valid = False
    permissions_info: dict | None = None
    assigned_count = 0
    meta_error: dict | None = None

    if account:
        try:
            token = get_decrypted_access_token(account)
            if is_token_expired(account):
                meta_error = {"error_code": "token_expired", "message": "Stored access token has expired."}
            else:
                permissions_info = await fetch_permissions(token)
                assigned = await fetch_assigned_instagram_accounts(token)
                assigned_count = len(assigned)
                token_valid = True
        except InstagramAPIError as exc:
            meta_error = {"error_code": exc.error_code, "message": exc.message}

    granted = permissions_info.get("granted", []) if permissions_info else []
    return {
        "backend_status": "ok",
        "selected_auth_method": "meta_unified_login",
        "api_host": f"https://graph.facebook.com/{settings.META_GRAPH_API_VERSION}",
        "meta_configuration": {
            "meta_app_id_set": bool(settings.META_APP_ID.strip()),
            "meta_app_secret_set": bool(settings.META_APP_SECRET.strip()),
            "meta_config_id_set": bool(settings.META_CONFIG_ID.strip()),
            "instagram_redirect_uri": settings.INSTAGRAM_REDIRECT_URI,
            "frontend_url": settings.FRONTEND_URL,
            "fernet_key_set": settings.is_fernet_configured,
        },
        "token_status": {
            "token_stored": bool(account),
            "token_valid": token_valid,
            "token_expires_at": account.token_expires_at if account else None,
        },
        "permissions": permissions_info,
        "publishing_permission_available": "instagram_content_publish" in granted,
        "insights_permission_available": "instagram_manage_insights" in granted,
        "assigned_instagram_account_count": assigned_count,
        "database_state": {
            "instagram_account_count": db.query(InstagramAccount).count(),
            "oauth_state_count": db.query(OAuthState).count(),
        },
        "account_connection": {
            "connected": bool(account and account.connection_status == "connected"),
            "connection_status": account.connection_status if account else "disconnected",
            "instagram_user_id": account.instagram_user_id if account else None,
            "username": account.username if account else None,
            "last_verified_at": account.last_verified_at if account else None,
        },
        "meta_error": meta_error,
    }


@router.post("/instagram/reels/container")
async def create_reel(
    video_url: str = Query(...),
    caption: str = Query(default=""),
    db: Session = Depends(get_db),
):
    from app.integrations.instagram.publisher import create_reel_container
    from app.integrations.instagram.token_manager import get_decrypted_access_token

    account = instagram_service.get_primary_account(db, user_id=user_id)
    if not account:
        return JSONResponse(status_code=404, content={"success": False, "message": "No Instagram account connected."})
    try:
        token = get_decrypted_access_token(account)
        container_id = await create_reel_container(token, account.instagram_user_id, video_url, caption)
        return {"success": True, "container_id": container_id}
    except InstagramAPIError as exc:
        return JSONResponse(status_code=exc.status_code, content={"success": False, "error_code": exc.error_code, "message": exc.message, "resolution": exc.resolution})


@router.get("/instagram/reels/{container_id}/status")
async def reel_status(container_id: str, db: Session = Depends(get_db)):
    from app.integrations.instagram.publisher import get_container_status
    from app.integrations.instagram.token_manager import get_decrypted_access_token

    account = instagram_service.get_primary_account(db, user_id=user_id)
    if not account:
        return JSONResponse(status_code=404, content={"success": False, "message": "No Instagram account connected."})
    try:
        token = get_decrypted_access_token(account)
        return await get_container_status(token, container_id)
    except InstagramAPIError as exc:
        return JSONResponse(status_code=exc.status_code, content={"success": False, "error_code": exc.error_code, "message": exc.message})


@router.post("/instagram/reels/publish")
async def publish_reel(container_id: str = Query(...), db: Session = Depends(get_db)):
    from app.integrations.instagram.publisher import publish_reel_container
    from app.integrations.instagram.token_manager import get_decrypted_access_token

    account = instagram_service.get_primary_account(db, user_id=user_id)
    if not account:
        return JSONResponse(status_code=404, content={"success": False, "message": "No Instagram account connected."})
    try:
        token = get_decrypted_access_token(account)
        result = await publish_reel_container(token, account.instagram_user_id, container_id)
        return {"success": True, **result}
    except InstagramAPIError as exc:
        return JSONResponse(status_code=exc.status_code, content={"success": False, "error_code": exc.error_code, "message": exc.message, "resolution": exc.resolution})


@router.get("/instagram/insights/account")
async def account_insights(
    since: str | None = Query(default=None),
    until: str | None = Query(default=None),
    db: Session = Depends(get_db),
    user_id: str = Depends(get_current_user_id),
):
    from app.integrations.instagram.client import fetch_account_insights, fetch_instagram_profile, fetch_permissions
    from app.integrations.instagram.token_manager import get_decrypted_access_token

    account = instagram_service.get_primary_account(db, user_id=user_id)
    if not account:
        return JSONResponse(status_code=404, content={"success": False, "message": "No Instagram account connected."})
    token = get_decrypted_access_token(account)
    perms = await fetch_permissions(token)
    has_insights_perm = "instagram_manage_insights" in perms.get("granted", [])
    profile = await fetch_instagram_profile(token)
    insights = await fetch_account_insights(token, account.instagram_user_id, since=since, until=until)
    return {
        "has_insights_permission": has_insights_perm,
        "followers_count": profile.followers_count,
        "media_count": profile.media_count,
        **insights,
    }


@router.get("/instagram/insights/media/{media_id}")
async def media_insights(
    media_id: str,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_current_user_id),
):
    from app.integrations.instagram.client import fetch_media_insights
    from app.integrations.instagram.token_manager import get_decrypted_access_token

    account = instagram_service.get_primary_account(db, user_id=user_id)
    if not account:
        return JSONResponse(status_code=404, content={"success": False, "message": "No Instagram account connected."})
    token = get_decrypted_access_token(account)
    return await fetch_media_insights(token, media_id)


@router.post("/instagram/publish")
async def publish_content(
    payload: dict,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_current_user_id),
):
    """Unified publishing endpoint for IMAGE, REEL, and CAROUSEL."""
    import asyncio
    from app.integrations.instagram.publisher import (
        create_carousel_container,
        create_image_container,
        create_reel_container,
        get_container_status,
        publish_reel_container,
    )
    from app.integrations.instagram.token_manager import get_decrypted_access_token

    account = instagram_service.get_primary_account(db, user_id=user_id)
    if not account:
        return JSONResponse(status_code=404, content={"success": False, "message": "No Instagram account connected."})

    from app.models.publish_record import PublishRecord

    fmt = str(payload.get("format", "REEL")).upper()
    caption = str(payload.get("caption", ""))
    media_url = str(payload.get("media_url", "")).strip()
    media_urls = payload.get("media_urls") or []
    display_url = media_url or (media_urls[0] if media_urls else None)

    record = PublishRecord(
        user_id=user_id,
        instagram_user_id=account.instagram_user_id,
        format=fmt,
        media_url=display_url,
        caption=caption,
        status="publishing",
    )
    db.add(record)
    db.commit()
    db.refresh(record)

    try:
        token = get_decrypted_access_token(account)
        if fmt == "IMAGE":
            container_id = await create_image_container(token, account.instagram_user_id, media_url, caption)
        elif fmt == "CAROUSEL":
            container_id = await create_carousel_container(token, account.instagram_user_id, media_urls, caption)
        else:
            container_id = await create_reel_container(token, account.instagram_user_id, media_url, caption)

        record.container_id = container_id
        finished = False
        for _ in range(30):
            st = await get_container_status(token, container_id)
            code = st.get("status_code")
            if code == "FINISHED":
                finished = True
                break
            if code == "ERROR":
                record.status = "failed"
                record.error_message = f"Container processing failed: {st}"
                db.commit()
                return JSONResponse(status_code=400, content={"success": False, "message": record.error_message})
            await asyncio.sleep(2)

        if not finished:
            record.status = "failed"
            record.error_message = "Media container is still processing on Meta servers. Please try again in a moment."
            db.commit()
            return JSONResponse(status_code=408, content={"success": False, "message": record.error_message})

        published = await publish_reel_container(token, account.instagram_user_id, container_id)
        record.media_id = published.get("media_id")
        record.permalink = published.get("permalink")
        record.status = "published"
        db.commit()
        return {"success": True, "format": fmt, "container_id": container_id, **published}
    except InstagramAPIError as exc:
        record.status = "failed"
        record.error_message = exc.message
        db.commit()
        return JSONResponse(status_code=exc.status_code, content={"success": False, "error_code": exc.error_code, "message": exc.message, "resolution": exc.resolution})


@router.get("/instagram/history")
def list_publish_history(
    db: Session = Depends(get_db),
    user_id: str = Depends(get_current_user_id),
) -> list[dict]:
    from app.models.publish_record import PublishRecord

    rows = (
        db.query(PublishRecord)
        .filter(PublishRecord.user_id == user_id)
        .order_by(PublishRecord.created_at.desc())
        .all()
    )
    return [
        {
            "id": r.id,
            "format": r.format,
            "media_url": r.media_url,
            "caption": r.caption,
            "container_id": r.container_id,
            "media_id": r.media_id,
            "permalink": r.permalink,
            "status": r.status,
            "error_message": r.error_message,
            "created_at": r.created_at,
        }
        for r in rows
    ]


@router.delete("/instagram/history/{record_id}")
def delete_publish_record(
    record_id: int,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_current_user_id),
) -> dict:
    from app.models.publish_record import PublishRecord

    row = (
        db.query(PublishRecord)
        .filter(PublishRecord.id == record_id, PublishRecord.user_id == user_id)
        .first()
    )
    if not row:
        return {"success": False, "message": "Record not found."}
    db.delete(row)
    db.commit()
    return {"success": True, "message": "Record deleted."}


@router.post("/ai/captions")
def generate_ai_captions(payload: dict, db: Session = Depends(get_db)) -> dict:
    from app.models.auto_publisher import AICaptionHistory
    from app.services.ai_caption_service import generate_captions

    topic = str(payload.get("topic", ""))
    post_type = str(payload.get("post_type", "REEL"))
    language = str(payload.get("language", "Hinglish"))
    tone = str(payload.get("tone", "Engaging"))
    target_audience = str(payload.get("target_audience", "Creators"))

    res = generate_captions(
        topic=topic,
        post_type=post_type,
        language=language,
        tone=tone,
        target_audience=target_audience,
    )
    row = AICaptionHistory(
        topic=topic or "Untitled",
        post_type=post_type,
        language=language,
        tone=tone,
        hook=res.get("hook"),
        main_caption=res["main_caption"],
        cta=res.get("cta"),
        hashtags=res.get("hashtags"),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return {"id": row.id, **res}


@router.get("/ai/history")
def list_ai_caption_history(db: Session = Depends(get_db)) -> list[dict]:
    from app.models.auto_publisher import AICaptionHistory

    rows = db.query(AICaptionHistory).order_by(AICaptionHistory.created_at.desc()).limit(20).all()
    return [
        {
            "id": r.id,
            "topic": r.topic,
            "post_type": r.post_type,
            "language": r.language,
            "tone": r.tone,
            "hook": r.hook,
            "main_caption": r.main_caption,
            "cta": r.cta,
            "hashtags": r.hashtags,
            "created_at": r.created_at,
        }
        for r in rows
    ]


@router.post("/media/upload")
async def upload_media_file(file: UploadFile = File(...)) -> dict:
    """Save an uploaded image or video locally and return its public URL."""
    import uuid
    from pathlib import Path
    from urllib.parse import urlparse

    uploads_dir = Path(__file__).resolve().parents[2] / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    ext = Path(file.filename or "media.bin").suffix.lower() or ".bin"
    safe_name = f"{uuid.uuid4().hex}{ext}"
    dest = uploads_dir / safe_name
    content = await file.read()
    dest.write_bytes(content)

    parsed = urlparse(settings.INSTAGRAM_REDIRECT_URI)
    base_url = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else "http://127.0.0.1:8000"
    return {
        "success": True,
        "filename": safe_name,
        "size_bytes": len(content),
        "public_url": f"{base_url}/api/media/{safe_name}",
    }


@router.get("/media/{filename}")
def serve_media_file(filename: str):
    """Serve an uploaded media file for preview and Meta container ingestion."""
    from pathlib import Path

    safe_name = Path(filename).name
    file_path = Path(__file__).resolve().parents[2] / "uploads" / safe_name
    if not file_path.exists():
        return JSONResponse(status_code=404, content={"success": False, "message": "Media file not found."})
    return FileResponse(path=file_path)


@router.get("/auto-publisher/settings")
def get_auto_publisher_settings(
    db: Session = Depends(get_db),
    user_id: str = Depends(get_current_user_id),
) -> dict:
    from app.services.auto_publisher_service import get_or_create_settings

    s = get_or_create_settings(db, user_id=user_id)
    return {
        "enabled": s.enabled,
        "timezone": s.timezone,
        "frequency": s.frequency,
        "preferred_days": s.preferred_days,
        "default_language": s.default_language,
        "default_tone": s.default_tone,
        "target_audience": s.target_audience,
        "brand_description": s.brand_description,
    }


@router.put("/auto-publisher/settings")
def update_auto_publisher_settings(
    payload: dict,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_current_user_id),
) -> dict:
    from app.services.auto_publisher_service import get_or_create_settings

    s = get_or_create_settings(db, user_id=user_id)
    for field in (
        "enabled",
        "timezone",
        "frequency",
        "preferred_days",
        "default_language",
        "default_tone",
        "target_audience",
        "brand_description",
    ):
        if field in payload:
            setattr(s, field, payload[field])
    db.commit()
    db.refresh(s)
    return {"success": True, "enabled": s.enabled}


@router.get("/auto-publisher/recommendations")
def get_best_time_recommendations(
    timezone: str = Query(default="Asia/Kolkata"),
    content_type: str = Query(default="REEL"),
) -> dict:
    from app.services.auto_publisher_service import get_recommended_slots

    return get_recommended_slots(timezone, content_type)


@router.get("/auto-publisher/queue")
def list_scheduled_queue(
    db: Session = Depends(get_db),
    user_id: str = Depends(get_current_user_id),
) -> list[dict]:
    from app.models.auto_publisher import ScheduledPost

    rows = (
        db.query(ScheduledPost)
        .filter(ScheduledPost.user_id == user_id)
        .order_by(ScheduledPost.scheduled_for.asc())
        .all()
    )
    return [
        {
            "id": r.id,
            "format": r.format,
            "media_url": r.media_url,
            "caption": r.caption,
            "hashtags": r.hashtags,
            "scheduled_for": r.scheduled_for,
            "status": r.status,
            "attempts": r.attempts,
            "media_id": r.media_id,
            "permalink": r.permalink,
            "error_message": r.error_message,
        }
        for r in rows
    ]


@router.post("/auto-publisher/schedule")
def schedule_post(
    payload: dict,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_current_user_id),
) -> dict:
    from datetime import datetime
    from app.models.auto_publisher import ScheduledPost

    scheduled_for = datetime.fromisoformat(str(payload["scheduled_for"]).replace("Z", "+00:00"))
    post = ScheduledPost(
        format=str(payload.get("format", "REEL")).upper(),
        media_url=str(payload["media_url"]).strip(),
        caption=str(payload.get("caption", "")),
        hashtags=payload.get("hashtags"),
        scheduled_for=scheduled_for,
        status="scheduled",
    )
    db.add(post)
    db.commit()
    db.refresh(post)
    return {"success": True, "id": post.id, "status": post.status}


@router.post("/auto-publisher/queue/{post_id}/publish-now")
async def publish_scheduled_now(post_id: int, db: Session = Depends(get_db)) -> dict:
    from app.models.auto_publisher import ScheduledPost
    from app.services.auto_publisher_service import execute_scheduled_post

    post = db.query(ScheduledPost).filter(ScheduledPost.id == post_id).first()
    if not post:
        return {"success": False, "message": "Scheduled post not found."}
    updated = await execute_scheduled_post(db, post)
    return {"success": updated.status == "published", "status": updated.status, "media_id": updated.media_id, "error_message": updated.error_message}


@router.delete("/auto-publisher/queue/{post_id}")
def cancel_scheduled_post(post_id: int, db: Session = Depends(get_db)) -> dict:
    from app.models.auto_publisher import ScheduledPost

    post = db.query(ScheduledPost).filter(ScheduledPost.id == post_id).first()
    if not post:
        return {"success": False, "message": "Scheduled post not found."}
    db.delete(post)
    db.commit()
    return {"success": True}


@router.get("/dashboard/summary")
def dashboard_summary(db: Session = Depends(get_db)) -> dict:
    """Return real database counts, next scheduled post, upcoming 5, and recent activity."""
    from app.models.auto_publisher import ScheduledPost
    from app.models.publish_record import PublishRecord

    scheduled = (
        db.query(ScheduledPost)
        .filter(ScheduledPost.status == "scheduled")
        .order_by(ScheduledPost.scheduled_for.asc())
        .all()
    )
    awaiting = (
        db.query(ScheduledPost)
        .filter(ScheduledPost.status.in_(["draft", "awaiting_approval"]))
        .count()
    )
    published_rows = (
        db.query(PublishRecord)
        .filter(PublishRecord.status == "published")
        .order_by(PublishRecord.created_at.desc())
        .all()
    )
    failed_count = (
        db.query(ScheduledPost).filter(ScheduledPost.status == "failed").count()
        + db.query(PublishRecord).filter(PublishRecord.status == "failed").count()
    )

    def _serialize_sched(r: ScheduledPost) -> dict:
        return {
            "id": r.id,
            "format": r.format,
            "caption": r.caption,
            "hashtags": r.hashtags,
            "scheduled_for": r.scheduled_for,
            "status": r.status,
        }

    return {
        "counts": {
            "scheduled": len(scheduled),
            "awaiting_approval": awaiting,
            "published": len(published_rows),
            "failed": failed_count,
        },
        "next_scheduled": _serialize_sched(scheduled[0]) if scheduled else None,
        "upcoming": [_serialize_sched(r) for r in scheduled[:5]],
        "recent_activity": [
            {
                "id": r.id,
                "format": r.format,
                "caption": r.caption,
                "status": r.status,
                "permalink": r.permalink,
                "created_at": r.created_at,
            }
            for r in published_rows[:5]
        ],
    }


@router.get("/calendar")
def get_calendar_posts(
    start: str | None = Query(default=None),
    end: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> list[dict]:
    """Return real scheduled, draft, published, failed, and cancelled posts for the Calendar."""
    from datetime import datetime
    from app.models.auto_publisher import ScheduledPost

    q = db.query(ScheduledPost)
    if start:
        start_dt = datetime.fromisoformat(start.replace("Z", "+00:00"))
        q = q.filter(ScheduledPost.scheduled_for >= start_dt)
    if end:
        end_dt = datetime.fromisoformat(end.replace("Z", "+00:00"))
        q = q.filter(ScheduledPost.scheduled_for <= end_dt)

    rows = q.order_by(ScheduledPost.scheduled_for.asc()).all()
    return [
        {
            "id": r.id,
            "format": r.format,
            "media_url": r.media_url,
            "caption": r.caption,
            "hashtags": r.hashtags,
            "scheduled_for": r.scheduled_for,
            "status": r.status,
            "attempts": r.attempts,
            "media_id": r.media_id,
            "permalink": r.permalink,
            "error_message": r.error_message,
        }
        for r in rows
    ]


@router.patch("/posts/{post_id}")
def update_scheduled_post(post_id: int, payload: dict, db: Session = Depends(get_db)) -> dict:
    from app.models.auto_publisher import ScheduledPost

    post = db.query(ScheduledPost).filter(ScheduledPost.id == post_id).first()
    if not post:
        return JSONResponse(status_code=404, content={"success": False, "message": "Post not found."})
    if "caption" in payload:
        post.caption = str(payload["caption"])
    if "hashtags" in payload:
        post.hashtags = str(payload["hashtags"])
    db.commit()
    return {"success": True, "id": post.id}


@router.post("/posts/{post_id}/reschedule")
def reschedule_post(post_id: int, payload: dict, db: Session = Depends(get_db)) -> dict:
    from datetime import datetime
    from app.models.auto_publisher import ScheduledPost

    post = db.query(ScheduledPost).filter(ScheduledPost.id == post_id).first()
    if not post:
        return JSONResponse(status_code=404, content={"success": False, "message": "Post not found."})
    if post.status == "published":
        return JSONResponse(status_code=400, content={"success": False, "message": "Cannot reschedule a published post."})
    post.scheduled_for = datetime.fromisoformat(str(payload["scheduled_for"]).replace("Z", "+00:00"))
    if post.status == "cancelled":
        post.status = "scheduled"
    db.commit()
    return {"success": True, "id": post.id, "scheduled_for": post.scheduled_for}


@router.post("/posts/{post_id}/cancel")
def cancel_post(post_id: int, db: Session = Depends(get_db)) -> dict:
    from app.models.auto_publisher import ScheduledPost

    post = db.query(ScheduledPost).filter(ScheduledPost.id == post_id).first()
    if not post:
        return JSONResponse(status_code=404, content={"success": False, "message": "Post not found."})
    if post.status == "published":
        return JSONResponse(status_code=400, content={"success": False, "message": "Cannot cancel a published post."})
    post.status = "cancelled"
    db.commit()
    return {"success": True, "id": post.id, "status": post.status}


@router.post("/posts/{post_id}/retry")
async def retry_failed_post(post_id: int, db: Session = Depends(get_db)) -> dict:
    from app.models.auto_publisher import ScheduledPost
    from app.services.auto_publisher_service import execute_scheduled_post

    post = db.query(ScheduledPost).filter(ScheduledPost.id == post_id).first()
    if not post:
        return JSONResponse(status_code=404, content={"success": False, "message": "Post not found."})
    if post.status != "failed" or post.media_id:
        return JSONResponse(status_code=400, content={"success": False, "message": "Post is not eligible for retry."})
    updated = await execute_scheduled_post(db, post)
    return {"success": updated.status == "published", "status": updated.status, "error_message": updated.error_message}


@router.post("/ai/transcribe")
async def transcribe_uploaded_video(payload: dict, db: Session = Depends(get_db)) -> dict:
    """Extract audio with FFmpeg and transcribe an uploaded video file."""
    from pathlib import Path
    from app.services.transcription_service import transcribe_video_file

    filename = Path(str(payload.get("filename", ""))).name
    if not filename:
        return JSONResponse(status_code=400, content={"success": False, "message": "filename is required."})

    video_path = Path(__file__).resolve().parents[2] / "uploads" / filename
    record = await transcribe_video_file(db, filename, video_path)
    return {
        "id": record.id,
        "status": record.status,
        "transcript_text": record.transcript_text,
        "detected_language": record.detected_language,
        "duration_seconds": record.duration_seconds,
        "error_message": record.error_message,
    }


@router.get("/ai/transcriptions/{transcription_id}")
def get_transcription(transcription_id: int, db: Session = Depends(get_db)) -> dict:
    from app.models.auto_publisher import VideoTranscription

    record = db.query(VideoTranscription).filter(VideoTranscription.id == transcription_id).first()
    if not record:
        return JSONResponse(status_code=404, content={"success": False, "message": "Transcription not found."})
    return {
        "id": record.id,
        "status": record.status,
        "transcript_text": record.transcript_text,
        "detected_language": record.detected_language,
        "duration_seconds": record.duration_seconds,
        "error_message": record.error_message,
    }


@router.patch("/ai/transcriptions/{transcription_id}")
def update_transcription(transcription_id: int, payload: dict, db: Session = Depends(get_db)) -> dict:
    from app.models.auto_publisher import VideoTranscription

    record = db.query(VideoTranscription).filter(VideoTranscription.id == transcription_id).first()
    if not record:
        return JSONResponse(status_code=404, content={"success": False, "message": "Transcription not found."})
    record.transcript_text = str(payload.get("transcript_text", ""))
    db.commit()
    return {"success": True, "id": record.id, "transcript_text": record.transcript_text}


@router.post("/ai/captions-from-transcript")
async def generate_captions_from_video_transcript(payload: dict) -> dict:
    from app.services.ai_caption_service import generate_captions_from_transcript

    transcript_text = str(payload.get("transcript_text", "")).strip()
    if not transcript_text:
        return JSONResponse(status_code=400, content={"success": False, "message": "transcript_text is required."})

    return await generate_captions_from_transcript(
        transcript_text=transcript_text,
        post_type=str(payload.get("post_type", "REEL")),
        language=str(payload.get("language", "Hinglish")),
        tone=str(payload.get("tone", "Engaging")),
        target_audience=str(payload.get("target_audience", "Creators")),
    )


@router.get("/strategy/best-time")
def strategy_best_time(
    timezone: str = Query(default="Asia/Kolkata"),
    content_type: str = Query(default="REEL"),
    db: Session = Depends(get_db),
) -> dict:
    from app.services.strategy_service import recommend_best_time

    return recommend_best_time(db, timezone_name=timezone, content_type=content_type)


@router.get("/strategy/ideas")
async def strategy_ideas(
    niche: str = Query(default="Technology"),
    language: str = Query(default="Hinglish"),
    count: int = Query(default=3, ge=1, le=10),
    custom_topic: str = Query(default=""),
    db: Session = Depends(get_db),
) -> dict:
    from app.services.strategy_service import generate_content_ideas

    ideas = await generate_content_ideas(db, niche=niche, language=language, count=count, custom_topic=custom_topic)
    return {"niche": niche, "language": language, "source": "AI-generated", "ideas": ideas}


@router.post("/strategy/ideas/save")
def save_strategy_idea(payload: dict, db: Session = Depends(get_db)) -> dict:
    from app.models.auto_publisher import ContentIdea

    idea = ContentIdea(
        title=str(payload.get("title", "Untitled Idea")),
        topic=str(payload.get("topic", "General")),
        category=str(payload.get("category", "General")),
        concept=str(payload.get("concept", "")),
        hook=str(payload.get("hook", "")),
        script_outline=payload.get("script_outline"),
        cta=payload.get("cta"),
        hashtags=payload.get("hashtags"),
        suggested_duration=payload.get("suggested_duration"),
        recommended_date=payload.get("recommended_date"),
        recommended_time=payload.get("recommended_time"),
        status="saved",
    )
    db.add(idea)
    db.commit()
    db.refresh(idea)
    return {"success": True, "id": idea.id}


@router.get("/strategy/plan")
async def strategy_content_plan(
    days: int = Query(default=7, ge=1, le=30),
    niche: str = Query(default="Technology"),
    language: str = Query(default="Hinglish"),
    db: Session = Depends(get_db),
) -> dict:
    from app.services.strategy_service import generate_content_plan

    return await generate_content_plan(db, days=days, niche=niche, language=language)
