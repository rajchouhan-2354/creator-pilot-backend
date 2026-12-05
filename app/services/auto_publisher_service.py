import asyncio
from datetime import datetime, timezone
from sqlalchemy.orm import Session
from app.core.logging_config import logger
from app.integrations.instagram.publisher import (
    create_image_container,
    create_reel_container,
    get_container_status,
    publish_reel_container,
)
from app.integrations.instagram.token_manager import get_decrypted_access_token, is_token_expired
from app.models.auto_publisher import AutoPublisherSettings, ScheduledPost
from app.models.publish_record import PublishRecord
from app.services import instagram_service


def get_recommended_slots(timezone_name: str = "Asia/Kolkata", content_type: str = "REEL") -> dict:
    """Return estimated best posting windows (clearly labeled as estimated)."""
    windows = {
        "REEL": ["09:00", "13:00", "19:30", "21:00"],
        "IMAGE": ["11:00", "17:00", "20:00"],
        "CAROUSEL": ["10:00", "15:00", "19:00"],
    }
    return {
        "timezone": timezone_name,
        "content_type": content_type.upper(),
        "source": "estimated",
        "note": "Estimated windows (Instagram Insights permission not yet granted).",
        "recommended_times": windows.get(content_type.upper(), windows["REEL"]),
    }


def get_or_create_settings(db: Session, user_id: str = "local-user") -> AutoPublisherSettings:
    row = (
        db.query(AutoPublisherSettings)
        .filter(AutoPublisherSettings.user_id == user_id)
        .first()
    )
    if not row:
        row = AutoPublisherSettings(user_id=user_id)
        db.add(row)
        db.commit()
        db.refresh(row)
    return row


async def execute_scheduled_post(db: Session, post: ScheduledPost) -> ScheduledPost:
    """Execute a single scheduled post with duplicate-publishing protection."""
    if post.media_id or post.status == "published":
        return post

    if post.instagram_account_id is not None:
        from app.models.instagram_account import InstagramAccount

        account = (
            db.query(InstagramAccount)
            .filter(
                InstagramAccount.id == post.instagram_account_id,
                InstagramAccount.user_id == post.user_id,
            )
            .first()
        )
    else:
        account = instagram_service.get_primary_account(db, user_id=post.user_id)
    if not account:
        post.status = "failed"
        post.error_message = "No connected Instagram account."
        db.commit()
        return post

    if is_token_expired(account):
        post.status = "failed"
        post.error_message = "Instagram access token has expired."
        db.commit()
        return post

    post.status = "publishing"
    post.attempts += 1
    db.commit()

    full_caption = "\n\n".join(p for p in [post.caption.strip(), (post.hashtags or "").strip()] if p)
    try:
        token = get_decrypted_access_token(account)
        if post.format.upper() == "IMAGE":
            container_id = await create_image_container(token, account.instagram_user_id, post.media_url, full_caption)
        else:
            container_id = await create_reel_container(token, account.instagram_user_id, post.media_url, full_caption)

        post.container_id = container_id
        finished = False
        for _ in range(30):
            st = await get_container_status(token, container_id)
            if st.get("status_code") == "FINISHED":
                finished = True
                break
            if st.get("status_code") == "ERROR":
                raise RuntimeError(f"Container error: {st}")
            await asyncio.sleep(2)

        if not finished:
            raise RuntimeError("Container processing timed out.")

        published = await publish_reel_container(token, account.instagram_user_id, container_id)
        post.media_id = published.get("media_id")
        post.permalink = published.get("permalink")
        post.status = "published"
        post.error_message = None

        db.add(
            PublishRecord(
                instagram_user_id=account.instagram_user_id,
                format=post.format.upper(),
                media_url=post.media_url,
                caption=full_caption,
                container_id=container_id,
                media_id=post.media_id,
                permalink=post.permalink,
                status="published",
            )
        )
        db.commit()
        return post
    except Exception as exc:
        err_msg = getattr(exc, "message", None) or str(exc) or repr(exc)
        post.status = "failed"
        post.error_message = err_msg
        db.commit()
        logger.error("Auto Publisher failed for scheduled_post id=%s: %s", post.id, err_msg)
        return post


async def process_due_scheduled_posts(db: Session) -> int:
    """Process all due scheduled posts when Auto Publisher is enabled."""
    cfg = get_or_create_settings(db)
    if not cfg.enabled:
        return 0

    now = datetime.now(timezone.utc)
    due = (
        db.query(ScheduledPost)
        .filter(ScheduledPost.status == "scheduled", ScheduledPost.scheduled_for <= now)
        .order_by(ScheduledPost.scheduled_for.asc())
        .all()
    )
    count = 0
    for post in due:
        await execute_scheduled_post(db, post)
        count += 1
    return count
