import math
import uuid
from datetime import datetime, timezone, timedelta
from typing import Dict, Optional, List
from app.assets import ASSETS_BY_SYMBOL, SUPPORTED_TIMEFRAMES
from app.config import settings
from app.engine.candles import Candle
from app.engine.indicators import TechnicalAnalysisSnapshot
from app.schemas import SignalOut


class SignalLifecycleManager:
    def __init__(self) -> None:
        self._active: Dict[tuple, SignalOut] = {}
        self._calibration: Dict[tuple, tuple[bool, float, float]] = {}

    def set_calibration(self, symbol: str, timeframe: str, is_calibrated: bool, a: float, b: float) -> None:
        self._calibration[(symbol, timeframe)] = (is_calibrated, a, b)

    def _score_signal(self, symbol: str, timeframe: str, raw_score: float) -> tuple[float, str]:
        cal = self._calibration.get((symbol, timeframe))
        if cal and cal[0]:
            _, a, b = cal
            prob = 100.0 / (1.0 + math.exp(a * raw_score + b))
            return round(min(99.0, max(1.0, prob)), 1), "CALIBRATED_PROBABILITY"
        return round(raw_score, 1), "INDICATOR_CONFLUENCE"

    def evaluate_tick(
        self,
        symbol: str,
        timeframe: str,
        active_candle: Candle,
        did_close: bool,
        ta: TechnicalAnalysisSnapshot,
        data_timestamp_sec: float,
        min_confidence: float,
    ) -> Optional[SignalOut]:
        asset = ASSETS_BY_SYMBOL.get(symbol)
        if not asset or (asset.is_otc and not settings.authorized_otc_ws_url):
            return None

        key = (symbol, timeframe)
        existing = self._active.get(key)
        now = datetime.now(timezone.utc)
        data_dt = datetime.fromtimestamp(data_timestamp_sec, tz=timezone.utc)
        data_age_ms = max(1, int((now.timestamp() - data_timestamp_sec) * 1000))
        period_sec = SUPPORTED_TIMEFRAMES[timeframe]
        elapsed = max(0.0, now.timestamp() - active_candle.time)
        bar_ratio = min(1.0, elapsed / period_sec)

        score, score_type = self._score_signal(symbol, timeframe, ta.raw_confluence_score)

        if existing and existing.status in ("DEVELOPING", "CONFIRMED"):
            if did_close and existing.status == "DEVELOPING":
                if ta.direction_bias == existing.direction and score >= min_confidence:
                    existing.status = "CONFIRMED"
                    existing.confidence_score = score
                    existing.entry_reference = ta.close
                    existing.data_timestamp = data_dt
                    existing.data_age_ms = data_age_ms
                    return existing
                existing.status = "INVALIDATED"
                return existing

            if existing.status == "DEVELOPING" and (
                ta.direction_bias != existing.direction or score < (min_confidence - 5.0)
            ):
                existing.status = "INVALIDATED"
                return existing

            existing.signal_age_seconds = int((now - existing.generated_at).total_seconds())
            existing.data_age_ms = data_age_ms
            return None

        if ta.direction_bias in ("UP", "DOWN") and score >= min_confidence and bar_ratio >= 0.35 and ta.market_structure != "RANGING":
            sig = SignalOut(
                id=f"SIG-{uuid.uuid4().hex[:10].upper()}",
                symbol=symbol,
                display_name=asset.display_name,
                category=asset.category,
                is_otc=asset.is_otc,
                timeframe=timeframe,
                direction=ta.direction_bias,
                status="DEVELOPING",
                confidence_score=score,
                score_type=score_type,
                market_trend=ta.market_structure,
                entry_reference=round(ta.close, asset.pip_precision),
                expiry_seconds=period_sec,
                suggested_entry_window=f"Immediate ({int(max(5, period_sec - elapsed))}s remaining)",
                expires_at=now + timedelta(seconds=period_sec),
                generated_at=now,
                data_timestamp=data_dt,
                data_age_ms=data_age_ms,
                signal_age_seconds=0,
                reasons=ta.confirmations,
                indicators_snapshot={"rsi_14": round(ta.rsi_14, 2), "adx_14": round(ta.adx_14, 2)},
                result="PENDING",
                net_pnl_units=0.0,
            )
            self._active[key] = sig
            return sig
        return None

    def get_active_signals(self) -> List[SignalOut]:
        now = datetime.now(timezone.utc)
        out: List[SignalOut] = []
        for s in self._active.values():
            if s.status in ("DEVELOPING", "CONFIRMED") and now > s.expires_at:
                s.status = "EXPIRED"
            if s.status in ("DEVELOPING", "CONFIRMED"):
                s.signal_age_seconds = int((now - s.generated_at).total_seconds())
                out.append(s)
        return out
