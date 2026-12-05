from datetime import datetime, timedelta, timezone
from sqlalchemy.orm import Session
from app.core.security import decrypt_token, encrypt_token
from app.integrations.instagram.oauth import build_error, refresh_long_lived_token
from app.models.instagram_account import InstagramAccount


def compute_expiry(expires_in: int | None) -> datetime | None:
    if not expires_in:
        return None
    return datetime.now(timezone.utc) + timedelta(seconds=int(expires_in))


def is_token_expired(account: InstagramAccount) -> bool:
    if not account.token_expires_at:
        return False
    expires_at = account.token_expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) >= expires_at


def get_decrypted_access_token(account: InstagramAccount) -> str:
    if not account.access_token_encrypted:
        raise build_error("invalid_token", "No access token stored for this account.", 401)
    return decrypt_token(account.access_token_encrypted)


def save_encrypted_token(
    db: Session,
    account: InstagramAccount,
    access_token: str,
    expires_in: int | None = None,
) -> InstagramAccount:
    account.access_token_encrypted = encrypt_token(access_token)
    if expires_in is not None:
        account.token_expires_at = compute_expiry(expires_in)
    account.updated_at = datetime.now(timezone.utc)
    db.add(account)
    db.commit()
    db.refresh(account)
    return account


async def refresh_account_token(db: Session, account: InstagramAccount) -> InstagramAccount:
    """Refresh a long-lived Instagram token and persist the new encrypted token."""
    current_token = get_decrypted_access_token(account)
    if is_token_expired(account):
        account.connection_status = "expired"
        db.commit()
        raise build_error("expired_token", "Stored token is already expired.", 401)

    refreshed = await refresh_long_lived_token(current_token)
    new_token = refreshed["access_token"]
    expires_in = refreshed.get("expires_in")
    account.connection_status = "connected"
    return save_encrypted_token(db, account, new_token, expires_in)
