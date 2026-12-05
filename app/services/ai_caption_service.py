def generate_captions(
    topic: str,
    post_type: str = "REEL",
    language: str = "English",
    tone: str = "Engaging",
    target_audience: str = "Creators",
) -> dict:
    """Generate structured Instagram captions and hashtags (free-first template/provider interface)."""
    clean_topic = topic.strip() or "your latest update"
    lang = language.strip().lower()

    if lang == "hindi":
        hook = f"{clean_topic} के बारे में यह बात हर किसी को जाननी चाहिए!"
        main = f"{hook}\n\n{target_audience} के लिए खास तौर पर तैयार किया गया। अपनी राय कमेंट में बताएं।"
        alts = [
            f"{clean_topic}: आसान और असरदार तरीका।",
            f"क्या आपने {clean_topic} को इस नजरिए से देखा है?",
            f"{clean_topic} पर हमारा नया {post_type.lower()} देखें और सेव करें।",
        ]
        cta = "इस पोस्ट को सेव करें और दोस्तों के साथ शेयर करें!"
    elif lang == "hinglish":
        hook = f"{clean_topic} ke baare mein yeh secret aapko zaroor pata hona chahiye!"
        main = f"{hook}\n\nSpecially {target_audience} ke liye ({tone} vibe). Comments mein apna opinion batayein!"
        alts = [
            f"{clean_topic} — simple, practical aur actionable.",
            f"Kya aapne {clean_topic} try kiya hai? Neeche comment karein!",
            f"Save this {post_type.lower()} for later!",
        ]
        cta = "Save karein aur apne creator friends ke saath share karein!"
    else:
        hook = f"Here is what most {target_audience.lower()} miss about {clean_topic}:"
        main = f"{hook}\n\nCrafted in a {tone.lower()} tone for {target_audience}. Drop your thoughts below."
        alts = [
            f"{clean_topic}: simple, practical, and worth saving.",
            f"Quick breakdown of {clean_topic} for {target_audience}.",
            f"Watch till the end for the key takeaway on {clean_topic}.",
        ]
        cta = "Save this post and share it with someone who needs it!"

    slug = "".join(ch for ch in clean_topic.lower() if ch.isalnum())[:18] or "creatorpilot"
    hashtags = [
        f"#{slug}",
        "#creatorpilot",
        "#instagramgrowth",
        "#contentcreator",
        "#reelsindia" if lang in ("hindi", "hinglish") else "#digitalcreator",
    ]

    return {
        "hook": hook,
        "main_caption": main,
        "alternatives": alts,
        "cta": cta,
        "hashtags": " ".join(hashtags),
    }


async def generate_captions_from_transcript(
    transcript_text: str,
    post_type: str = "REEL",
    language: str = "Hinglish",
    tone: str = "Engaging",
    target_audience: str = "Creators",
) -> dict:
    """Generate video-specific Instagram captions grounded in the actual transcript."""
    from app.core.config import settings
    from app.services.transcription_service import clean_transcript
    import httpx
    import json

    clean_text = clean_transcript(transcript_text)
    if not clean_text:
        raise ValueError("Transcript text is empty; cannot generate transcript-based caption.")

    api_key = settings.AI_API_KEY.strip() or settings.TRANSCRIPTION_API_KEY.strip()
    if api_key and settings.AI_PROVIDER.lower() == "gemini":
        model = settings.AI_MODEL or "gemini-3.5-flash-lite"
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
        prompt = (
            f"You are an expert Instagram content strategist.\n"
            f"Read this cleaned video transcript and understand the central story, characters, and message:\n"
            f"\"\"\"{clean_text}\"\"\"\n\n"
            f"Write a fresh, engaging Instagram caption in {language} with a {tone} tone for {target_audience} ({post_type}).\n"
            f"Rules:\n"
            f"- NEVER copy or repeat the transcript word-for-word.\n"
            f"- Summarize the central story/message in your own natural words.\n"
            f"- Never include model names, env vars, or technical strings.\n"
            f"- Return ONLY JSON with keys: hook, main_caption, cta, hashtags (space-separated string of 4-6 relevant hashtags), content_summary."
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
                raw = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
                parsed = json.loads(raw)
                return {
                    "hook": parsed.get("hook", ""),
                    "main_caption": parsed.get("main_caption", ""),
                    "alternatives": [],
                    "cta": parsed.get("cta", ""),
                    "hashtags": parsed.get("hashtags", ""),
                    "summary": parsed.get("summary", ""),
                }
        except Exception:
            pass

    if api_key and settings.AI_PROVIDER.lower() != "gemini":
        url = f"{settings.AI_BASE_URL.rstrip('/')}/chat/completions"
        prompt = (
            f"You are an Instagram content strategist. Based ONLY on this video transcript:\n"
            f"\"\"\"{clean_transcript}\"\"\"\n\n"
            f"Generate a JSON object with keys: hook, main_caption, cta, hashtags (space-separated string), summary, category.\n"
            f"Language: {language}. Tone: {tone}. Target audience: {target_audience}. Format: {post_type}.\n"
            f"Do not invent facts not present in the transcript."
        )
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(
                    url,
                    headers={"Authorization": f"Bearer {api_key}"},
                    json={
                        "model": settings.AI_MODEL,
                        "messages": [{"role": "user", "content": prompt}],
                        "response_format": {"type": "json_object"},
                    },
                )
            if resp.status_code < 400:
                content = resp.json()["choices"][0]["message"]["content"]
                parsed = json.loads(content)
                return {
                    "hook": parsed.get("hook", ""),
                    "main_caption": parsed.get("main_caption", ""),
                    "alternatives": [],
                    "cta": parsed.get("cta", ""),
                    "hashtags": parsed.get("hashtags", ""),
                    "summary": parsed.get("summary", ""),
                }
        except Exception:
            pass

    # Fallback: grounded directly in the first sentence/keywords of the cleaned transcript
    snippet = clean_text[:160].rstrip()
    return generate_captions(
        topic=snippet,
        post_type=post_type,
        language=language,
        tone=tone,
        target_audience=target_audience,
    )
