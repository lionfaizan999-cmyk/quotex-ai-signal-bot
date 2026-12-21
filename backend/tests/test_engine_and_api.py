import math
from datetime import datetime, timezone, timedelta
import pandas as pd
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.engine.candles import MultiTimeframeCandleStore, Candle
from app.engine.indicators import compute_indicators, TechnicalAnalysisSnapshot
from app.engine.scanner import BestSignalScanner
from app.engine.signal_generator import SignalLifecycleManager
from app.engine.settlement import settle_expired_signals, ensure_utc
from app.backtest.engine import run_walk_forward_backtest
from app.market_data.base import HistoricalBar, MarketTick
from app.database import init_db, AsyncSessionLocal
from app.models import SignalRecord
from app.schemas import SignalOut
from app.main import app


def _make_ta(direction: str = "UP", score: float = 85.0, close: float = 3620.556, structure: str = "BULLISH") -> TechnicalAnalysisSnapshot:
    return TechnicalAnalysisSnapshot(
        close=close,
        ema_9=close,
        ema_20=close - 1,
        ema_50=close - 2,
        ema_200=close - 5,
        sma_20=close - 1,
        rsi_14=60.0,
        macd_line=0.5,
        macd_signal=0.2,
        macd_hist=0.3,
        bb_upper=close + 3,
        bb_middle=close,
        bb_lower=close - 3,
        stoch_k=70.0,
        stoch_d=60.0,
        adx_14=28.0,
        atr_14=1.5,
        vwap=close - 0.5,
        nearest_support=close - 4,
        nearest_resistance=close + 4,
        market_structure=structure,
        candlestick_pattern="NONE",
        breakout_state="NONE",
        raw_confluence_score=score,
        direction_bias=direction,
        confirmations=["EMA 9/20/50 bullish alignment", "MACD bullish momentum expansion", "Trend strength ADX 28.0"],
    )


def test_historical_load_sorts_dedups_and_preserves_live_candles():
    store = MultiTimeframeCandleStore()
    bars = [
        HistoricalBar("XAU/USD", 120, 100, 102, 99, 101, 0),
        HistoricalBar("XAU/USD", 60, 99, 101, 98, 100, 0),
        HistoricalBar("XAU/USD", 120, 100, 103, 99, 102, 0),  # dup overwrites
    ]
    store.load_historical_1m("XAU/USD", bars)
    m1 = store.get_candles("XAU/USD", "M1")
    assert [c.time for c in m1] == [60, 120]
    assert m1[1].high == 103

    # Ingest a live tick in bucket 180, then reload history up to 120 -> bucket 180 MUST survive
    store.ingest_tick(MarketTick("XAU/USD", price=105.0, timestamp_sec=185.0))
    store.load_historical_1m("XAU/USD", bars)
    m1_after = store.get_candles("XAU/USD", "M1")
    assert [c.time for c in m1_after] == [60, 120, 180]
    assert m1_after[-1].close == 105.0


def test_indicators_no_nan_when_recent_volume_zero():
    rows = []
    for i in range(100):
        base = 3600.0 + i * 0.2
        rows.append(
            {
                "time": i * 60,
                "open": base,
                "high": base + 0.5,
                "low": base - 0.3,
                "close": base + 0.1,
                # Old bars have volume, last 60 bars have 0 volume (triggers old VWAP NaN bug)
                "volume": 100.0 if i < 20 else 0.0,
            }
        )
    ta = compute_indicators(pd.DataFrame(rows))
    assert ta is not None
    assert math.isfinite(ta.vwap)
    assert math.isfinite(ta.rsi_14)
    assert math.isfinite(ta.adx_14)
    assert math.isfinite(ta.raw_confluence_score)


