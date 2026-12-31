from pydantic_settings import BaseSettings
from typing import Optional
from pathlib import Path

_project_root = Path(__file__).parent.parent
_default_data_path = _project_root / "data" / "light_pollution" / "viirs_2024.tif"
_tree_data_path = _project_root / "data" / "tree_density" / "TreeMap2022_CONUS_ALSTK.tif"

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
    custom_spot_write_token: Optional[str] = None
    custom_spot_max_records: int = 100
    custom_spot_rate_limit_max_requests: int = 10
    custom_spot_rate_limit_window_seconds: int = 60
    model_config = {
        "env_file": ".env"
    }

settings = Settings()
