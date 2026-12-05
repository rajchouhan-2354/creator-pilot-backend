from datetime import datetime
from pydantic import BaseModel


class HealthResponse(BaseModel):
    status: str
    service: str
    environment: str
    meta_oauth_configured: bool
    fernet_configured: bool
    redirect_uri: str


class OAuthConnectResponse(BaseModel):
    authorization_url: str


class InstagramProfileInfo(BaseModel):
    instagram_user_id: str
    username: str
    account_type: str | None = None
    profile_picture_url: str | None = None
    name: str | None = None
    followers_count: int | None = None
    follows_count: int | None = None
    media_count: int | None = None


class InstagramAccountStatus(BaseModel):
    connected: bool
    connection_status: str
    total_connected_accounts: int
    instagram_user_id: str | None = None
    username: str | None = None
    account_type: str | None = None
    profile_picture_url: str | None = None
    granted_permissions: list[str] = []
    token_expires_at: datetime | None = None
    last_verified_at: datetime | None = None
    meta_oauth_configured: bool = False
    fernet_configured: bool = False


class ActionResult(BaseModel):
    success: bool
    message: str
    connection_status: str | None = None
    error_code: str | None = None
    resolution: str | None = None
    profile: InstagramProfileInfo | None = None
    last_verified_at: datetime | None = None
    token_expires_at: datetime | None = None


class DisconnectResponse(BaseModel):
    success: bool
    message: str
    local_removed: bool
    remote_revoked: bool
    remote_revocation_error: str | None = None
