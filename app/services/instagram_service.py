from datetime import datetime, timedelta, timezone
from sqlalchemy.orm import Session
from app.core.config import settings
from app.core.logging_config import logger
from app.core.security import encrypt_token, generate_oauth_state, hash_state
from app.integrations.instagram.client import fetch_instagram_profile, fetch_permissions
from app.integrations.instagram.oauth import (
    INSTAGRAM_SCOPES,
    InstagramAPIError,
    build_authorization_url,
    build_error,
    exchange_code_for_short_lived_token,
    exchange_for_long_lived_token,
    revoke_instagram_permissions,
)
from app.integrations.instagram.token_manager import (
    compute_expiry,
    get_decrypted_access_token,
    is_token_expired,
    refresh_account_token,
)
from app.models.instagram_account import InstagramAccount
from app.models.oauth_state import OAuthState
from app.schemas.instagram import (
    ActionResult,
    DisconnectResponse,
    InstagramAccountStatus,
    InstagramProfileInfo,
)


STATE_TTL_MINUTES = 10


def create_oauth_state(db: Session, user_id: str = "local-user") -> str:
    """Create and persist a one-time-use hashed OAuth state bound to user_id."""
    raw_state = generate_oauth_state()
    now = datetime.now(timezone.utc)
    state_record = OAuthState(
        user_id=user_id,
        state_hash=hash_state(raw_state),
        created_at=now,
        expires_at=now + timedelta(minutes=STATE_TTL_MINUTES),
    )
    db.add(state_record)
    db.commit()
    return raw_state


def validate_and_consume_oauth_state(db: Session, raw_state: str | None) -> str:
    """Validate OAuth state exists, is unused, and is not expired, then mark it used and return user_id."""
    if not raw_state:
        raise build_error("invalid_state", "Missing state parameter.", 400)

    digest = hash_state(raw_state)
    record = db.query(OAuthState).filter(OAuthState.state_hash == digest).first()
    if not record:
        raise build_error("invalid_state", "OAuth state not recognized.", 400)

    if record.used_at is not None:
        raise build_error("invalid_state", "OAuth state has already been used.", 400)

    expires_at = record.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)

    now = datetime.now(timezone.utc)
    if now > expires_at:
        raise build_error("invalid_state", "OAuth state has expired.", 400)

    record.used_at = now
    db.commit()
    return record.user_id


def get_primary_account(db: Session, user_id: str = "local-user") -> InstagramAccount | None:
    return (
        db.query(InstagramAccount)
        .filter(InstagramAccount.user_id == user_id)
        .order_by(InstagramAccount.updated_at.desc())
        .first()
    )


def get_account_status(db: Session, user_id: str = "local-user") -> InstagramAccountStatus:
    total = db.query(InstagramAccount).filter(InstagramAccount.user_id == user_id).count()
    account = get_primary_account(db, user_id=user_id)
    if not account:
        return InstagramAccountStatus(
            connected=False,
            connection_status="disconnected",
            total_connected_accounts=0,
            meta_oauth_configured=settings.is_meta_oauth_configured,
            fernet_configured=settings.is_fernet_configured,
        )

    status = account.connection_status
    if is_token_expired(account) and status == "connected":
        status = "expired"

    permissions = [p.strip() for p in (account.granted_permissions or "").split(",") if p.strip()]
    return InstagramAccountStatus(
        connected=status == "connected",
        connection_status=status,
        total_connected_accounts=total,
        instagram_user_id=account.instagram_user_id,
        username=account.username,
        account_type=account.account_type,
        profile_picture_url=account.profile_picture_url,
        granted_permissions=permissions,
        token_expires_at=account.token_expires_at,
        last_verified_at=account.last_verified_at,
        meta_oauth_configured=settings.is_meta_oauth_configured,
        fernet_configured=settings.is_fernet_configured,
    )


def initiate_oauth_connect(db: Session, user_id: str = "local-user") -> str:
    raw_state = create_oauth_state(db, user_id=user_id)
    return build_authorization_url(raw_state)


