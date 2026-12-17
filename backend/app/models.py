from datetime import datetime, timezone
from sqlalchemy import String, Float, Integer, Boolean, DateTime, JSON, Index
from sqlalchemy.orm import Mapped, mapped_column
from app.database import Base


class SignalRecord(Base):
    __tablename__ = "signals"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(32), index=True)
    display_name: Mapped[str] = mapped_column(String(64))
    category: Mapped[str] = mapped_column(String(32), index=True)
    is_otc: Mapped[bool] = mapped_column(Boolean, default=False)
    timeframe: Mapped[str] = mapped_column(String(8), index=True)
    direction: Mapped[str] = mapped_column(String(8))
    status: Mapped[str] = mapped_column(String(20), index=True)
    confidence_score: Mapped[float] = mapped_column(Float)
    score_type: Mapped[str] = mapped_column(String(32))
    market_trend: Mapped[str] = mapped_column(String(16))
    entry_reference: Mapped[float] = mapped_column(Float)
    close_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    expiry_seconds: Mapped[int] = mapped_column(Integer)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    generated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    data_timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    data_age_ms: Mapped[int] = mapped_column(Integer)
    reasons: Mapped[list] = mapped_column(JSON, default=list)
    indicators_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    result: Mapped[str] = mapped_column(String(16), default="PENDING", index=True)
    payout_ratio: Mapped[float] = mapped_column(Float, default=0.85)
    net_pnl_units: Mapped[float] = mapped_column(Float, default=0.0)
    session_name: Mapped[str] = mapped_column(String(24), default="GLOBAL")

    __table_args__ = (
        Index("ix_signals_symbol_tf_status", "symbol", "timeframe", "status"),
    )


class CalibrationMetric(Base):
    __tablename__ = "calibration_metrics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    symbol: Mapped[str] = mapped_column(String(32), index=True)
    timeframe: Mapped[str] = mapped_column(String(8), index=True)
    sample_size: Mapped[int] = mapped_column(Integer, default=0)
    out_of_sample_win_rate: Mapped[float] = mapped_column(Float, default=0.0)
    expected_value_per_trade: Mapped[float] = mapped_column(Float, default=0.0)
    platt_a: Mapped[float] = mapped_column(Float, default=-0.08)
    platt_b: Mapped[float] = mapped_column(Float, default=5.5)
    is_calibrated: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