def test_signal_confirmed_on_candle_close_resets_expiry_and_rounds_entry():
    mgr = SignalLifecycleManager()
    now_ts = datetime.now(timezone.utc).timestamp()
    bar_start = int(now_ts // 60) * 60
    active_candle = Candle(bar_start, 3620, 3622, 3619, 3621, 0, 5, False)

    # First emit CONFIRMED on candle close (even with no prior DEVELOPING signal!)
    sig = mgr.evaluate_tick(
        symbol="XAU/USD",
        timeframe="M1",
        active_candle=active_candle,
        did_close=True,
        ta=_make_ta("UP", 88.0, 3621.4567, "BULLISH"),
        data_timestamp_sec=now_ts,
        min_confidence=80.0,
        closed_ta=_make_ta("UP", 88.0, 3621.4567, "BULLISH"),
    )
    assert sig is not None
    assert sig.status == "CONFIRMED"
    assert sig.entry_reference == 3621.46
    assert (sig.expires_at - datetime.now(timezone.utc)).total_seconds() >= 10.0


def test_signal_manager_expires_old_signal_before_next_tick():
    mgr = SignalLifecycleManager()
    now = datetime.now(timezone.utc)
    expired_sig = SignalOut(
        id="SIG-OLD",
        symbol="XAU/USD",
        display_name="GOLD (XAU/USD)",
        category="PRECIOUS_METALS",
        is_otc=False,
        timeframe="M1",
        direction="UP",
        status="CONFIRMED",
        confidence_score=88.0,
        score_type="INDICATOR_CONFLUENCE",
        market_trend="BULLISH",
        entry_reference=3620.0,
        expiry_seconds=60,
        suggested_entry_window="Enter now",
        expires_at=now - timedelta(seconds=5),
        generated_at=now - timedelta(seconds=65),
        data_timestamp=now - timedelta(seconds=65),
        data_age_ms=100,
        signal_age_seconds=65,
        reasons=["EMA alignment"],
        indicators_snapshot={},
        result="PENDING",
        net_pnl_units=0.0,
    )
    mgr._active[("XAU/USD", "M1")] = expired_sig

    expired_list = mgr.expire_stale_signals()
    assert len(expired_list) == 1
    assert expired_list[0].status == "EXPIRED"

    # Now a new candle close MUST produce a brand-new signal instead of being stuck
    bar_start = int(now.timestamp() // 60) * 60
    new_sig = mgr.evaluate_tick(
        symbol="XAU/USD",
        timeframe="M1",
        active_candle=Candle(bar_start, 3620, 3621, 3619, 3620.5, 0, 1, False),
        did_close=True,
        ta=_make_ta("DOWN", 86.0, 3620.5, "BEARISH"),
        data_timestamp_sec=now.timestamp(),
        min_confidence=80.0,
        closed_ta=_make_ta("DOWN", 86.0, 3620.5, "BEARISH"),
    )
    assert new_sig is not None
    assert new_sig.id != "SIG-OLD"
    assert new_sig.direction == "DOWN"
    assert new_sig.status == "CONFIRMED"


def test_signal_score_calibration_no_overflow():
    mgr = SignalLifecycleManager()
    mgr.set_calibration("XAU/USD", "M1", True, 100.0, 10000.0)
    score, score_type = mgr._score_signal("XAU/USD", "M1", 90.0)
    assert score_type == "CALIBRATED_PROBABILITY"
    assert 1.0 <= score <= 99.0


def test_scanner_keeps_valid_m5_signal_past_180s():
    now = datetime.now(timezone.utc)
    s = SignalOut(
        id="SIG-M5",
        symbol="XAU/USD",
        display_name="GOLD (XAU/USD)",
        category="PRECIOUS_METALS",
        is_otc=False,
        timeframe="M5",
        direction="UP",
        status="CONFIRMED",
        confidence_score=85.0,
        score_type="INDICATOR_CONFLUENCE",
        market_trend="BULLISH",
        entry_reference=3620.0,
        expiry_seconds=300,
        suggested_entry_window="Enter now (80s)",
        expires_at=now + timedelta(seconds=80),
        generated_at=now - timedelta(seconds=220),
        data_timestamp=now - timedelta(seconds=220),
        data_age_ms=200,
        signal_age_seconds=220,
        reasons=["EMA alignment"],
        indicators_snapshot={},
        result="PENDING",
        net_pnl_units=0.0,
    )
    ranked = BestSignalScanner.rank_signals([s])
    assert len(ranked) == 1
    assert ranked[0].id == "SIG-M5"


def test_backtest_short_df_returns_warning_without_crash():
    df = pd.DataFrame([{"time": i * 60, "open": 100, "high": 101, "low": 99, "close": 100, "volume": 0} for i in range(20)])
    res, (cal, _, _) = run_walk_forward_backtest("XAU/USD", "M1", df)
    assert cal is False
    assert res.sample_warning is not None


@pytest.mark.asyncio
async def test_api_health_performance_and_history_utc():
    await init_db()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        r_health = await client.get("/api/health")
        assert r_health.status_code == 200
        h = r_health.json()
        assert h["market_data_status"] in ("LIVE_WS", "REST_POLLING", "DISCONNECTED", "NO_API_KEY")
        assert "market_open" in h

        r_perf = await client.get("/api/performance")
        assert r_perf.status_code == 200
        p = r_perf.json()
        for field in ("total_settled", "wins", "losses", "ties", "win_rate", "net_profit_units", "payout_ratio", "by_asset", "by_timeframe", "by_session"):
            assert field in p

        r_hist = await client.get("/api/signals/history?limit=5")
        assert r_hist.status_code == 200
        hist = r_hist.json()
        for row in hist:
            # Must include explicit UTC timezone offset (+00:00 or Z)
            assert row["expires_at"].endswith("+00:00") or row["expires_at"].endswith("Z")
            assert row["generated_at"].endswith("+00:00") or row["generated_at"].endswith("Z")

        r_bad_tf = await client.get("/api/candles/XAU/USD?timeframe=BAD")
        assert r_bad_tf.status_code == 400

        r_bad_sym = await client.post("/api/watchlist/toggle?symbol=BTC/USD")
        assert r_bad_sym.status_code == 400


@pytest.mark.asyncio
async def test_settlement_marks_invalidated_as_void_not_win_loss():
    await init_db()
    sig_id = "SIG-TEST-INV-VOID"
    now = datetime.now(timezone.utc)
    store = MultiTimeframeCandleStore()
    store.ingest_tick(MarketTick("XAU/USD", price=3650.0, timestamp_sec=now.timestamp()))

    async with AsyncSessionLocal() as db:
        old = await db.get(SignalRecord, sig_id)
        if old:
            await db.delete(old)
            await db.commit()
        db.add(
            SignalRecord(
                id=sig_id,
                symbol="XAU/USD",
                display_name="GOLD (XAU/USD)",
                category="PRECIOUS_METALS",
                is_otc=False,
                timeframe="M1",
                direction="UP",
                status="INVALIDATED",
                confidence_score=80.0,
                score_type="INDICATOR_CONFLUENCE",
                market_trend="BULLISH",
                entry_reference=3600.0,
                expiry_seconds=60,
                expires_at=now - timedelta(seconds=10),
                generated_at=now - timedelta(seconds=70),
                data_timestamp=now - timedelta(seconds=70),
                data_age_ms=100,
                reasons=[],
                indicators_snapshot={},
                result="PENDING",
                payout_ratio=0.85,
                session_name="NEW_YORK",
            )
        )
        await db.commit()

        await settle_expired_signals(db, store)
        refreshed = await db.get(SignalRecord, sig_id)
        assert refreshed is not None
        assert refreshed.result == "VOID"
        assert refreshed.net_pnl_units == 0.0

        # Clean up test row
        await db.delete(refreshed)
        await db.commit()


def test_diagnostics_explain_ranging_low_confidence_and_waiting_progress():
    mgr = SignalLifecycleManager()
    now_ts = datetime.now(timezone.utc).timestamp()
    bar_start = int(now_ts // 60) * 60
    candle = Candle(bar_start, 3620, 3621, 3619, 3620.5, 0, 2, False)

    # 1. Ranging market
    ta_ranging = _make_ta("NEUTRAL", 40.0, 3620.5, "RANGING")
    ta_ranging.adx_14 = 12.5
    mgr.evaluate_tick("XAU/USD", "M1", candle, False, ta_ranging, now_ts, 80.0, bars_count=120)
    diags = mgr.get_diagnostics("XAU/USD", "M1")
    assert len(diags) == 1
    assert diags[0].code == "RANGING_MARKET"
    assert "12.5" in diags[0].reason

    # 2. Low confidence
    ta_low = _make_ta("DOWN", 65.0, 3620.5, "BEARISH")
    mgr.evaluate_tick("XAU/USD", "M1", candle, False, ta_low, now_ts, 80.0, bars_count=120)
    d2 = mgr.get_diagnostics("XAU/USD", "M1")[0]
    assert d2.code == "LOW_CONFIDENCE"
    assert "65.0" in d2.reason and "80.0" in d2.reason


def test_twelvedata_rate_limit_tracking_fields():
    from app.market_data.twelvedata import TwelveDataProvider
    p = TwelveDataProvider()
    assert p.is_rate_limited is False
    assert p.rate_limit_retry_after_seconds == 0
    assert p.rate_limit_message is None

    p._trip_td(120.0, "HTTP 429 Rate Limit", is_rate_limit=True, api_message="Daily API credit limit reached")
    assert p.is_rate_limited is True
    assert 1 <= p.rate_limit_retry_after_seconds <= 120
    assert "Daily API credit limit reached" in (p.rate_limit_message or "")


@pytest.mark.asyncio
async def test_api_diagnostics_and_health_rate_limit_fields():
    await init_db()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        r_health = await client.get("/api/health")
        assert r_health.status_code == 200
        h = r_health.json()
        assert "rate_limited" in h
        assert "rate_limit_retry_after_seconds" in h
        assert "rate_limit_message" in h

        r_diag = await client.get("/api/signals/diagnostics?symbol=XAU/USD&timeframe=M1")
        assert r_diag.status_code == 200
        assert isinstance(r_diag.json(), list)

