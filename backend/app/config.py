"""Application settings loaded from environment variables."""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Annotated

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    """Runtime configuration for the Twiggy Genie backend."""

    model_config = SettingsConfigDict(
        env_file=BACKEND_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    env: str = "development"
    database_url: str | None = Field(default=None, repr=False)
    cors_origins: Annotated[list[str], NoDecode] = Field(default_factory=list)
    eval_token_enabled: bool = True
    sim_step_seconds: float = Field(default=30.0, gt=0)

    # Optional at import time so the web API starts even without LLM keys.
    llm_provider: str | None = None
    llm_fallback_provider: str | None = None
    groq_api_key: str | None = Field(default=None, repr=False)
    groq_model: str | None = None
    gemini_api_key: str | None = Field(default=None, repr=False)
    gemini_model: str | None = None
    llm_third_provider: str | None = None
    openrouter_api_key: str | None = Field(default=None, repr=False)
    openrouter_model: str | None = None
    mcp_url: str | None = None
    eval_base_url: str | None = None

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _parse_cors_origins(cls, value: object) -> list[str]:
        if value is None:
            return []
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        if isinstance(value, str):
            raw = value.strip()
            if not raw:
                return []
            if raw.startswith("["):
                parsed = json.loads(raw)
                if not isinstance(parsed, list):
                    raise ValueError("CORS_ORIGINS JSON value must be a list")
                return [str(item).strip() for item in parsed if str(item).strip()]
            return [item.strip() for item in raw.split(",") if item.strip()]
        raise ValueError("CORS_ORIGINS must be a comma-separated string or list")


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()