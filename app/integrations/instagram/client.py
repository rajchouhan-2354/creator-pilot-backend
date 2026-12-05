import httpx
from app.core.config import settings
from app.core.logging_config import logger
from app.integrations.instagram.oauth import _classify_meta_error, build_error
from app.schemas.instagram import InstagramProfileInfo


EXPECTED_PERMISSIONS = [
    "instagram_basic",
    "instagram_content_publish",
    "instagram_manage_insights",
]


def _fb_graph_base() -> str:
    return f"https://graph.facebook.com/{settings.META_GRAPH_API_VERSION}"


async def fetch_permissions(access_token: str) -> dict[str, list[str]]:
    """Inspect granted, declined, and missing Meta permissions via GET /me/permissions."""
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(
                f"{_fb_graph_base()}/me/permissions",
                params={"access_token": access_token},
            )
    except httpx.RequestError as exc:
        logger.error("Network error fetching Meta permissions: %s", exc)
        raise build_error("meta_api_unavailable", str(exc), 503) from exc

    try:
        payload = resp.json()
    except ValueError as exc:
        raise build_error("invalid_response", "Non-JSON response from /me/permissions.", 502) from exc

    if resp.status_code >= 400 or "error" in payload:
        raise _classify_meta_error(resp.status_code, payload)

    granted: list[str] = []
    declined: list[str] = []
    for item in payload.get("data", []):
        perm = item.get("permission")
        status = item.get("status")
        if not perm:
            continue
        if status == "granted":
            granted.append(perm)
        elif status == "declined":
            declined.append(perm)

    missing = [p for p in EXPECTED_PERMISSIONS if p not in granted]
    return {"granted": granted, "declined": declined, "missing": missing}


async def fetch_assigned_instagram_accounts(access_token: str) -> list[dict]:
    """Discover Instagram accounts assigned via Unified Login (/me/assigned_instagram_accounts)."""
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(
                f"{_fb_graph_base()}/me/assigned_instagram_accounts",
                params={"fields": "id,username", "access_token": access_token},
            )
    except httpx.RequestError as exc:
        logger.error("Network error fetching assigned Instagram accounts: %s", exc)
        raise build_error("meta_api_unavailable", str(exc), 503) from exc

    try:
        payload = resp.json()
    except ValueError as exc:
        raise build_error("invalid_response", "Non-JSON response from /me/assigned_instagram_accounts.", 502) from exc

    if resp.status_code >= 400 or "error" in payload:
        raise _classify_meta_error(resp.status_code, payload)

    return payload.get("data", [])


async def fetch_instagram_profile(access_token: str) -> InstagramProfileInfo:
    """Verify permissions and discover the authenticated Instagram Professional account."""
    perms = await fetch_permissions(access_token)
    logger.info("Unified Login /me/permissions granted=%s declined=%s", perms["granted"], perms["declined"])
    if "instagram_basic" not in perms["granted"]:
        raise build_error(
            "insufficient_permissions",
            f"Missing instagram_basic. Granted: {', '.join(perms['granted']) or 'none'}.",
            403,
        )

    assigned = await fetch_assigned_instagram_accounts(access_token)
    logger.info("Unified Login /me/assigned_instagram_accounts returned %d account(s).", len(assigned))
    if not assigned:
        raise build_error(
            "no_linked_instagram_account",
            "No Instagram account was returned by /me/assigned_instagram_accounts.",
            400,
        )

    ig = assigned[0]
    ig_id = str(ig.get("id") or "").strip()
    username = str(ig.get("username") or "").strip()

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(
                f"{_fb_graph_base()}/{ig_id}",
                params={
                    "fields": "id,username,name,profile_picture_url,followers_count,follows_count,media_count",
                    "access_token": access_token,
                },
            )
        if resp.status_code < 400:
            detail = resp.json()
            username = str(detail.get("username") or username).strip()
            return InstagramProfileInfo(
                instagram_user_id=str(detail.get("id") or ig_id),
                username=username,
                account_type="BUSINESS",
                profile_picture_url=detail.get("profile_picture_url") or ig.get("profile_pic"),
                name=detail.get("name"),
                followers_count=detail.get("followers_count"),
                follows_count=detail.get("follows_count"),
                media_count=detail.get("media_count"),
            )
    except Exception as exc:
        logger.warning("Detailed Instagram node lookup failed (%s); using assigned_instagram_accounts fields.", exc)

    if not ig_id or not username:
        raise build_error("invalid_response", "Instagram account response missing id or username.", 502)

    return InstagramProfileInfo(
        instagram_user_id=ig_id,
        username=username,
        account_type="BUSINESS",
        profile_picture_url=ig.get("profile_pic"),
    )


async def fetch_account_insights(
    access_token: str,
    ig_user_id: str,
    since: str | None = None,
    until: str | None = None,
) -> dict:
    """Retrieve supported account-level insights from Meta Graph API."""
    metrics = ["reach", "profile_views", "follower_count"]
    results: dict[str, object] = {}
    series: dict[str, list[dict]] = {}
    errors: dict[str, dict] = {}

    async with httpx.AsyncClient(timeout=15.0) as client:
        for metric in metrics:
            try:
                params: dict[str, str] = {"metric": metric, "period": "day", "access_token": access_token}
                if since:
                    params["since"] = since
                if until:
                    params["until"] = until
                resp = await client.get(
                    f"{_fb_graph_base()}/{ig_user_id}/insights",
                    params=params,
                )
                payload = resp.json()
                if resp.status_code < 400 and "data" in payload:
                    data = payload["data"]
                    values = data[0].get("values", []) if data else []
                    series[metric] = values
                    results[metric] = values[-1].get("value") if values else None
                else:
                    err = payload.get("error", {})
                    errors[metric] = {
                        "http_status": resp.status_code,
                        "code": err.get("code"),
                        "message": err.get("message", f"HTTP {resp.status_code}"),
                    }
            except Exception as exc:
                errors[metric] = {"http_status": 500, "code": None, "message": str(exc)}

    return {"metrics": results, "series": series, "unavailable": errors}


async def fetch_media_insights(access_token: str, media_id: str) -> dict:
    """Retrieve supported media-level insights for a published Reel."""
    metrics = ["views", "reach", "likes", "comments", "shares", "saved"]
    results: dict[str, object] = {}
    errors: dict[str, str] = {}

    async with httpx.AsyncClient(timeout=15.0) as client:
        for metric in metrics:
            try:
                resp = await client.get(
                    f"{_fb_graph_base()}/{media_id}/insights",
                    params={"metric": metric, "access_token": access_token},
                )
                payload = resp.json()
                if resp.status_code < 400 and "data" in payload:
                    data = payload["data"]
                    results[metric] = data[0].get("values", [{}])[0].get("value") if data else None
                else:
                    err = payload.get("error", {})
                    errors[metric] = {
                        "http_status": resp.status_code,
                        "code": err.get("code"),
                        "message": err.get("message", f"HTTP {resp.status_code}"),
                    }
            except Exception as exc:
                errors[metric] = str(exc)

    return {"media_id": media_id, "metrics": results, "unavailable": errors}