async def handle_oauth_callback(
    db: Session,
    code: str | None,
    state: str | None,
    error: str | None = None,
    error_reason: str | None = None,
    error_description: str | None = None,
) -> InstagramAccount:
    """Validate state, exchange code for long-lived token, verify profile, and persist."""
    if error:
        if error == "access_denied":
            raise build_error("access_denied", error_description or error_reason, 400)
        raise build_error("invalid_response", error_description or error, 400)

    owner_id = validate_and_consume_oauth_state(db, state)

    if not code:
        raise build_error("invalid_code", "Authorization code was not provided.", 400)

    short_lived_payload = await exchange_code_for_short_lived_token(code)
    short_token = short_lived_payload["access_token"]

    # Exchange for 60-day long-lived token where supported
    final_token = short_token
    expires_in = short_lived_payload.get("expires_in")
    try:
        long_lived_payload = await exchange_for_long_lived_token(short_token)
        final_token = long_lived_payload["access_token"]
        expires_in = long_lived_payload.get("expires_in", expires_in)
    except InstagramAPIError as exc:
        logger.warning("Long-lived token exchange skipped/failed (%s); retaining short-lived token.", exc.error_code)

    profile = await fetch_instagram_profile(final_token)
    perms = await fetch_permissions(final_token)
    actual_granted = ",".join(perms["granted"])
    now = datetime.now(timezone.utc)
    encrypted = encrypt_token(final_token)

    account = (
        db.query(InstagramAccount)
        .filter(
            InstagramAccount.user_id == owner_id,
            InstagramAccount.instagram_user_id == profile.instagram_user_id,
        )
        .first()
    )
    if account is None:
        account = InstagramAccount(
            user_id=owner_id,
            instagram_user_id=profile.instagram_user_id,
            username=profile.username,
            account_type=profile.account_type,
            profile_picture_url=profile.profile_picture_url,
            access_token_encrypted=encrypted,
            token_expires_at=compute_expiry(expires_in),
            granted_permissions=actual_granted,
            connection_status="connected",
            last_verified_at=now,
        )
        db.add(account)
    else:
        account.username = profile.username
        account.account_type = profile.account_type
        account.profile_picture_url = profile.profile_picture_url
        account.access_token_encrypted = encrypted
        account.token_expires_at = compute_expiry(expires_in)
        account.granted_permissions = actual_granted
        account.connection_status = "connected"
        account.last_verified_at = now
        account.updated_at = now

    db.commit()
    db.refresh(account)
    logger.info("Connected Instagram account @%s (id=%s).", account.username, account.instagram_user_id)
    return account


async def verify_connected_account(db: Session, user_id: str = "local-user") -> ActionResult:
    account = get_primary_account(db, user_id=user_id)
    if not account:
        return ActionResult(
            success=False,
            message="No Instagram account is currently connected.",
            connection_status="disconnected",
            error_code="not_connected",
            resolution="Click Connect Instagram to authenticate an account first.",
        )

    try:
        token = get_decrypted_access_token(account)
        if is_token_expired(account):
            account.connection_status = "expired"
            db.commit()
            raise build_error("expired_token", "Stored access token has expired.", 401)

        profile = await fetch_instagram_profile(token)
        now = datetime.now(timezone.utc)
        account.username = profile.username
        account.account_type = profile.account_type
        account.profile_picture_url = profile.profile_picture_url
        account.connection_status = "connected"
        account.last_verified_at = now
        db.commit()

        return ActionResult(
            success=True,
            message=f"Verified Instagram account @{profile.username}.",
            connection_status="connected",
            profile=profile,
            last_verified_at=now,
            token_expires_at=account.token_expires_at,
        )
    except InstagramAPIError as exc:
        account.connection_status = "error" if exc.error_code != "expired_token" else "expired"
        db.commit()
        return ActionResult(
            success=False,
            message=exc.message,
            connection_status=account.connection_status,
            error_code=exc.error_code,
            resolution=exc.resolution,
        )


async def refresh_connected_account(db: Session, user_id: str = "local-user") -> ActionResult:
    account = get_primary_account(db, user_id=user_id)
    if not account:
        return ActionResult(
            success=False,
            message="No Instagram account is currently connected.",
            connection_status="disconnected",
            error_code="not_connected",
            resolution="Click Connect Instagram to authenticate an account first.",
        )

    try:
        updated = await refresh_account_token(db, account)
        return ActionResult(
            success=True,
            message="Long-lived Instagram access token refreshed successfully.",
            connection_status=updated.connection_status,
            token_expires_at=updated.token_expires_at,
            last_verified_at=updated.last_verified_at,
        )
    except InstagramAPIError as exc:
        return ActionResult(
            success=False,
            message=exc.message,
            connection_status=account.connection_status,
            error_code=exc.error_code,
            resolution=exc.resolution,
        )


async def get_live_profile(db: Session, user_id: str = "local-user") -> InstagramProfileInfo:
    account = get_primary_account(db, user_id=user_id)
    if not account:
        raise build_error("invalid_token", "No Instagram account is connected.", 404)
    token = get_decrypted_access_token(account)
    return await fetch_instagram_profile(token)


async def disconnect_account(db: Session, user_id: str = "local-user") -> DisconnectResponse:
    account = get_primary_account(db, user_id=user_id)
    if not account:
        return DisconnectResponse(
            success=True,
            message="No connected Instagram account found.",
            local_removed=False,
            remote_revoked=False,
        )

    remote_revoked = False
    remote_error: str | None = None
    try:
        token = get_decrypted_access_token(account)
        remote_revoked, remote_error = await revoke_instagram_permissions(token)
    except Exception as exc:
        remote_error = str(exc)

    db.delete(account)
    db.commit()
    logger.info("Disconnected Instagram account and cleared local encrypted credentials.")

    return DisconnectResponse(
        success=True,
        message="Instagram account disconnected and local credentials removed.",
        local_removed=True,
        remote_revoked=remote_revoked,
        remote_revocation_error=remote_error,
    )
