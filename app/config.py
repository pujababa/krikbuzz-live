from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "Krikbuzz Live"
    environment: str = "development"
    secret_key: str = "dev-secret-key-change-in-production-32bytes"
    access_token_expire_minutes: int = 1440
    database_url: str = "sqlite:///./krikbuzz_live.db"
    redis_url: str = ""
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"
    cors_origins: str = "*"
    admin_bootstrap_password: str = ""
    admin_bootstrap_reset_token: str = ""
    auto_start_demo_simulator: bool = True

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @property
    def is_production(self) -> bool:
        return self.environment.strip().lower() == "production"

    def validate_production_security(self) -> None:
        if not self.is_production:
            return
        weak_keys = {
            "",
            "dev-secret-key-change-in-production-32bytes",
            "change-me-in-production-use-a-long-random-string",
        }
        if self.secret_key.strip() in weak_keys or len(self.secret_key.strip()) < 32:
            raise RuntimeError(
                "SECRET_KEY must be set to a strong random value (>= 32 chars) in production."
            )

    @property
    def normalized_database_url(self) -> str:
        url = self.database_url.strip()
        if url.startswith("postgres://"):
            return url.replace("postgres://", "postgresql+psycopg://", 1)
        if url.startswith("postgresql://") and "+psycopg" not in url:
            return url.replace("postgresql://", "postgresql+psycopg://", 1)
        return url


@lru_cache
def get_settings() -> Settings:
    return Settings()
