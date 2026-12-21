from datetime import datetime
from typing import Literal, Optional, List, Dict, Any
from pydantic import BaseModel, Field


class AssetInfo(BaseModel):
    symbol: str
    twelve_data_symbol: str
    display_name: str
    category: Literal["PRECIOUS_METALS", "MAJOR_FOREX", "FOREX_CROSSES", "CRYPTO", "INDICES", "OTC"]
    is_otc: bool = False
    pip_precision: int = 5
    available: bool = True
    unavailable_reason: Optional[str] = None


class CandleOut(BaseModel):
    time: int
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0
    is_closed: bool = True


class SignalOut(BaseModel):
    id: str
    symbol: str
    display_name: str
    category: str
    is_otc: bool
    timeframe: str
    direction: Literal["UP", "DOWN"]
    status: Literal["DEVELOPING", "CONFIRMED", "INVALIDATED", "EXPIRED"]
    confidence_score: float
    score_type: Literal["CALIBRATED_PROBABILITY", "INDICATOR_CONFLUENCE"]
    market_trend: Literal["BULLISH", "BEARISH", "RANGING"]
    entry_reference: float
    close_price: Optional[float] = None
    expiry_seconds: int
    suggested_entry_window: str
    expires_at: datetime
    generated_at: datetime
    data_timestamp: datetime
    data_age_ms: int
    signal_age_seconds: int
    reasons: List[str]
    indicators_snapshot: Dict[str, Any]
    result: Literal["PENDING", "WIN", "LOSS", "TIE", "VOID"]
    net_pnl_units: float
    rank_score: float = 0.0


class SystemHealthOut(BaseModel):
    backend_status: Literal["ONLINE", "DEGRADED"]
    market_data_status: Literal["LIVE_WS", "REST_POLLING", "DISCONNECTED", "NO_API_KEY"]
    ws_connected: bool
    feed_latency_ms: int
    monitored_assets_count: int
    active_signals_count: int
    up_opportunities_count: int
    down_opportunities_count: int
    server_time: datetime
    otc_feed_connected: bool
    market_open: bool = True
    last_tick_at: Optional[datetime] = None
    last_error: Optional[str] = None
    rate_limited: bool = False
    rate_limit_retry_after_seconds: int = 0
    rate_limit_message: Optional[str] = None


class SignalDiagnosticOut(BaseModel):
    symbol: str
    timeframe: str
    code: str
    reason: str
    direction_bias: str = "NEUTRAL"
    score: float = 0.0
    min_confidence: float = 80.0
    market_trend: str = "RANGING"
    adx_14: float = 0.0
    rsi_14: float = 50.0
    bars_count: int = 0
    bar_progress_pct: int = 0
    confirmations: List[str] = Field(default_factory=list)
    updated_at: datetime


class PerformanceSummaryOut(BaseModel):
    total_settled: int
    wins: int
    losses: int
    ties: int
    win_rate: float
    net_profit_units: float
    payout_ratio: float
    by_asset: List[Dict[str, Any]]
    by_timeframe: List[Dict[str, Any]]
    by_session: List[Dict[str, Any]]


class BacktestRequest(BaseModel):
    symbol: str
    timeframe: str = "M1"
    bars: int = Field(default=1000, ge=300, le=5000)
    min_confidence: float = Field(default=80.0, ge=50.0, le=99.0)
    payout_ratio: float = Field(default=0.85, ge=0.5, le=1.0)
    train_split: float = Field(default=0.6, ge=0.4, le=0.8)


class BacktestResultOut(BaseModel):
    symbol: str
    timeframe: str
    total_bars_tested: int
    in_sample_signals: int
    in_sample_win_rate: float
    out_of_sample_signals: int
    out_of_sample_wins: int
    out_of_sample_losses: int
    out_of_sample_win_rate: float
    expected_value_per_trade: float
    net_return_units: float
    calibrated: bool
    sample_warning: Optional[str] = None
    recent_trades: List[Dict[str, Any]]
