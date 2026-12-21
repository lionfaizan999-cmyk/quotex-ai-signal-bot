from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field

_BACKEND_DIR = Path(__file__).resolve().parent.parent
_ENV_FILES = [
    str(_BACKEND_DIR / ".env"),
    str(_BACKEND_DIR.parent / ".env"),
    ".env",
]


class Settings(BaseSettings):
    app_name: str = "Quotex AI Signal Engine"
    app_env: str = Field(default="development")
    twelve_data_api_key: str = Field(default="")
    twelve_data_plan: str = Field(default="free")
    authorized_otc_ws_url: str = Field(default="")
    authorized_otc_api_key: str = Field(default="")
    database_url: str = Field(default="sqlite+aiosqlite:///./quotex_signals.db")
    allowed_origins: str = Field(default="http://localhost:5173,http://localhost:3000")
    max_tick_staleness_seconds: int = Field(default=30)
    rest_poll_interval_seconds: int = Field(default=15)
    default_min_confidence: float = Field(default=80.0)
    payout_ratio: float = Field(default=0.85)
    min_calibration_samples: int = Field(default=50)

    model_config = SettingsConfigDict(
        env_file=_ENV_FILES,
        extra="ignore",
    )


settings = Settings()
