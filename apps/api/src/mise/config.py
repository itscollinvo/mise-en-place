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
    PLAN_GENERATIONS_PER_DAY: int = 10
    # Tier 2 audio transcription (SSD 4.3). Needs the `whisper` extra and ffmpeg on the host.
    TIER2_ENABLED: bool = True
    TIER2_TIMEOUT_SECONDS: float = 180.0
    WHISPER_MODEL: str = "small"
    WHISPER_COMPUTE_TYPE: str = "int8"
    WHISPER_CPU_THREADS: int = 2
    WHISPER_MODEL_DIR: str | None = None

    @property
    def jwks_url(self) -> str:
        return f"{self.SUPABASE_URL.rstrip('/')}/auth/v1/.well-known/jwks.json"


@lru_cache
def get_settings() -> Settings:
    return Settings()
