from dataclasses import dataclass
from urllib.parse import urlencode
import httpx
from app.core.config import settings
from app.core.logging_config import logger


UNIFIED_AUTH_URL = "https://www.facebook.com/dialog/oauth"
INSTAGRAM_GRAPH_BASE = "https://graph.instagram.com"
INSTAGRAM_SCOPES = [
    "instagram_basic",
    "instagram_content_publish",
    "instagram_manage_insights",
]


@dataclass
class InstagramAPIError(Exception):
    """Structured error for Instagram OAuth and API failures."""

    error_code: str
    message: str
    resolution: str
    status_code: int = 400


ERROR_RESOLUTIONS: dict[str, tuple[str, str]] = {
    "invalid_app_id": (
        "Invalid Meta App ID.",
        "Verify META_APP_ID in your .env file matches the Instagram App ID in Meta Developer Dashboard.",
    ),
    "invalid_app_secret": (
        "Invalid Meta App Secret.",
        "Verify META_APP_SECRET in your .env file matches the Instagram App Secret in Meta Developer Dashboard.",
    ),
    "redirect_uri_mismatch": (
        "Redirect URI mismatch.",
        "Ensure INSTAGRAM_REDIRECT_URI (http://localhost:8000/api/auth/instagram/callback) is added to Valid OAuth Redirect URIs in your Meta App's Instagram API with Instagram Login settings.",
    ),
    "access_denied": (
        "Authorization was denied by the user.",
        "Click Connect Instagram again and approve the requested permissions.",
    ),
    "invalid_state": (
        "Invalid or expired OAuth state parameter.",
        "Restart the connection flow from the CreatorPilot dashboard. OAuth states are single-use and expire after 10 minutes.",
    ),
    "invalid_code": (
        "Invalid or expired authorization code.",
        "Authorization codes are single-use and short-lived. Restart the Connect Instagram flow.",
    ),
    "invalid_token": (
        "The Instagram access token is invalid or has been revoked.",
        "Reconnect your Instagram account to obtain a fresh access token.",
    ),
    "expired_token": (
        "The Instagram access token has expired.",
        "Use Refresh Token or reconnect your Instagram account.",
    ),
    "unsupported_account_type": (
        "Personal Instagram accounts are not supported.",
        "Switch your Instagram account to a Business or Creator (Professional) account in the Instagram app, then reconnect.",
    ),
    "no_accessible_pages": (
        "No accessible Facebook Pages were returned by Meta.",
        "Ensure pages_show_list is granted and select at least one Facebook Page linked to your Instagram Professional account in the Meta consent popup.",
    ),
    "no_linked_instagram_account": (
        "No Instagram Professional account is linked to the accessible Facebook Page(s).",
        "Link your Instagram Business or Creator account to your Facebook Page (Page Settings -> Linked Accounts -> Instagram), then reconnect.",
    ),
    "insufficient_permissions": (
        "Required Meta permissions were not granted.",
        "Reconnect and grant pages_show_list and instagram_basic permissions.",
    ),
    "token_expired": (
        "The access token has expired.",
        "Reconnect your Instagram account to obtain a fresh access token.",
    ),
    "meta_api_unavailable": (
        "Meta Graph API is currently unavailable or unreachable.",
        "Check your internet connection and Meta Platform Status, then try again.",
    ),
    "missing_permissions": (
        "Required Instagram permissions were not granted.",
        "Reconnect and grant the instagram_business_basic permission.",
    ),
    "rate_limited": (
        "Meta API rate limit reached.",
        "Wait a few minutes before retrying the request.",
    ),
    "api_unavailable": (
        "Meta Instagram API is currently unavailable or unreachable.",
        "Check your internet connection and Meta Platform Status, then try again.",
    ),
    "invalid_response": (
        "Received an unexpected or malformed response from Meta API.",
        "Check backend logs for details and retry the operation.",
    ),
}


def build_error(error_code: str, detail: str | None = None, status_code: int = 400) -> InstagramAPIError:
    default_msg, resolution = ERROR_RESOLUTIONS.get(
        error_code,
        ("Instagram API error.", "Check your Meta App configuration and try again."),
    )
    message = f"{default_msg} {detail}".strip() if detail else default_msg
    return InstagramAPIError(
        error_code=error_code,
        message=message,
        resolution=resolution,
        status_code=status_code,
    )


def build_authorization_url(state: str) -> str:
    """Build the Meta Unified Login OAuth authorization URL."""
    if not settings.is_meta_oauth_configured or not settings.META_CONFIG_ID.strip():
        raise build_error(
            "invalid_app_id",
            "META_APP_ID, META_APP_SECRET, META_CONFIG_ID, or INSTAGRAM_REDIRECT_URI is missing.",
            status_code=500,
        )

    params = {
        "client_id": settings.META_APP_ID.strip(),
        "config_id": settings.META_CONFIG_ID.strip(),
        "redirect_uri": settings.INSTAGRAM_REDIRECT_URI.strip(),
        "response_type": "code",
        "scope": ",".join(INSTAGRAM_SCOPES),
        "state": state,
    }
    return f"{UNIFIED_AUTH_URL}?{urlencode(params)}"


