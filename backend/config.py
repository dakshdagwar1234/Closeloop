"""Configuration settings for the CloseLoop backend."""

from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


BACKEND_DIR = Path(__file__).resolve().parent
REPO_ROOT = BACKEND_DIR.parent


class Settings(BaseSettings):
    """Application settings loaded from environment variables or .env files."""

    app_name: str = "CloseLoop"
    app_version: str = "0.2.0"
    groq_api_key: str = ""
    groq_model: str = "openai/gpt-oss-120b"
    groq_fallback_model: str = "openai/gpt-oss-20b"
    groq_base_url: str = "https://api.groq.com/openai/v1"
    groq_min_interval_seconds: float = 1.5
    groq_tpm_budget: int = 7200
    groq_max_429_retries: int = 3
    database_url: str = ""
    github_token: str = ""
    github_repo: str = "dakshdagwar1234/Closeloop"
    jwt_secret: str = "closeloop-dev-jwt-secret-change-in-production"
    jwt_exp_minutes: int = 480
    test_timeout_seconds: int = 25
    sandbox_root: Path = REPO_ROOT / "sandbox"

    model_config = SettingsConfigDict(
        env_file=(str(REPO_ROOT / ".env"), str(BACKEND_DIR / ".env")),
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings()
