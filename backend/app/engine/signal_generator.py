import math
import uuid
from datetime import datetime, timezone, timedelta
from typing import Dict, Optional, List
from app.assets import ASSETS_BY_SYMBOL, SUPPORTED_TIMEFRAMES
from app.config import settings
from app.engine.candles import Candle
from app.engine.indicators import TechnicalAnalysisSnapshot
from app.schemas import SignalOut, SignalDiagnosticOut


class SignalLifecycleManager:
    def __init__(self) -> None:
        self._active: Dict[tuple, SignalOut] = {}
        self._calibration: Dict[tuple, tuple[bool, float, float]] = {}
        self._invalidated_bar: Dict[tuple, int] = {}
        self._diagnostics: Dict[tuple, SignalDiagnosticOut] = {}

    def set_calibration(self, symbol: str, timeframe: str, is_calibrated: bool, a: float, b: float) -> None:
        self._calibration[(symbol, timeframe)] = (is_calibrated, a, b)

    def record_diagnostic(
        self,
        symbol: str,
        timeframe: str,
        code: str,
        reason: str,
        *,
        direction_bias: str = "NEUTRAL",
        score: float = 0.0,
        min_confidence: float = 80.0,
        market_trend: str = "RANGING",
        adx_14: float = 0.0,
        rsi_14: float = 50.0,
        bars_count: int = 0,
        bar_progress_pct: int = 0,
        confirmations: Optional[List[str]] = None,
        now: Optional[datetime] = None,
    ) -> SignalDiagnosticOut:
        diag = SignalDiagnosticOut(
            symbol=symbol,
            timeframe=timeframe,
            code=code,
            reason=reason,
            direction_bias=direction_bias,
            score=round(float(score), 1),
            min_confidence=round(float(min_confidence), 1),
            market_trend=market_trend,
            adx_14=round(float(adx_14), 1),
            rsi_14=round(float(rsi_14), 1),
            bars_count=bars_count,
            bar_progress_pct=max(0, min(100, int(bar_progress_pct))),
            confirmations=list(confirmations or []),
            updated_at=now or datetime.now(timezone.utc),
        )
        self._diagnostics[(symbol, timeframe)] = diag
        return diag

    def get_diagnostics(self, symbol: Optional[str] = None, timeframe: Optional[str] = None) -> List[SignalDiagnosticOut]:
        out: List[SignalDiagnosticOut] = []
        sym_f = symbol.strip().upper() if symbol else None
        tf_f = timeframe.strip().upper() if (timeframe and timeframe.strip().upper() != "ALL") else None
        for (sym, tf), diag in sorted(self._diagnostics.items()):
            if sym_f and sym.upper() != sym_f:
                continue
            if tf_f and tf.upper() != tf_f:
                continue
            out.append(diag)
        return out

    def _explain_no_signal(
        self,
        ta: TechnicalAnalysisSnapshot,
        score: float,
        min_confidence: float,
        bar_ratio: float,
        did_close: bool,
        invalidated_this_bar: bool,
    ) -> tuple[str, str]:
        if invalidated_this_bar and not did_close:
            return (
                "INVALIDATED_THIS_BAR",
                "Previous developing setup on this candle was invalidated — waiting for the next candle close.",
            )
        if ta.market_structure == "RANGING":
            if ta.adx_14 < 18.0:
                return (
                    "RANGING_MARKET",
                    f"Market is RANGING: ADX {ta.adx_14:.1f} is below 18.0 minimum trend strength (EMA 9/20/50 trend filter).",
                )
            return (
                "RANGING_MARKET",
                f"Market is RANGING: EMA 9/20/50 are not aligned ({ta.ema_9:.2f} / {ta.ema_20:.2f} / {ta.ema_50:.2f}).",
            )
        if ta.direction_bias not in ("UP", "DOWN"):
            return (
                "NO_DIRECTION_BIAS",
                "No clear UP/DOWN direction bias (fewer than 3 confirming indicators or tied bullish/bearish score).",
            )
        if score < min_confidence:
            gap = round(min_confidence - score, 1)
            return (
                "LOW_CONFIDENCE",
                f"Score {score:.1f}/100 is {gap:.1f} pts below minimum threshold {min_confidence:.1f}/100 (bias: {ta.direction_bias}, ADX {ta.adx_14:.1f}).",
            )
        if not did_close and bar_ratio < 0.35:
            pct = int(round(bar_ratio * 100))
            return (
                "WAITING_CANDLE_PROGRESS",
                f"Setup meets threshold ({score:.1f}/100 {ta.direction_bias}) — waiting for candle progress ({pct}% elapsed; needs ≥ 35% or candle close).",
            )
        return ("WAITING_CONFIRMATION", "Monitoring live ticks for entry confirmation.")

    def _score_signal(self, symbol: str, timeframe: str, raw_score: float) -> tuple[float, str]:
        cal = self._calibration.get((symbol, timeframe))
        if cal and cal[0]:
            _, a, b = cal
            z = max(-60.0, min(60.0, a * raw_score + b))
            prob = 100.0 / (1.0 + math.exp(z))
            return round(min(99.0, max(1.0, prob)), 1), "CALIBRATED_PROBABILITY"
        return round(raw_score, 1), "INDICATOR_CONFLUENCE"

    def _build_entry_window(self, remaining_sec: int, status: str) -> str:
        rem = max(0, int(remaining_sec))
        if status == "CONFIRMED":
            return f"Enter now ({rem}s until expiry)"
        return f"Watch candle close ({rem}s remaining)"

    def _compute_confirmed_expiry(self, candle_start_sec: int, period_sec: int, now: datetime) -> datetime:
        # Align confirmed expiry cleanly to the close of the newly opened candle.
        target_ts = candle_start_sec + period_sec
        if target_ts - now.timestamp() < max(10.0, period_sec * 0.4):
            target_ts = now.timestamp() + period_sec
        return datetime.fromtimestamp(target_ts, tz=timezone.utc)

    def evaluate_tick(
        self,
        symbol: str,
        timeframe: str,
        active_candle: Candle,
        did_close: bool,
        ta: TechnicalAnalysisSnapshot,
        data_timestamp_sec: float,
        min_confidence: float,
        closed_ta: Optional[TechnicalAnalysisSnapshot] = None,
        bars_count: int = 0,
    ) -> Optional[SignalOut]:
        asset = ASSETS_BY_SYMBOL.get(symbol)
        if not asset or (asset.is_otc and not settings.authorized_otc_ws_url):
            return None

        key = (symbol, timeframe)
        existing = self._active.get(key)
        now = datetime.now(timezone.utc)
        data_dt = datetime.fromtimestamp(data_timestamp_sec, tz=timezone.utc)
        raw_age_ms = int((now.timestamp() - data_timestamp_sec) * 1000)
        data_age_ms = max(1, raw_age_ms)
        period_sec = SUPPORTED_TIMEFRAMES[timeframe]
        elapsed = max(0.0, now.timestamp() - active_candle.time)
        bar_ratio = min(1.0, elapsed / period_sec)
        bar_pct = int(round(bar_ratio * 100))

        # Always expire finished signals before evaluating new ones so a timeframe never gets stuck
        if existing and existing.status in ("DEVELOPING", "CONFIRMED") and now >= existing.expires_at:
            existing.status = "EXPIRED"
            existing.signal_age_seconds = max(0, int((now - existing.generated_at).total_seconds()))
            existing.data_age_ms = data_age_ms
            existing = None

        eval_ta = closed_ta if (did_close and closed_ta is not None) else ta
        score, score_type = self._score_signal(symbol, timeframe, eval_ta.raw_confluence_score)
        live_score, live_score_type = self._score_signal(symbol, timeframe, ta.raw_confluence_score)

        if existing and existing.status in ("DEVELOPING", "CONFIRMED"):
            if did_close and existing.status == "DEVELOPING":
                if (
                    eval_ta.direction_bias == existing.direction
                    and eval_ta.market_structure != "RANGING"
                    and score >= min_confidence
                ):
                    expires_at = self._compute_confirmed_expiry(active_candle.time, period_sec, now)
                    rem_sec = int(max(0, (expires_at - now).total_seconds()))
                    existing.status = "CONFIRMED"
                    existing.confidence_score = score
                    existing.score_type = score_type
                    existing.market_trend = eval_ta.market_structure
                    existing.entry_reference = round(ta.close, asset.pip_precision)
                    existing.generated_at = now
                    existing.expires_at = expires_at
                    existing.suggested_entry_window = self._build_entry_window(rem_sec, "CONFIRMED")
                    existing.data_timestamp = data_dt
                    existing.data_age_ms = data_age_ms
                    existing.signal_age_seconds = 0
                    existing.reasons = eval_ta.confirmations
                    existing.indicators_snapshot = {
                        "rsi_14": round(eval_ta.rsi_14, 2),
                        "adx_14": round(eval_ta.adx_14, 2),
                        "macd_hist": round(eval_ta.macd_hist, 6),
                        "stoch_k": round(eval_ta.stoch_k, 2),
                        "stoch_d": round(eval_ta.stoch_d, 2),
                    }
                    self.record_diagnostic(
                        symbol, timeframe, "SIGNAL_ACTIVE",
                        f"Active CONFIRMED {existing.direction} signal ({score:.1f}/100).",
                        direction_bias=eval_ta.direction_bias, score=score, min_confidence=min_confidence,
                        market_trend=eval_ta.market_structure, adx_14=eval_ta.adx_14, rsi_14=eval_ta.rsi_14,
                        bars_count=bars_count, bar_progress_pct=bar_pct, confirmations=eval_ta.confirmations, now=now,
                    )
                    return existing
                existing.status = "INVALIDATED"
                existing.data_timestamp = data_dt
                existing.data_age_ms = data_age_ms
                existing.signal_age_seconds = max(0, int((now - existing.generated_at).total_seconds()))
                self._invalidated_bar[key] = active_candle.time
                self.record_diagnostic(
                    symbol, timeframe, "INVALIDATED_THIS_BAR",
                    f"Developing {existing.direction} signal was invalidated at candle close (score {score:.1f}/{min_confidence:.1f}, trend {eval_ta.market_structure}).",
                    direction_bias=eval_ta.direction_bias, score=score, min_confidence=min_confidence,
                    market_trend=eval_ta.market_structure, adx_14=eval_ta.adx_14, rsi_14=eval_ta.rsi_14,
                    bars_count=bars_count, bar_progress_pct=bar_pct, confirmations=eval_ta.confirmations, now=now,
                )
                return existing

            if existing.status == "DEVELOPING" and (
                ta.direction_bias != existing.direction or live_score < (min_confidence - 5.0)
            ):
                existing.status = "INVALIDATED"
                existing.data_timestamp = data_dt
                existing.data_age_ms = data_age_ms
                existing.signal_age_seconds = max(0, int((now - existing.generated_at).total_seconds()))
                self._invalidated_bar[key] = active_candle.time
                self.record_diagnostic(
                    symbol, timeframe, "INVALIDATED_THIS_BAR",
                    f"Developing {existing.direction} signal invalidated mid-candle (now {ta.direction_bias} {live_score:.1f}/{min_confidence:.1f}).",
                    direction_bias=ta.direction_bias, score=live_score, min_confidence=min_confidence,
                    market_trend=ta.market_structure, adx_14=ta.adx_14, rsi_14=ta.rsi_14,
                    bars_count=bars_count, bar_progress_pct=bar_pct, confirmations=ta.confirmations, now=now,
                )
                return existing

            existing.signal_age_seconds = max(0, int((now - existing.generated_at).total_seconds()))
            existing.data_age_ms = data_age_ms
            rem_sec = int(max(0, (existing.expires_at - now).total_seconds()))
            existing.suggested_entry_window = self._build_entry_window(rem_sec, existing.status)
            if existing.status == "DEVELOPING":
                existing.confidence_score = live_score
            self.record_diagnostic(
                symbol, timeframe, "SIGNAL_ACTIVE",
                f"Active {existing.status} {existing.direction} signal ({existing.confidence_score:.1f}/100).",
                direction_bias=ta.direction_bias, score=live_score, min_confidence=min_confidence,
                market_trend=ta.market_structure, adx_14=ta.adx_14, rsi_14=ta.rsi_14,
                bars_count=bars_count, bar_progress_pct=bar_pct, confirmations=ta.confirmations, now=now,
            )
            return None

        # Ignore heavily stale ticks when creating brand-new signals
        if raw_age_ms > settings.max_tick_staleness_seconds * 1000:
            self.record_diagnostic(
                symbol, timeframe, "STALE_TICK",
                f"Latest market tick is stale ({raw_age_ms / 1000:.1f}s old > max {settings.max_tick_staleness_seconds}s) — skipping new signal.",
                direction_bias=ta.direction_bias, score=live_score, min_confidence=min_confidence,
                market_trend=ta.market_structure, adx_14=ta.adx_14, rsi_14=ta.rsi_14,
                bars_count=bars_count, bar_progress_pct=bar_pct, confirmations=ta.confirmations, now=now,
            )
            return None

        # On candle close, fire a CONFIRMED signal immediately right at the new candle open
        if (
            did_close
            and eval_ta.direction_bias in ("UP", "DOWN")
            and eval_ta.market_structure != "RANGING"
            and score >= min_confidence
        ):
            expires_at = self._compute_confirmed_expiry(active_candle.time, period_sec, now)
            rem_sec = int(max(0, (expires_at - now).total_seconds()))
            sig = SignalOut(
                id=f"SIG-{uuid.uuid4().hex[:10].upper()}",
                symbol=symbol,
                display_name=asset.display_name,
                category=asset.category,
                is_otc=asset.is_otc,
                timeframe=timeframe,
                direction=eval_ta.direction_bias,
                status="CONFIRMED",
                confidence_score=score,
                score_type=score_type,
                market_trend=eval_ta.market_structure,
                entry_reference=round(ta.close, asset.pip_precision),
                expiry_seconds=period_sec,
                suggested_entry_window=self._build_entry_window(rem_sec, "CONFIRMED"),
                expires_at=expires_at,
                generated_at=now,
                data_timestamp=data_dt,
                data_age_ms=data_age_ms,
                signal_age_seconds=0,
                reasons=eval_ta.confirmations,
                indicators_snapshot={
                    "rsi_14": round(eval_ta.rsi_14, 2),
                    "adx_14": round(eval_ta.adx_14, 2),
                    "macd_hist": round(eval_ta.macd_hist, 6),
                    "stoch_k": round(eval_ta.stoch_k, 2),
                    "stoch_d": round(eval_ta.stoch_d, 2),
                },
                result="PENDING",
                net_pnl_units=0.0,
            )
            self._active[key] = sig
            self._invalidated_bar.pop(key, None)
            self.record_diagnostic(
                symbol, timeframe, "SIGNAL_ACTIVE",
                f"Active CONFIRMED {sig.direction} signal ({score:.1f}/100).",
                direction_bias=eval_ta.direction_bias, score=score, min_confidence=min_confidence,
                market_trend=eval_ta.market_structure, adx_14=eval_ta.adx_14, rsi_14=eval_ta.rsi_14,
                bars_count=bars_count, bar_progress_pct=bar_pct, confirmations=eval_ta.confirmations, now=now,
            )
            return sig

        # Intra-candle DEVELOPING signal (prevents repeat spam on a bar already invalidated)
        invalidated_this_bar = self._invalidated_bar.get(key) == active_candle.time
        if (
            not invalidated_this_bar
            and ta.direction_bias in ("UP", "DOWN")
            and live_score >= min_confidence
            and bar_ratio >= 0.35
            and ta.market_structure != "RANGING"
        ):
            rem_sec = int(max(5, period_sec - elapsed))
            sig = SignalOut(
                id=f"SIG-{uuid.uuid4().hex[:10].upper()}",
                symbol=symbol,
                display_name=asset.display_name,
                category=asset.category,
                is_otc=asset.is_otc,
                timeframe=timeframe,
                direction=ta.direction_bias,
                status="DEVELOPING",
                confidence_score=live_score,
                score_type=live_score_type,
                market_trend=ta.market_structure,
                entry_reference=round(ta.close, asset.pip_precision),
                expiry_seconds=period_sec,
                suggested_entry_window=self._build_entry_window(rem_sec, "DEVELOPING"),
                expires_at=now + timedelta(seconds=period_sec),
                generated_at=now,
                data_timestamp=data_dt,
                data_age_ms=data_age_ms,
                signal_age_seconds=0,
                reasons=ta.confirmations,
                indicators_snapshot={
                    "rsi_14": round(ta.rsi_14, 2),
                    "adx_14": round(ta.adx_14, 2),
                    "macd_hist": round(ta.macd_hist, 6),
                    "stoch_k": round(ta.stoch_k, 2),
                    "stoch_d": round(ta.stoch_d, 2),
                },
                result="PENDING",
                net_pnl_units=0.0,
            )
            self._active[key] = sig
            self.record_diagnostic(
                symbol, timeframe, "SIGNAL_ACTIVE",
                f"Active DEVELOPING {sig.direction} signal ({live_score:.1f}/100).",
                direction_bias=ta.direction_bias, score=live_score, min_confidence=min_confidence,
                market_trend=ta.market_structure, adx_14=ta.adx_14, rsi_14=ta.rsi_14,
                bars_count=bars_count, bar_progress_pct=bar_pct, confirmations=ta.confirmations, now=now,
            )
            return sig

        code, reason = self._explain_no_signal(ta, live_score, min_confidence, bar_ratio, did_close, invalidated_this_bar)
        self.record_diagnostic(
            symbol, timeframe, code, reason,
            direction_bias=ta.direction_bias, score=live_score, min_confidence=min_confidence,
            market_trend=ta.market_structure, adx_14=ta.adx_14, rsi_14=ta.rsi_14,
            bars_count=bars_count, bar_progress_pct=bar_pct, confirmations=ta.confirmations, now=now,
        )
        return None

    def expire_stale_signals(self) -> List[SignalOut]:
        now = datetime.now(timezone.utc)
        expired: List[SignalOut] = []
        for s in self._active.values():
            if s.status in ("DEVELOPING", "CONFIRMED") and now >= s.expires_at:
                s.status = "EXPIRED"
                s.signal_age_seconds = max(0, int((now - s.generated_at).total_seconds()))
                expired.append(s)
        return expired

    def get_active_signals(self) -> List[SignalOut]:
        now = datetime.now(timezone.utc)
        out: List[SignalOut] = []
        for s in self._active.values():
            if s.status in ("DEVELOPING", "CONFIRMED") and now >= s.expires_at:
                s.status = "EXPIRED"
            if s.status in ("DEVELOPING", "CONFIRMED"):
                s.signal_age_seconds = max(0, int((now - s.generated_at).total_seconds()))
                rem_sec = int(max(0, (s.expires_at - now).total_seconds()))
                s.suggested_entry_window = self._build_entry_window(rem_sec, s.status)
                out.append(s)
        return out
