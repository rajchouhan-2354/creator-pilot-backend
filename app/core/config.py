from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


BASE_DIR = Path(__file__).resolve().parents[3]
BACKEND_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """Application settings loaded from environment variables or .env files."""

    APP_ENV: str = "development"
    META_APP_ID: str = ""
    META_APP_SECRET: str = ""
    META_CONFIG_ID: str = ""
    META_GRAPH_API_VERSION: str = "v21.0"
    INSTAGRAM_REDIRECT_URI: str = "http://localhost:8000/api/auth/instagram/callback"
    FRONTEND_URL: str = "http://localhost:3000"
    BACKEND_PUBLIC_URL: str = "http://localhost:8000"
    CORS_ORIGINS: str = ""
    DATABASE_URL: str = f"sqlite:///{(BACKEND_DIR / 'creatorpilot.db').as_posix()}"
    FERNET_KEY: str = ""

    SUPABASE_URL: str = ""
    SUPABASE_ANON_KEY: str = ""
    SUPABASE_JWT_SECRET: str = ""
    SUPABASE_SERVICE_ROLE_KEY: str = ""

    TRANSCRIPTION_PROVIDER: str = "openai"
    TRANSCRIPTION_API_KEY: str = ""
    TRANSCRIPTION_BASE_URL: str = "https://api.openai.com/v1"
    TRANSCRIPTION_MODEL: str = "whisper-1"

    AI_PROVIDER: str = "openai"
    AI_API_KEY: str = ""
    AI_BASE_URL: str = "https://api.openai.com/v1"
    AI_MODEL: str = "gpt-4o-mini"

    model_config = SettingsConfigDict(
        env_file=[str(BASE_DIR / ".env"), str(BACKEND_DIR / ".env")],
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @property
    def is_meta_oauth_configured(self) -> bool:
        return bool(
            self.META_APP_ID.strip()
            and self.META_APP_SECRET.strip()
            and self.INSTAGRAM_REDIRECT_URI.strip()
        )

    @property
    def is_fernet_configured(self) -> bool:
        return bool(self.FERNET_KEY.strip())


settings = Settings()
