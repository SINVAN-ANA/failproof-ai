"""Environment configuration and validated provider/model routing definitions."""

from __future__ import annotations

import json
import os
from functools import lru_cache
from typing import Any
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ProviderConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    base_url: str
    api_key_env: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)

    @field_validator("base_url")
    @classmethod
    def validate_base_url(cls, value: str) -> str:
        parsed = urlparse(value)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("base_url must be an absolute HTTP(S) URL")
        if parsed.scheme != "https" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("non-HTTPS provider URLs are allowed only on localhost")
        return value.rstrip("/")

    @field_validator("api_key_env")
    @classmethod
    def validate_key_env(cls, value: str | None) -> str | None:
        if value is not None and not value.replace("_", "").isalnum():
            raise ValueError("api_key_env must be an environment variable name")
        return value

    @property
    def api_key(self) -> str | None:
        return os.getenv(self.api_key_env) if self.api_key_env else None

    @property
    def configured(self) -> bool:
        return self.api_key_env is None or bool(self.api_key)


class ModelTarget(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: str
    model: str


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: str = "development"
    host: str = "0.0.0.0"
    port: int = Field(default=8000, ge=1024, le=65535)
    log_level: str = "INFO"
    api_auth_token: str = ""
    providers_json: str = "{}"
    model_routes_json: str = "{}"
    default_model: str = ""
    request_timeout_seconds: float = Field(default=60.0, gt=0, le=600)
    upstream_timeout_seconds: float = Field(default=25.0, gt=0, le=300)
    max_retries_per_provider: int = Field(default=1, ge=0, le=5)
    max_fallbacks: int = Field(default=2, ge=0, le=10)
    backoff_base_seconds: float = Field(default=0.2, ge=0, le=30)
    backoff_max_seconds: float = Field(default=3.0, ge=0, le=120)
    circuit_failure_threshold: int = Field(default=3, ge=1, le=100)
    circuit_cooldown_seconds: float = Field(default=30.0, gt=0, le=3600)
    circuit_half_open_max_calls: int = Field(default=1, ge=1, le=100)
    max_concurrent_requests: int = Field(default=100, ge=1, le=10000)
    max_concurrent_per_provider: int = Field(default=20, ge=1, le=1000)
    max_request_bytes: int = Field(default=1_048_576, ge=1024, le=50_000_000)
    max_response_bytes: int = Field(default=10_485_760, ge=1024, le=100_000_000)

    @field_validator("log_level")
    @classmethod
    def normalize_log_level(cls, value: str) -> str:
        result = value.upper()
        if result not in {"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"}:
            raise ValueError("log_level must be CRITICAL, ERROR, WARNING, INFO, or DEBUG")
        return result

    @model_validator(mode="after")
    def validate_runtime_settings(self) -> Settings:
        if self.backoff_max_seconds < self.backoff_base_seconds:
            raise ValueError(
                "BACKOFF_MAX_SECONDS must be greater than or equal to BACKOFF_BASE_SECONDS"
            )
        if self.app_env.lower() == "production" and not self.api_auth_token:
            raise ValueError("API_AUTH_TOKEN must be set when APP_ENV=production")
        return self

    @staticmethod
    def _decode_object(value: str, setting_name: str) -> dict[str, Any]:
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{setting_name} must contain valid JSON") from exc
        if not isinstance(parsed, dict):
            raise ValueError(f"{setting_name} must be a JSON object")
        return parsed

    def providers(self) -> dict[str, ProviderConfig]:
        raw = self._decode_object(self.providers_json, "PROVIDERS_JSON")
        try:
            return {name: ProviderConfig.model_validate(config) for name, config in raw.items()}
        except (ValidationError, TypeError) as exc:
            raise ValueError("PROVIDERS_JSON contains an invalid provider definition") from exc

    def routes(self) -> dict[str, list[ModelTarget]]:
        raw = self._decode_object(self.model_routes_json, "MODEL_ROUTES_JSON")
        result: dict[str, list[ModelTarget]] = {}
        try:
            for alias, targets in raw.items():
                if (
                    not isinstance(alias, str)
                    or not alias.strip()
                    or not isinstance(targets, list)
                    or not targets
                ):
                    raise ValueError
                result[alias] = [ModelTarget.model_validate(target) for target in targets]
        except (ValidationError, TypeError, ValueError) as exc:
            raise ValueError("MODEL_ROUTES_JSON contains an invalid model route") from exc
        return result

    def validate_routing(self) -> None:
        providers = self.providers()
        routes = self.routes()
        if self.default_model and self.default_model not in routes:
            raise ValueError("DEFAULT_MODEL must match a key in MODEL_ROUTES_JSON")
        for alias, targets in routes.items():
            for target in targets:
                if target.provider not in providers:
                    raise ValueError(f"Model route {alias!r} references an unknown provider")
        if self.app_env.lower() == "production" and not routes:
            raise ValueError("At least one model route must be configured in production")
        if self.app_env.lower() == "production" and not self.usable_routes():
            raise ValueError(
                "At least one production model route must have a configured provider credential"
            )

    def usable_routes(self) -> dict[str, list[ModelTarget]]:
        providers = self.providers()
        return {
            alias: [target for target in targets if providers[target.provider].configured]
            for alias, targets in self.routes().items()
            if any(providers[target.provider].configured for target in targets)
        }


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