def _classify_meta_error(status_code: int, payload: dict) -> InstagramAPIError:
    err = payload.get("error", {}) if isinstance(payload.get("error"), dict) else {}
    raw_msg = (
        payload.get("error_message")
        or err.get("message")
        or payload.get("error_description")
        or str(payload)
    )
    lower_msg = raw_msg.lower()
    code = err.get("code") or payload.get("code")

    if status_code == 429 or code in (4, 17, 32, 613):
        return build_error("rate_limited", raw_msg, 429)
    if "redirect_uri" in lower_msg or "redirect uri" in lower_msg:
        return build_error("redirect_uri_mismatch", raw_msg, 400)
    if "client_secret" in lower_msg or "app secret" in lower_msg:
        return build_error("invalid_app_secret", raw_msg, 400)
    if "client_id" in lower_msg or "invalid application" in lower_msg:
        return build_error("invalid_app_id", raw_msg, 400)
    if "authorization code" in lower_msg or "invalid verification code" in lower_msg:
        return build_error("invalid_code", raw_msg, 400)
    if "expired" in lower_msg:
        return build_error("expired_token", raw_msg, 401)
    if code == 190 or "invalid oauth" in lower_msg or "access token" in lower_msg:
        return build_error("invalid_token", raw_msg, 401)
    if "permission" in lower_msg or code in (10, 200):
        return build_error("missing_permissions", raw_msg, 403)
    if "personal" in lower_msg or "professional" in lower_msg:
        return build_error("unsupported_account", raw_msg, 400)

    return build_error("invalid_response", raw_msg, 400)


async def exchange_code_for_short_lived_token(code: str) -> dict:
    """Exchange an authorization code for a Meta Unified Login access token."""
    if not settings.is_meta_oauth_configured:
        raise build_error("invalid_app_id", "Meta App credentials are not configured.", 500)

    token_url = f"https://graph.facebook.com/{settings.META_GRAPH_API_VERSION}/oauth/access_token"
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(
                token_url,
                params={
                    "client_id": settings.META_APP_ID.strip(),
                    "client_secret": settings.META_APP_SECRET.strip(),
                    "redirect_uri": settings.INSTAGRAM_REDIRECT_URI.strip(),
                    "code": code,
                },
            )
    except httpx.RequestError as exc:
        logger.error("Network error during Instagram token exchange: %s", exc)
        raise build_error("api_unavailable", str(exc), 503) from exc

    try:
        payload = resp.json()
    except ValueError as exc:
        raise build_error("invalid_response", "Non-JSON response from Instagram token endpoint.", 502) from exc

    if resp.status_code >= 400 or "error_type" in payload or "error" in payload:
        raise _classify_meta_error(resp.status_code, payload)

    if "access_token" not in payload:
        raise build_error("invalid_response", "Missing access_token in token exchange response.", 502)

    return payload


async def exchange_for_long_lived_token(short_lived_token: str) -> dict:
    """Exchange a short-lived Unified Login token for a 60-day long-lived token."""
    url = f"https://graph.facebook.com/{settings.META_GRAPH_API_VERSION}/oauth/access_token"
    params = {
        "grant_type": "fb_exchange_token",
        "client_id": settings.META_APP_ID.strip(),
        "client_secret": settings.META_APP_SECRET.strip(),
        "fb_exchange_token": short_lived_token,
    }

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(url, params=params)
    except httpx.RequestError as exc:
        logger.error("Network error during long-lived token exchange: %s", exc)
        raise build_error("meta_api_unavailable", str(exc), 503) from exc

    try:
        payload = resp.json()
    except ValueError as exc:
        raise build_error("invalid_response", "Non-JSON response from long-lived token endpoint.", 502) from exc

    if resp.status_code >= 400 or "error" in payload:
        raise _classify_meta_error(resp.status_code, payload)

    if "access_token" not in payload:
        raise build_error("invalid_response", "Missing access_token in long-lived exchange response.", 502)

    return payload


async def refresh_long_lived_token(access_token: str) -> dict:
    """Refresh a valid long-lived Instagram access token."""
    params = {
        "grant_type": "ig_refresh_token",
        "access_token": access_token,
    }

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(f"{INSTAGRAM_GRAPH_BASE}/refresh_access_token", params=params)
    except httpx.RequestError as exc:
        logger.error("Network error during Instagram token refresh: %s", exc)
        raise build_error("api_unavailable", str(exc), 503) from exc

    try:
        payload = resp.json()
    except ValueError as exc:
        raise build_error("invalid_response", "Non-JSON response from token refresh endpoint.", 502) from exc

    if resp.status_code >= 400 or "error" in payload:
        raise _classify_meta_error(resp.status_code, payload)

    if "access_token" not in payload:
        raise build_error("invalid_response", "Missing access_token in refresh response.", 502)

    return payload


async def revoke_instagram_permissions(access_token: str) -> tuple[bool, str | None]:
    """Attempt to revoke granted permissions on Instagram. Returns (success, error_message)."""
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.delete(
                f"{INSTAGRAM_GRAPH_BASE}/me/permissions",
                params={"access_token": access_token},
            )
        if resp.status_code < 400:
            return True, None
        return False, f"Meta returned HTTP {resp.status_code} during remote revocation."
    except httpx.RequestError as exc:
        return False, f"Network error during remote revocation: {exc}"
