from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
REPO_ROOT = BACKEND_DIR.parent


class Settings(BaseSettings):
    """Application settings loaded from environment or .env files."""

    model_config = SettingsConfigDict(
        env_file=(str(REPO_ROOT / ".env"), str(BACKEND_DIR / ".env")),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = Field(default="development")
    app_name: str = Field(default="AI Comic Studio")
    debug: bool = Field(default=True)

    database_url: str = Field(
        default="postgresql+psycopg://comic_admin:comic_dev_password@127.0.0.1:5432/ai_comic_studio"
    )
    redis_url: str = Field(default="redis://127.0.0.1:6379/0")

    jwt_secret_key: str = Field(
        default="dev-only-change-me-jwt-secret-key-at-least-32-chars",
        min_length=16,
    )
    jwt_algorithm: str = Field(default="HS256")
    jwt_access_token_expire_minutes: int = Field(default=1440, ge=5)

    app_master_encryption_key: str = Field(
        default="dev-only-change-me-master-encryption-key-32bytes",
        min_length=16,
    )

    storage_backend: str = Field(default="local")
    storage_local_root: str = Field(default=str(BACKEND_DIR / "data" / "storage"))
    max_upload_size_mb: int = Field(default=50, ge=1, le=500)

    cors_origins: list[str] = Field(
        default_factory=lambda: ["http://localhost:3000", "http://127.0.0.1:3000"]
    )

    @property
    def storage_root_path(self) -> Path:
        path = Path(self.storage_local_root)
        if not path.is_absolute():
            path = (BACKEND_DIR / path).resolve()
        return path


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
