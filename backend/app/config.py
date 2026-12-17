from pydantic_settings import BaseSettings
from pydantic import Field


class Settings(BaseSettings):
    app_name: str = "Quotex AI Signal Engine"
    app_env: str = Field(default="development")
    twelve_data_api_key: str = Field(default="")
    twelve_data_plan: str = Field(default="free")
    authorized_otc_ws_url: str = Field(default="")
    authorized_otc_api_key: str = Field(default="")
    database_url: str = Field(default="sqlite+aiosqlite:///./quotex_signals.db")
    allowed_origins: str = Field(default="http://localhost:5173,http://localhost:3000")
    max_tick_staleness_seconds: int = Field(default=15)
    default_min_confidence: float = Field(default=80.0)
    payout_ratio: float = Field(default=0.85)
    min_calibration_samples: int = Field(default=50)

    class Config:
        env_file = ".env"
        extra = "ignore"


settings = Settings()
