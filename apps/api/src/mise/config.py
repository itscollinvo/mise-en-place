"""Application settings, read from the environment and an optional .env file."""

from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    SUPABASE_URL: str = ""
    SUPABASE_JWT_AUDIENCE: str = "authenticated"
    DATABASE_URL: str | None = Field(default=None, repr=False)
    LLM_BASE_URL: str | None = Field(default=None, repr=False)
    LLM_MODE: Literal["fixture", "live"] = "live"
    LLM_DAILY_TOKEN_CAP_PER_USER: int = 200_000
    LLM_TIMEOUT_SECONDS: float = 90.0
    LLM_RECORD_FIXTURES: bool = False
    IMPORTS_PER_DAY: int = 15

    @property
    def jwks_url(self) -> str:
        return f"{self.SUPABASE_URL.rstrip('/')}/auth/v1/.well-known/jwks.json"


@lru_cache
def get_settings() -> Settings:
    return Settings()
