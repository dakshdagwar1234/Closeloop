"""Configuration settings for the CloseLoop backend."""

from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


BACKEND_DIR = Path(__file__).resolve().parent
REPO_ROOT = BACKEND_DIR.parent
DEV_JWT_FALLBACK = "closeloop-dev-jwt-secret-change-in-production"


class Settings(BaseSettings):
    """Application settings loaded from environment variables or .env files."""

    app_name: str = "CloseLoop"
    app_version: str = "0.5.0"
    environment: str = "development"
    groq_api_key: str = ""
    groq_model: str = "openai/gpt-oss-120b"
    groq_fallback_model: str = "openai/gpt-oss-20b"
    groq_base_url: str = "https://api.groq.com/openai/v1"
    groq_min_interval_seconds: float = 1.5
    groq_tpm_budget: int = 7200
    groq_max_429_retries: int = 3
    llm_rate_limit_per_minute: int = 20
    database_url: str = ""
    github_token: str = ""
    github_repo: str = "dakshdagwar1234/Closeloop"
    jwt_secret: str = DEV_JWT_FALLBACK
    jwt_exp_minutes: int = 480
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    cors_origin_regex: str = r"https://.*\.vercel\.app"
    demo_requester_password: str = "requester123"
    demo_stakeholder_password: str = "stakeholder123"
    demo_engineer_password: str = "engineer123"
    demo_admin_password: str = "admin123"
    test_timeout_seconds: int = 25
    sandbox_root: Path = REPO_ROOT / "sandbox"

    model_config = SettingsConfigDict(
        env_file=(str(REPO_ROOT / ".env"), str(BACKEND_DIR / ".env")),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


settings = Settings()
