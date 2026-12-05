import httpx
from app.core.config import settings
from app.core.logging_config import logger
from app.integrations.instagram.oauth import _classify_meta_error, build_error


def _fb_graph_base() -> str:
    return f"https://graph.facebook.com/{settings.META_GRAPH_API_VERSION}"


async def create_reel_container(
    access_token: str,
    ig_user_id: str,
    video_url: str,
    caption: str = "",
) -> str:
    """Create an Instagram Reel media container via Meta Graph API."""
    if not video_url.startswith("https://"):
        raise build_error(
            "invalid_response",
            "video_url must be a publicly accessible HTTPS URL.",
            400,
        )

    data = {
        "media_type": "REELS",
        "video_url": video_url,
        "caption": caption,
        "access_token": access_token,
    }
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(f"{_fb_graph_base()}/{ig_user_id}/media", data=data)
    except httpx.RequestError as exc:
        logger.error("Network error creating Reel container: %s", exc)
        raise build_error("meta_api_unavailable", str(exc), 503) from exc

    payload = resp.json()
    if resp.status_code >= 400 or "error" in payload:
        raise _classify_meta_error(resp.status_code, payload)

    container_id = payload.get("id")
    if not container_id:
        raise build_error("invalid_response", "Meta did not return a container id.", 502)
    return str(container_id)


async def get_container_status(access_token: str, container_id: str) -> dict:
    """Check the processing status of an Instagram Reel media container."""
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(
                f"{_fb_graph_base()}/{container_id}",
                params={"fields": "status_code,status", "access_token": access_token},
            )
    except httpx.RequestError as exc:
        raise build_error("meta_api_unavailable", str(exc), 503) from exc

    payload = resp.json()
    if resp.status_code >= 400 or "error" in payload:
        raise _classify_meta_error(resp.status_code, payload)
    return payload


async def publish_reel_container(access_token: str, ig_user_id: str, container_id: str) -> dict:
    """Publish a finished Reel container and retrieve media_id + permalink."""
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                f"{_fb_graph_base()}/{ig_user_id}/media_publish",
                data={"creation_id": container_id, "access_token": access_token},
            )
            payload = resp.json()
            if resp.status_code >= 400 or "error" in payload:
                raise _classify_meta_error(resp.status_code, payload)

            media_id = str(payload.get("id", ""))
            permalink = None
            if media_id:
                meta_resp = await client.get(
                    f"{_fb_graph_base()}/{media_id}",
                    params={"fields": "id,permalink", "access_token": access_token},
                )
                if meta_resp.status_code < 400:
                    permalink = meta_resp.json().get("permalink")

            return {"media_id": media_id, "permalink": permalink}
    except httpx.RequestError as exc:
        raise build_error("meta_api_unavailable", str(exc), 503) from exc


async def create_image_container(
    access_token: str,
    ig_user_id: str,
    image_url: str,
    caption: str = "",
) -> str:
    """Create an Instagram Image media container."""
    if not image_url.startswith("https://"):
        raise build_error("invalid_response", "image_url must be a publicly accessible HTTPS URL.", 400)
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(
            f"{_fb_graph_base()}/{ig_user_id}/media",
            data={"image_url": image_url, "caption": caption, "access_token": access_token},
        )
    payload = resp.json()
    if resp.status_code >= 400 or "error" in payload:
        raise _classify_meta_error(resp.status_code, payload)
    return str(payload["id"])


async def create_carousel_container(
    access_token: str,
    ig_user_id: str,
    media_urls: list[str],
    caption: str = "",
) -> str:
    """Create child containers and a parent CAROUSEL container."""
    if len(media_urls) < 2 or len(media_urls) > 10:
        raise build_error("invalid_response", "Carousel requires between 2 and 10 media URLs.", 400)
    child_ids: list[str] = []
    async with httpx.AsyncClient(timeout=30.0) as client:
        for url in media_urls:
            if not url.startswith("https://"):
                raise build_error("invalid_response", "All carousel media URLs must be HTTPS.", 400)
            is_video = any(ext in url.lower() for ext in (".mp4", ".mov"))
            data = {
                "is_carousel_item": "true",
                "access_token": access_token,
                **({"media_type": "VIDEO", "video_url": url} if is_video else {"image_url": url}),
            }
            resp = await client.post(f"{_fb_graph_base()}/{ig_user_id}/media", data=data)
            payload = resp.json()
            if resp.status_code >= 400 or "error" in payload:
                raise _classify_meta_error(resp.status_code, payload)
            child_ids.append(str(payload["id"]))

        parent_resp = await client.post(
            f"{_fb_graph_base()}/{ig_user_id}/media",
            data={
                "media_type": "CAROUSEL",
                "children": ",".join(child_ids),
                "caption": caption,
                "access_token": access_token,
            },
        )
    parent_payload = parent_resp.json()
    if parent_resp.status_code >= 400 or "error" in parent_payload:
        raise _classify_meta_error(parent_resp.status_code, parent_payload)
    return str(parent_payload["id"])
