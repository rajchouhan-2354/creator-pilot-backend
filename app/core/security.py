import hashlib
import secrets
from cryptography.fernet import Fernet, InvalidToken
from app.core.config import settings


class EncryptionConfigError(RuntimeError):
    """Raised when FERNET_KEY is missing or invalid."""


def _get_fernet() -> Fernet:
    key = settings.FERNET_KEY.strip()
    if not key:
        raise EncryptionConfigError(
            "FERNET_KEY is not configured. Generate one with: "
            "python -c \"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\""
        )
    try:
        return Fernet(key.encode("utf-8"))
    except Exception as exc:
        raise EncryptionConfigError(
            "FERNET_KEY is invalid. Must be a 32-byte url-safe base64-encoded key."
        ) from exc


def encrypt_token(plain_token: str) -> str:
    """Encrypt a plaintext token using Fernet symmetric encryption."""
    if not plain_token:
        raise ValueError("Cannot encrypt an empty token.")
    fernet = _get_fernet()
    return fernet.encrypt(plain_token.encode("utf-8")).decode("utf-8")


def decrypt_token(encrypted_token: str) -> str:
    """Decrypt a Fernet-encrypted token."""
    if not encrypted_token:
        raise ValueError("Cannot decrypt an empty token.")
    fernet = _get_fernet()
    try:
        return fernet.decrypt(encrypted_token.encode("utf-8")).decode("utf-8")
    except InvalidToken as exc:
        raise EncryptionConfigError(
            "Failed to decrypt stored token. FERNET_KEY may have changed."
        ) from exc


def generate_oauth_state() -> str:
    """Generate a cryptographically secure random OAuth state token."""
    return secrets.token_urlsafe(32)


def hash_state(state: str) -> str:
    """Return a SHA-256 hex digest of the OAuth state for safe storage."""
    return hashlib.sha256(state.encode("utf-8")).hexdigest()
