import base64
import hashlib
import hmac
import json
import logging
import time
import uuid
from dataclasses import dataclass
from typing import Any

import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from fastapi import Depends, Header, HTTPException, status

from app.core.config import settings

logger = logging.getLogger("creatorpilot.auth")

_JWKS_CACHE: dict[str, Any] = {"keys": [], "fetched_at": 0.0}
_JWKS_TTL_SECONDS = 300.0


@dataclass(frozen=True)
class AuthenticatedUser:
    id: str
    email: str | None = None
    role: str | None = None


def _b64url_decode(data: str) -> bytes:
    padding_str = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding_str)


def _fetch_jwks(force_refresh: bool = False) -> list[dict[str, Any]]:
    now = time.time()
    if not force_refresh and _JWKS_CACHE["keys"] and (now - _JWKS_CACHE["fetched_at"]) < _JWKS_TTL_SECONDS:
        return _JWKS_CACHE["keys"]

    supabase_url = settings.SUPABASE_URL.strip().rstrip("/")
    if not supabase_url:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="SUPABASE_URL is not configured for JWKS verification.",
        )

    jwks_url = f"{supabase_url}/auth/v1/.well-known/jwks.json"
    try:
        resp = httpx.get(jwks_url, timeout=5.0)
        resp.raise_for_status()
        keys = resp.json().get("keys", [])
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unable to verify authentication signing keys.",
        )

    _JWKS_CACHE["keys"] = keys
    _JWKS_CACHE["fetched_at"] = now
    return keys


def _verify_asymmetric_signature(alg: str, kid: str | None, signing_input: bytes, signature: bytes) -> bool:
    keys = _fetch_jwks(force_refresh=False)
    jwk = next((k for k in keys if not kid or k.get("kid") == kid), None)
    if jwk is None:
        keys = _fetch_jwks(force_refresh=True)
        jwk = next((k for k in keys if not kid or k.get("kid") == kid), None)
    if jwk is None:
        return False

    try:
        if alg == "RS256" and jwk.get("kty") == "RSA":
            n = int.from_bytes(_b64url_decode(jwk["n"]), "big")
            e = int.from_bytes(_b64url_decode(jwk["e"]), "big")
            pub_key = rsa.RSAPublicNumbers(e, n).public_key()
            pub_key.verify(signature, signing_input, padding.PKCS1v15(), hashes.SHA256())
            return True
        if alg == "ES256" and jwk.get("kty") == "EC":
            x = int.from_bytes(_b64url_decode(jwk["x"]), "big")
            y = int.from_bytes(_b64url_decode(jwk["y"]), "big")
            pub_key = ec.EllipticCurvePublicNumbers(x, y, ec.SECP256R1()).public_key()
            half = len(signature) // 2
            r = int.from_bytes(signature[:half], "big")
            s = int.from_bytes(signature[half:], "big")
            der_sig = encode_dss_signature(r, s)
            pub_key.verify(der_sig, signing_input, ec.ECDSA(hashes.SHA256()))
            return True
    except Exception:
        return False
    return False


def verify_supabase_jwt(token: str, secret: str | None = None) -> dict[str, Any]:
    """Verify a Supabase JWT (HS256, RS256, or ES256), issuer, expiry, and subject UUID."""
    parts = token.split(".")
    if len(parts) != 3:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication token format.",
        )

    header_b64, payload_b64, sig_b64 = parts
    try:
        header = json.loads(_b64url_decode(header_b64))
        payload = json.loads(_b64url_decode(payload_b64))
        actual_sig = _b64url_decode(sig_b64)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Malformed authentication token.",
        )

    alg = header.get("alg")
    signing_input = f"{header_b64}.{payload_b64}".encode("utf-8")

    if alg == "HS256":
        jwt_secret = (secret if secret is not None else settings.SUPABASE_JWT_SECRET).strip()
        if not jwt_secret:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="SUPABASE_JWT_SECRET is not configured on the server.",
            )
        expected_sig = hmac.new(jwt_secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
        if not hmac.compare_digest(expected_sig, actual_sig):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token signature.")
    elif alg in ("RS256", "ES256"):
        if not _verify_asymmetric_signature(alg, header.get("kid"), signing_input, actual_sig):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token signature.")
    else:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unsupported token algorithm.",
        )

    exp = payload.get("exp")
    if exp is None or float(exp) < time.time():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication token has expired.",
        )

    supabase_url = settings.SUPABASE_URL.strip().rstrip("/")
    if supabase_url:
        expected_iss = f"{supabase_url}/auth/v1"
        if payload.get("iss") != expected_iss:
            logger.warning("JWT rejected: invalid_issuer (expected=%s)", expected_iss)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid token issuer.",
            )

    sub = payload.get("sub")
    if not sub:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication token missing subject.",
        )
    try:
        uuid.UUID(str(sub))
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid user subject identifier.",
        )

    return payload


def get_current_user(authorization: str | None = Header(default=None)) -> AuthenticatedUser:
    """FastAPI dependency returning the verified AuthenticatedUser."""
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid Authorization header.",
        )
    token = authorization.removeprefix("Bearer ").strip()
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Empty bearer token.",
        )
    payload = verify_supabase_jwt(token)
    return AuthenticatedUser(
        id=str(payload["sub"]),
        email=payload.get("email"),
        role=payload.get("role"),
    )


def get_current_user_id(user: AuthenticatedUser = Depends(get_current_user)) -> str:
    """FastAPI dependency returning the verified Supabase user UUID string."""
    return user.id
