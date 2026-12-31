import json
from pathlib import Path
from typing import Annotated, Any, Optional

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode

_project_root = Path(__file__).parent.parent
_default_data_path = _project_root / "data" / "light_pollution" / "viirs_2024.tif"
_tree_data_path = _project_root / "data" / "tree_density" / "TreeMap2022_CONUS_ALSTK.tif"
DEFAULT_CORS_ALLOWED_ORIGINS = [
    "http://localhost:3000",
    "http://127.0.0.1:3000",
]


class Settings(BaseSettings):
    google_places_api_key: str = "dummy_key_for_testing"
    openroute_api_key: Optional[str] = None
    # Use an authenticated Redis URL in .env, e.g. redis://:<REDIS_PASSWORD>@localhost:6379/0
    redis_url: str = "redis://localhost:6379"
    light_pollution_data_path: str = str(_default_data_path)
    openweather_api_key: Optional[str] = None
    astronomy_id: Optional[str] = None
    astronomy_secret: Optional[str] = None
    tree_density_data_path: str = str(_tree_data_path)
    log_level: str = "INFO"  # Can be: DEBUG, INFO, WARNING, ERROR, CRITICAL
    enable_debug_endpoints: bool = False
    cors_allowed_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: list(DEFAULT_CORS_ALLOWED_ORIGINS)
    )
    custom_spot_write_token: Optional[str] = None
    custom_spot_max_records: int = 100
    custom_spot_rate_limit_max_requests: int = 10
    custom_spot_rate_limit_window_seconds: int = 60
    model_config = {
        "env_file": ".env"
    }

    @field_validator("cors_allowed_origins", mode="before")
    @classmethod
    def parse_cors_allowed_origins(cls, value: Any) -> list[str]:
        if isinstance(value, str):
            raw_value = value.strip()
            if not raw_value:
                return []
            if raw_value.startswith("["):
                try:
                    parsed = json.loads(raw_value)
                except json.JSONDecodeError as exc:
                    raise ValueError(
                        "cors_allowed_origins must be a valid JSON list or comma-separated string"
                    ) from exc
                if not isinstance(parsed, list):
                    raise ValueError("cors_allowed_origins JSON value must be a list of origin strings")
                raw_origins = parsed
            else:
                raw_origins = raw_value.split(",")
        elif isinstance(value, (list, tuple, set)):
            raw_origins = list(value)
        else:
            raise ValueError("cors_allowed_origins must be a list of strings or a comma-separated string")

        origins: list[str] = []
        for item in raw_origins:
            if not isinstance(item, str):
                raise ValueError("Each entry in cors_allowed_origins must be a string")
            origin = item.strip().rstrip("/")
            if not origin:
                continue
            if "*" in origin:
                raise ValueError("Wildcard origins ('*') are not allowed in cors_allowed_origins")
            if not (origin.startswith("http://") or origin.startswith("https://")):
                raise ValueError(
                    f"Invalid CORS origin '{origin}': origins must start with 'http://' or 'https://'"
                )
            origins.append(origin)

        return origins

settings = Settings()
