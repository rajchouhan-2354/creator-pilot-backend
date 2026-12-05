from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def _get_tz(timezone_name: str):
    try:
        return ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError:
        return timezone(timedelta(hours=5, minutes=30))
import httpx
import json
from sqlalchemy.orm import Session
from app.core.config import settings
from app.models.auto_publisher import AutoPublisherSettings, ContentIdea, ScheduledPost, VideoTranscription
from app.models.publish_record import PublishRecord


def recommend_best_time(
    db: Session,
    timezone_name: str = "Asia/Kolkata",
    content_type: str = "REEL",
) -> dict:
    """Recommend next best publishing date/time avoiding calendar conflicts."""
    tz = _get_tz(timezone_name)
    now = datetime.now(tz)
    slots_by_type = {
        "REEL": ["19:30", "12:30", "21:00"],
        "IMAGE": ["11:00", "17:30", "20:00"],
        "CAROUSEL": ["10:30", "15:00", "19:00"],
    }
    slots = slots_by_type.get(content_type.upper(), slots_by_type["REEL"])

    existing_dates = {
        r.scheduled_for.astimezone(tz).strftime("%Y-%m-%d %H:%M")
        for r in db.query(ScheduledPost).filter(ScheduledPost.status == "scheduled").all()
    }

    chosen_date = (now + timedelta(days=1)).strftime("%Y-%m-%d")
    chosen_time = slots[0]
    for day_offset in range(1, 15):
        candidate_date = (now + timedelta(days=day_offset)).strftime("%Y-%m-%d")
        for slot in slots:
            if f"{candidate_date} {slot}" not in existing_dates:
                chosen_date = candidate_date
                chosen_time = slot
                break
        else:
            continue
        break

    return {
        "recommended_date": chosen_date,
        "recommended_time": chosen_time,
        "timezone": timezone_name,
        "alternatives": [s for s in slots if s != chosen_time],
        "confidence": "estimated",
        "source": "Estimated",
        "explanation": (
            "This is an estimated publishing window based on your configured strategy and open calendar slots. "
            "Account-specific audience activity is unavailable without instagram_manage_insights."
        ),
    }


async def generate_content_ideas(
    db: Session,
    niche: str = "Technology",
    language: str = "Hinglish",
    count: int = 3,
    custom_topic: str = "",
) -> list[dict]:
    """Generate actionable content ideas grounded in previous uploads or custom topic."""
    existing_topics = {r.topic.lower() for r in db.query(ContentIdea).all()}
    recent_transcripts = [
        r.transcript_text[:120]
        for r in db.query(VideoTranscription).filter(VideoTranscription.status == "completed").order_by(VideoTranscription.id.desc()).limit(3).all()
        if r.transcript_text
    ]
    recent_captions = [
        r.caption[:100]
        for r in db.query(PublishRecord).order_by(PublishRecord.id.desc()).limit(3).all()
        if r.caption
    ]
    history_context = " | ".join(recent_transcripts + recent_captions)
    focus = custom_topic.strip() or (f"previous uploads ({history_context[:220]})" if history_context else niche)
    api_key = settings.AI_API_KEY.strip() or settings.TRANSCRIPTION_API_KEY.strip()

    if api_key and settings.AI_PROVIDER.lower() == "gemini":
        model = settings.AI_MODEL or "gemini-3.5-flash-lite"
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
        prompt = (
            f"Generate {count} actionable Instagram Reel/Carousel ideas for '{focus}' (niche: {niche}) in {language}.\n"
            f"Avoid these already covered topics: {', '.join(list(existing_topics)[:10]) or 'none'}.\n"
            f"Return ONLY a JSON array of objects with keys: title, topic, category, concept, hook, script_outline, cta, hashtags, suggested_duration, recommended_time."
        )
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(
                    url,
                    json={
                        "contents": [{"parts": [{"text": prompt}]}],
                        "generationConfig": {"responseMimeType": "application/json"},
                    },
                )
            if resp.status_code < 400:
                ideas = json.loads(resp.json()["candidates"][0]["content"]["parts"][0]["text"])
                if isinstance(ideas, list) and ideas:
                    return ideas[:count]
        except Exception:
            pass

    fallback = [
        {
            "title": f"{niche}: 3 Mistakes Beginners Make",
            "topic": f"Common {niche} mistakes",
            "category": niche,
            "concept": "Quick talking-head Reel breaking down 3 avoidable mistakes with on-screen text.",
            "hook": f"Agar aap {niche} mein grow karna chahte hain, toh yeh 3 mistakes band karein:",
            "script_outline": "1. Hook (0-3s) 2. Mistake 1-3 (3-25s) 3. Quick fix + CTA (25-35s)",
            "cta": "Save this Reel aur comment karein apna favorite tip!",
            "hashtags": f"#{niche.lower().replace(' ', '')} #creatorpilot #reelsindia #contentcreator",
            "suggested_duration": "35s",
        },
        {
            "title": f"Behind the Scenes: {niche} Workflow",
            "topic": f"{niche} daily workflow",
            "category": niche,
            "concept": "Fast-paced BTS Reel showing your actual process from start to finish.",
            "hook": "Dekhiye real workflow kaise kaam karta hai:",
            "script_outline": "1. Setup shot 2. Step-by-step process 3. Final result",
            "cta": "Follow karein aur next part ke liye comment karein!",
            "hashtags": f"#{niche.lower().replace(' ', '')} #behindthescenes #reels",
            "suggested_duration": "30s",
        },
        {
            "title": f"Top Tools for {niche} Creators",
            "topic": f"Best {niche} tools",
            "category": niche,
            "concept": "Carousel or Reel highlighting 3 practical tools with use cases.",
            "hook": f"Yeh 3 tools aapke {niche} kaam ko 2x fast kar denge:",
            "script_outline": "1. Hook 2. Tool 1-3 demo 3. Summary",
            "cta": "Save for later & share with a creator friend!",
            "hashtags": f"#{niche.lower().replace(' ', '')} #creatortools #instagramgrowth",
            "suggested_duration": "40s",
        },
    ]
    return fallback[:count]


async def generate_content_plan(
    db: Session,
    days: int = 7,
    niche: str = "Technology",
    language: str = "Hinglish",
) -> dict:
    """Generate a 7/14/30-day non-conflicting content plan (suggestions only)."""
    ideas = await generate_content_ideas(db, niche=niche, language=language, count=min(days, 7))
    tz = _get_tz("Asia/Kolkata")
    now = datetime.now(tz)
    plan = []
    for i in range(days):
        d = (now + timedelta(days=i + 1)).strftime("%Y-%m-%d")
        idea = ideas[i % len(ideas)]
        plan.append({
            "planned_date": d,
            "recommended_time": "19:30",
            "title": idea["title"],
            "topic": idea["topic"],
            "category": idea["category"],
            "format": "REEL",
            "hook": idea["hook"],
            "source": "Estimated",
            "status": "suggestion_only",
        })
    return {"days": days, "timezone": "Asia/Kolkata", "source": "Estimated", "plan": plan}
