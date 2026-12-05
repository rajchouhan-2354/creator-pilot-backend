from datetime import datetime, timezone
from sqlalchemy import Boolean, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column
from app.database.session import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class AutoPublisherSettings(Base):
    """Persistent configuration for AI Auto Publisher and Smart Scheduling."""

    __tablename__ = "auto_publisher_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, default="local-user", index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    timezone: Mapped[str] = mapped_column(String(64), nullable=False, default="Asia/Kolkata")
    frequency: Mapped[str] = mapped_column(String(32), nullable=False, default="daily")  # daily, weekly
    preferred_days: Mapped[str] = mapped_column(String(128), nullable=False, default="Mon,Wed,Fri")
    default_language: Mapped[str] = mapped_column(String(32), nullable=False, default="English")
    default_tone: Mapped[str] = mapped_column(String(32), nullable=False, default="Engaging")
    target_audience: Mapped[str] = mapped_column(String(128), nullable=False, default="Creators")
    brand_description: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class ScheduledPost(Base):
    """Persistent scheduled Instagram posts for the durable Auto Publisher worker."""

    __tablename__ = "scheduled_posts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, default="local-user", index=True)
    instagram_account_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    format: Mapped[str] = mapped_column(String(32), nullable=False, default="REEL")
    media_url: Mapped[str] = mapped_column(Text, nullable=False)
    caption: Mapped[str] = mapped_column(Text, nullable=False)
    hashtags: Mapped[str | None] = mapped_column(Text, nullable=True)
    scheduled_for: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="scheduled", index=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    container_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    media_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    permalink: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class AICaptionHistory(Base):
    """Stores AI-generated captions and hashtags for reuse."""

    __tablename__ = "ai_caption_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, default="local-user", index=True)
    topic: Mapped[str] = mapped_column(String(255), nullable=False)
    post_type: Mapped[str] = mapped_column(String(32), nullable=False, default="REEL")
    language: Mapped[str] = mapped_column(String(32), nullable=False, default="Hinglish")
    tone: Mapped[str] = mapped_column(String(32), nullable=False, default="Engaging")
    hook: Mapped[str | None] = mapped_column(Text, nullable=True)
    main_caption: Mapped[str] = mapped_column(Text, nullable=False)
    cta: Mapped[str | None] = mapped_column(Text, nullable=True)
    hashtags: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class VideoTranscription(Base):
    """Stores video audio extraction and speech-to-text transcription results."""

    __tablename__ = "video_transcriptions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    media_filename: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    transcript_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    detected_language: Mapped[str | None] = mapped_column(String(32), nullable=True)
    duration_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    transcription_provider: Mapped[str] = mapped_column(String(64), nullable=False, default="openai")
    transcription_model: Mapped[str] = mapped_column(String(64), nullable=False, default="whisper-1")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="queued")
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class ContentIdea(Base):
    """Stores AI-generated content ideas and planning suggestions."""

    __tablename__ = "content_ideas"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    topic: Mapped[str] = mapped_column(String(255), nullable=False)
    category: Mapped[str] = mapped_column(String(64), nullable=False, default="General")
    concept: Mapped[str] = mapped_column(Text, nullable=False)
    hook: Mapped[str] = mapped_column(Text, nullable=False)
    script_outline: Mapped[str | None] = mapped_column(Text, nullable=True)
    cta: Mapped[str | None] = mapped_column(Text, nullable=True)
    hashtags: Mapped[str | None] = mapped_column(Text, nullable=True)
    suggested_duration: Mapped[str | None] = mapped_column(String(32), nullable=True)
    recommended_date: Mapped[str | None] = mapped_column(String(32), nullable=True)
    recommended_time: Mapped[str | None] = mapped_column(String(32), nullable=True)
    recommendation_source: Mapped[str] = mapped_column(String(32), nullable=False, default="Estimated")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="idea")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
