import re
import subprocess
import tempfile
from pathlib import Path
import httpx
from sqlalchemy.orm import Session
from app.core.config import settings
from app.core.logging_config import logger
from app.models.auto_publisher import VideoTranscription


class TranscriptionError(RuntimeError):
    """Raised when audio extraction or speech-to-text transcription fails."""


_LEAK_PATTERNS = [
    re.compile(r"\b[A-Za-z0-9_]*?(?:AI_MODEL|AI_API_KEY|AI_PROVIDER|TRANSCRIPTION_[A-Z_]+|META_[A-Z_]+|FERNET_KEY)\s*=\s*\S+", re.IGNORECASE),
    re.compile(r"\b(?:gemini-\d+(?:\.\d+)?-\w+|gpt-\d[\w-]*|whisper-\d+)\b", re.IGNORECASE),
]


def clean_transcript(raw_text: str) -> str:
    """Remove leaked env/model strings and normalize whitespace while preserving spoken content."""
    cleaned = raw_text or ""
    for pat in _LEAK_PATTERNS:
        cleaned = pat.sub("", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def extract_audio_with_ffmpeg(video_path: Path, audio_path: Path) -> None:
    """Extract mono 16kHz MP3 audio from a video file using FFmpeg."""
    if not video_path.exists():
        raise TranscriptionError("Uploaded video file not found.")

    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(video_path),
        "-vn",
        "-acodec",
        "libmp3lame",
        "-ar",
        "16000",
        "-ac",
        "1",
        str(audio_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if proc.returncode != 0 or not audio_path.exists() or audio_path.stat().st_size == 0:
        stderr = (proc.stderr or "").lower()
        if "does not contain any stream" in stderr or "no audio" in stderr:
            raise TranscriptionError("NO_SPEECH_OR_AUDIO_STREAM")
        raise TranscriptionError(f"FFmpeg audio extraction failed: {proc.stderr[-300:]}")


async def call_transcription_api(audio_path: Path) -> dict:
    """Send extracted audio to Gemini (Google AI Studio) or OpenAI-compatible endpoint."""
    import base64
    import json

    api_key = settings.TRANSCRIPTION_API_KEY.strip() or settings.AI_API_KEY.strip()
    if not api_key:
        raise TranscriptionError(
            "TRANSCRIPTION_API_KEY is not configured in .env. Set your Google AI Studio key to transcribe videos."
        )

    if settings.TRANSCRIPTION_PROVIDER.lower() == "gemini":
        model = settings.TRANSCRIPTION_MODEL or "gemini-2.0-flash"
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
        audio_b64 = base64.b64encode(audio_path.read_bytes()).decode("utf-8")
        body = {
            "contents": [
                {
                    "parts": [
                        {
                            "text": (
                                "Transcribe the speech in this audio accurately (supports Hindi, English, Hinglish). "
                                "Return ONLY JSON with keys: text (string), language (string). "
                                "If there is no speech, return {\"text\": \"\", \"language\": \"none\"}."
                            )
                        },
                        {"inline_data": {"mime_type": "audio/mp3", "data": audio_b64}},
                    ]
                }
            ],
            "generationConfig": {"responseMimeType": "application/json"},
        }
        models_to_try = [model] + (["gemini-3.5-flash-lite"] if model != "gemini-3.5-flash-lite" else [])
        resp = None
        for idx, m in enumerate(models_to_try):
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent?key={api_key}"
            try:
                async with httpx.AsyncClient(timeout=120.0) as client:
                    resp = await client.post(url, json=body)
            except httpx.RequestError as exc:
                raise TranscriptionError(f"Gemini API unreachable: {exc}") from exc
            if resp.status_code not in (429, 503) or idx == len(models_to_try) - 1:
                break
        assert resp is not None
        if resp.status_code >= 400:
            raise TranscriptionError(f"Gemini API error ({resp.status_code}): {resp.text[:300]}")
        raw_text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
        parsed = json.loads(raw_text)
        return {
            "text": str(parsed.get("text") or "").strip(),
            "language": parsed.get("language"),
            "duration": None,
        }

    url = f"{settings.TRANSCRIPTION_BASE_URL.rstrip('/')}/audio/transcriptions"
    headers = {"Authorization": f"Bearer {api_key}"}

    try:
        async with httpx.AsyncClient(timeout=120.0) as client:
            with audio_path.open("rb") as f:
                files = {"file": (audio_path.name, f, "audio/mpeg")}
                data = {
                    "model": settings.TRANSCRIPTION_MODEL,
                    "response_format": "verbose_json",
                }
                resp = await client.post(url, headers=headers, data=data, files=files)
    except httpx.RequestError as exc:
        raise TranscriptionError(f"Transcription provider unreachable: {exc}") from exc

    if resp.status_code >= 400:
        raise TranscriptionError(f"Transcription API error ({resp.status_code}): {resp.text[:300]}")

    payload = resp.json()
    return {
        "text": str(payload.get("text") or "").strip(),
        "language": payload.get("language"),
        "duration": int(payload["duration"]) if payload.get("duration") else None,
    }


async def transcribe_video_file(db: Session, filename: str, video_path: Path) -> VideoTranscription:
    """Extract audio with FFmpeg, transcribe via provider, persist in SQLite, and clean up temp audio."""
    record = VideoTranscription(
        media_filename=filename,
        transcription_provider=settings.TRANSCRIPTION_PROVIDER,
        transcription_model=settings.TRANSCRIPTION_MODEL,
        status="extracting_audio",
    )
    db.add(record)
    db.commit()
    db.refresh(record)

    with tempfile.TemporaryDirectory() as tmpdir:
        audio_path = Path(tmpdir) / f"{video_path.stem}.mp3"
        try:
            extract_audio_with_ffmpeg(video_path, audio_path)
            record.status = "transcribing"
            db.commit()

            result = await call_transcription_api(audio_path)
            cleaned_text = clean_transcript(result["text"])
            if not cleaned_text:
                record.status = "no_speech_detected"
                record.transcript_text = ""
                record.detected_language = result.get("language")
                record.duration_seconds = result.get("duration")
            else:
                record.status = "completed"
                record.transcript_text = cleaned_text
                record.detected_language = result.get("language")
                record.duration_seconds = result.get("duration")
            db.commit()
            db.refresh(record)
            return record
        except TranscriptionError as exc:
            msg = str(exc)
            record.status = "no_speech_detected" if msg == "NO_SPEECH_OR_AUDIO_STREAM" else "failed"
            record.error_message = (
                "No audio stream or speech detected in video." if msg == "NO_SPEECH_OR_AUDIO_STREAM" else msg
            )
            db.commit()
            db.refresh(record)
            logger.warning("Transcription failed for %s: %s", filename, record.error_message)
            return record
