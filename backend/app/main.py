import asyncio
import json
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import List, Optional, Set

from fastapi import FastAPI, Depends, HTTPException, WebSocket, WebSocketDisconnect, Query
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import select, desc
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import init_db, get_db, AsyncSessionLocal
from app.models import SignalRecord, CalibrationMetric
from app.schemas import (
    AssetInfo,
    CandleOut,
    SignalOut,
    SignalDiagnosticOut,
    SystemHealthOut,
    PerformanceSummaryOut,
    BacktestRequest,
    BacktestResultOut,
)
from app.assets import ASSET_CATALOG, ASSETS_BY_SYMBOL, SUPPORTED_TIMEFRAMES
from app.market_data.base import MarketTick
from app.market_data.twelvedata import TwelveDataProvider, GOLD_ONLY_SYMBOLS
from app.engine.candles import MultiTimeframeCandleStore
from app.engine.indicators import compute_indicators
from app.engine.signal_generator import SignalLifecycleManager
from app.engine.scanner import BestSignalScanner
from app.engine.settlement import settle_expired_signals, detect_trading_session, ensure_utc
from app.backtest.engine import run_walk_forward_backtest

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

candle_store = MultiTimeframeCandleStore(max_bars=600)
signal_manager = SignalLifecycleManager()
market_provider = TwelveDataProvider()

active_watchlist: Set[str] = {"XAU/USD"}
active_timeframes: Set[str] = {"M1", "M2", "M3", "M5"}
min_confidence_threshold: float = settings.default_min_confidence


def _serialize_signal_record(r: SignalRecord) -> dict:
    return {
        "id": r.id,
        "symbol": r.symbol,
        "display_name": r.display_name,
        "category": r.category,
        "is_otc": r.is_otc,
        "timeframe": r.timeframe,
        "direction": r.direction,
        "status": r.status,
        "confidence_score": r.confidence_score,
        "score_type": r.score_type,
        "market_trend": r.market_trend,
        "entry_reference": r.entry_reference,
        "close_price": r.close_price,
        "expiry_seconds": r.expiry_seconds,
        "expires_at": ensure_utc(r.expires_at).isoformat(),
        "generated_at": ensure_utc(r.generated_at).isoformat(),
        "data_timestamp": ensure_utc(r.data_timestamp).isoformat(),
        "data_age_ms": r.data_age_ms,
        "reasons": r.reasons or [],
        "indicators_snapshot": r.indicators_snapshot or {},
        "result": r.result,
        "payout_ratio": r.payout_ratio,
        "net_pnl_units": r.net_pnl_units,
        "session_name": r.session_name,
    }


def _serialize_signal_out(sig: SignalOut) -> dict:
    data = sig.model_dump(mode="json")
    data["expires_at"] = ensure_utc(sig.expires_at).isoformat()
    data["generated_at"] = ensure_utc(sig.generated_at).isoformat()
    data["data_timestamp"] = ensure_utc(sig.data_timestamp).isoformat()
    return data


def _serialize_diagnostic(diag: SignalDiagnosticOut) -> dict:
    data = diag.model_dump(mode="json")
    data["updated_at"] = ensure_utc(diag.updated_at).isoformat()
    return data


def _refresh_bootstrap_diagnostics(symbol: str) -> None:
    now = datetime.now(timezone.utc)
    for tf in sorted(active_timeframes):
        df = candle_store.get_dataframe(symbol, tf, include_developing=True)
        bars_count = len(df)
        ta = compute_indicators(df)
        if not ta:
            signal_manager.record_diagnostic(
                symbol,
                tf,
                "NOT_ENOUGH_CANDLES",
                f"Need at least 55 candles to calculate indicators (currently have {bars_count}).",
                bars_count=bars_count,
                min_confidence=min_confidence_threshold,
                now=now,
            )
            continue
        score, _ = signal_manager._score_signal(symbol, tf, ta.raw_confluence_score)
        period_sec = SUPPORTED_TIMEFRAMES[tf]
        last_time = int(df["time"].iloc[-1])
        bar_ratio = min(1.0, max(0.0, now.timestamp() - last_time) / period_sec)
        code, reason = signal_manager._explain_no_signal(
            ta, score, min_confidence_threshold, bar_ratio, False, False
        )
        signal_manager.record_diagnostic(
            symbol,
            tf,
            code,
            reason,
            direction_bias=ta.direction_bias,
            score=score,
            min_confidence=min_confidence_threshold,
            market_trend=ta.market_structure,
            adx_14=ta.adx_14,
            rsi_14=ta.rsi_14,
            bars_count=bars_count,
            bar_progress_pct=int(round(bar_ratio * 100)),
            confirmations=ta.confirmations,
            now=now,
        )


class ConnectionHub:
    def __init__(self) -> None:
        self.clients: Set[WebSocket] = set()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self.clients.add(ws)

    def disconnect(self, ws: WebSocket) -> None:
        self.clients.discard(ws)

    async def send_json(self, ws: WebSocket, payload: dict) -> None:
        try:
            await asyncio.wait_for(ws.send_text(json.dumps(payload, default=str)), timeout=3.0)
        except Exception:
            self.clients.discard(ws)

    async def broadcast(self, payload: dict) -> None:
        if not self.clients:
            return
        msg = json.dumps(payload, default=str)

        async def _send(client: WebSocket) -> None:
            try:
                await asyncio.wait_for(client.send_text(msg), timeout=3.0)
            except Exception:
                self.clients.discard(client)

        await asyncio.gather(*(_send(ws) for ws in list(self.clients)), return_exceptions=True)


hub = ConnectionHub()


async def persist_signal(sig: SignalOut) -> None:
    try:
        async with AsyncSessionLocal() as db:
            existing = await db.get(SignalRecord, sig.id)
            if existing:
                existing.status = sig.status
                existing.confidence_score = sig.confidence_score
                existing.score_type = sig.score_type
                existing.market_trend = sig.market_trend
                existing.entry_reference = sig.entry_reference
                existing.expires_at = ensure_utc(sig.expires_at)
                existing.generated_at = ensure_utc(sig.generated_at)
                existing.data_timestamp = ensure_utc(sig.data_timestamp)
                existing.data_age_ms = sig.data_age_ms
                existing.reasons = sig.reasons
                existing.indicators_snapshot = sig.indicators_snapshot
                if sig.status == "INVALIDATED" and existing.result == "PENDING":
                    existing.result = "VOID"
                    existing.net_pnl_units = 0.0
            else:
                db.add(
                    SignalRecord(
                        id=sig.id,
                        symbol=sig.symbol,
                        display_name=sig.display_name,
                        category=sig.category,
                        is_otc=sig.is_otc,
                        timeframe=sig.timeframe,
                        direction=sig.direction,
                        status=sig.status,
                        confidence_score=sig.confidence_score,
                        score_type=sig.score_type,
                        market_trend=sig.market_trend,
                        entry_reference=sig.entry_reference,
                        expiry_seconds=sig.expiry_seconds,
                        expires_at=ensure_utc(sig.expires_at),
                        generated_at=ensure_utc(sig.generated_at),
                        data_timestamp=ensure_utc(sig.data_timestamp),
                        data_age_ms=sig.data_age_ms,
                        reasons=sig.reasons,
                        indicators_snapshot=sig.indicators_snapshot,
                        result="VOID" if sig.status == "INVALIDATED" else "PENDING",
                        payout_ratio=settings.payout_ratio,
                        session_name=detect_trading_session(ensure_utc(sig.generated_at)),
                    )
                )
            await db.commit()
    except Exception as exc:
        logger.exception("Failed to persist signal %s: %s", sig.id, exc)


async def process_incoming_tick(tick: MarketTick) -> None:
    updates = candle_store.ingest_tick(tick)
    emitted: List[SignalOut] = []
    for tf in list(active_timeframes):
        if tf not in updates:
            continue
        active_candle, did_close = updates[tf]
        df = candle_store.get_dataframe(tick.symbol, tf, include_developing=True)
        bars_count = len(df)
        ta = compute_indicators(df)
        if not ta:
            signal_manager.record_diagnostic(
                tick.symbol,
                tf,
                "NOT_ENOUGH_CANDLES",
                f"Need at least 55 candles to calculate indicators (currently have {bars_count}).",
                bars_count=bars_count,
                min_confidence=min_confidence_threshold,
            )
            continue
        closed_ta = None
        if did_close:
            closed_ta = compute_indicators(candle_store.get_dataframe(tick.symbol, tf, include_developing=False))
        sig = signal_manager.evaluate_tick(
            tick.symbol,
            tf,
            active_candle,
            did_close,
            ta,
            tick.timestamp_sec,
            min_confidence_threshold,
            closed_ta=closed_ta,
            bars_count=bars_count,
        )
        if sig:
            emitted.append(sig)
            await persist_signal(sig)

    m1 = updates.get("M1")
    diags = signal_manager.get_diagnostics(symbol=tick.symbol)
    await hub.broadcast(
        {
            "type": "TICK_UPDATE",
            "symbol": tick.symbol,
            "price": tick.price,
            "timestamp_sec": tick.timestamp_sec,
            "latency_ms": market_provider.latency_ms,
            "server_time": datetime.now(timezone.utc).isoformat(),
            "rate_limited": market_provider.is_rate_limited,
            "rate_limit_retry_after_seconds": market_provider.rate_limit_retry_after_seconds,
            "rate_limit_message": market_provider.rate_limit_message,
            "candle_m1": {
                "time": m1[0].time,
                "open": m1[0].open,
                "high": m1[0].high,
                "low": m1[0].low,
                "close": m1[0].close,
            }
            if m1
            else None,
            "signals": [_serialize_signal_out(s) for s in emitted],
            "diagnostics": [_serialize_diagnostic(d) for d in diags],
        }
    )


async def bootstrap_symbol_history(symbol: str) -> None:
    bars = await market_provider.fetch_historical_1m(symbol, outputsize=500)
    if bars:
        candle_store.load_historical_1m(symbol, bars)
        _refresh_bootstrap_diagnostics(symbol)


async def settlement_loop() -> None:
    tick_counter = 0
    while True:
        try:
            await asyncio.sleep(1.0)
            tick_counter += 1

            expired_live = signal_manager.expire_stale_signals()
            if expired_live:
                await hub.broadcast(
                    {
                        "type": "SIGNAL_EXPIRED",
                        "signals": [_serialize_signal_out(s) for s in expired_live],
                    }
                )

            if tick_counter % 3 == 0:
                async with AsyncSessionLocal() as db:
                    if await settle_expired_signals(db, candle_store) > 0:
                        await hub.broadcast({"type": "SETTLEMENT_UPDATE"})
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("Settlement loop error: %s", exc)
            await asyncio.sleep(2.0)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    async with AsyncSessionLocal() as db:
        for r in (await db.execute(select(CalibrationMetric))).scalars().all():
            signal_manager.set_calibration(r.symbol, r.timeframe, r.is_calibrated, r.platt_a, r.platt_b)
    await asyncio.gather(*(bootstrap_symbol_history(s) for s in active_watchlist))
    await market_provider.start_stream(list(active_watchlist), process_incoming_tick)
    task = asyncio.create_task(settlement_loop())
    try:
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await market_provider.stop()


raw_origins = [o.strip() for o in settings.allowed_origins.split(",") if o.strip()]
allowed_origins = list(
    dict.fromkeys(
        [
            *raw_origins,
            "https://quotex-ai-signal-bot-1-a4hm.onrender.com",
            "https://quotex-ai-signal-bot.vercel.app",
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "http://localhost:3000",
            "http://127.0.0.1:3000",
        ]
    )
)

app = FastAPI(title="Quotex AI Ultra-Fast Signal Engine", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_origin_regex=r"https://.*\.(vercel\.app|onrender\.com)$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health", response_model=SystemHealthOut)
async def get_health() -> SystemHealthOut:
    active = signal_manager.get_active_signals()
    if not settings.twelve_data_api_key:
        md_status = "NO_API_KEY"
    elif market_provider.ws_connected:
        md_status = "LIVE_WS"
    elif market_provider.rest_polling_active:
        md_status = "REST_POLLING"
    else:
        md_status = "DISCONNECTED"
    return SystemHealthOut(
        backend_status="ONLINE" if md_status in ("LIVE_WS", "REST_POLLING") or not market_provider.market_open else "DEGRADED",
        market_data_status=md_status,
        ws_connected=market_provider.ws_connected,
        feed_latency_ms=market_provider.latency_ms,
        monitored_assets_count=len(active_watchlist),
        active_signals_count=len(active),
        up_opportunities_count=sum(1 for s in active if s.direction == "UP"),
        down_opportunities_count=sum(1 for s in active if s.direction == "DOWN"),
        server_time=datetime.now(timezone.utc),
        otc_feed_connected=bool(settings.authorized_otc_ws_url),
        market_open=market_provider.market_open,
        last_tick_at=market_provider.last_tick_at,
        last_error=market_provider.last_error,
        rate_limited=market_provider.is_rate_limited,
        rate_limit_retry_after_seconds=market_provider.rate_limit_retry_after_seconds,
        rate_limit_message=market_provider.rate_limit_message,
    )


@app.get("/api/assets", response_model=List[AssetInfo])
async def list_assets() -> List[AssetInfo]:
    return ASSET_CATALOG


@app.get("/api/watchlist")
async def get_watchlist():
    return {
        "symbols": sorted(active_watchlist),
        "timeframes": sorted(active_timeframes),
        "min_confidence": min_confidence_threshold,
    }


@app.post("/api/watchlist/toggle")
async def toggle_watchlist_symbol(symbol: str = Query(...)):
    asset = ASSETS_BY_SYMBOL.get(symbol)
    if not asset:
        raise HTTPException(status_code=404, detail="Unsupported asset")
    if symbol not in GOLD_ONLY_SYMBOLS:
        raise HTTPException(status_code=400, detail="Live engine is currently configured for XAU/USD (Gold) only")
    if symbol in active_watchlist and len(active_watchlist) > 1:
        active_watchlist.remove(symbol)
    else:
        active_watchlist.add(symbol)
        await bootstrap_symbol_history(symbol)
    await market_provider.update_subscriptions(list(active_watchlist))
    return {"symbols": sorted(active_watchlist)}


@app.post("/api/settings")
async def update_runtime_settings(
    min_confidence: float = Query(default=80.0, ge=50.0, le=99.0),
    timeframes: List[str] = Query(default=["M1", "M2", "M3", "M5"]),
):
    global min_confidence_threshold, active_timeframes
    min_confidence_threshold = min_confidence
    active_timeframes = {tf.upper() for tf in timeframes if tf.upper() in SUPPORTED_TIMEFRAMES} or {"M1"}
    payload = {"min_confidence": min_confidence_threshold, "timeframes": sorted(active_timeframes)}
    await hub.broadcast({"type": "SETTINGS_UPDATE", **payload})
    return payload


@app.get("/api/candles/{symbol:path}", response_model=List[CandleOut])
async def get_candles(symbol: str, timeframe: str = Query(default="M1")):
    tf = timeframe.strip().upper()
    if tf not in SUPPORTED_TIMEFRAMES:
        raise HTTPException(status_code=400, detail=f"Unsupported timeframe: {timeframe}")
    if symbol not in ASSETS_BY_SYMBOL:
        raise HTTPException(status_code=404, detail=f"Unsupported asset: {symbol}")
    if not candle_store.get_candles(symbol, tf):
        await bootstrap_symbol_history(symbol)
    return [CandleOut(**c.__dict__) for c in candle_store.get_candles(symbol, tf)[-250:]]


@app.get("/api/signals/active", response_model=List[SignalOut])
async def get_active_signals(
    symbol: Optional[str] = Query(default=None),
    timeframe: Optional[str] = Query(default=None),
):
    rows = BestSignalScanner.rank_signals(signal_manager.get_active_signals())
    if symbol:
        sym = symbol.strip().upper()
        rows = [s for s in rows if s.symbol.upper() == sym]
    if timeframe and timeframe.strip().upper() != "ALL":
        tf = timeframe.strip().upper()
        rows = [s for s in rows if s.timeframe.upper() == tf]
    return rows


@app.get("/api/signals/diagnostics", response_model=List[SignalDiagnosticOut])
async def get_signal_diagnostics(
    symbol: Optional[str] = Query(default="XAU/USD"),
    timeframe: Optional[str] = Query(default=None),
):
    return signal_manager.get_diagnostics(symbol=symbol, timeframe=timeframe)


@app.get("/api/signals/history")
async def get_signal_history(limit: int = Query(default=50, ge=1, le=500), db: AsyncSession = Depends(get_db)):
    rows = (
        await db.execute(select(SignalRecord).order_by(desc(SignalRecord.generated_at)).limit(limit))
    ).scalars().all()
    return [_serialize_signal_record(r) for r in rows]


def _group_performance(rows: List[SignalRecord], key_fn) -> List[dict]:
    buckets: dict = {}
    for r in rows:
        k = key_fn(r)
        b = buckets.setdefault(k, {"key": k, "total": 0, "wins": 0, "losses": 0, "ties": 0, "net_profit_units": 0.0})
        b["total"] += 1
        if r.result == "WIN":
            b["wins"] += 1
        elif r.result == "LOSS":
            b["losses"] += 1
        elif r.result == "TIE":
            b["ties"] += 1
        b["net_profit_units"] += float(r.net_pnl_units or 0.0)
    result = []
    for b in buckets.values():
        decided = b["wins"] + b["losses"]
        b["win_rate"] = round((b["wins"] / decided * 100.0) if decided > 0 else 0.0, 2)
        b["net_profit_units"] = round(b["net_profit_units"], 2)
        result.append(b)
    return sorted(result, key=lambda x: x["total"], reverse=True)


@app.get("/api/performance", response_model=PerformanceSummaryOut)
async def get_performance(db: AsyncSession = Depends(get_db)) -> PerformanceSummaryOut:
    rows = (
        await db.execute(select(SignalRecord).where(SignalRecord.result.in_(["WIN", "LOSS", "TIE"])))
    ).scalars().all()
    wins = sum(1 for r in rows if r.result == "WIN")
    losses = sum(1 for r in rows if r.result == "LOSS")
    ties = sum(1 for r in rows if r.result == "TIE")
    total = len(rows)
    decided = wins + losses
    win_rate = (wins / decided * 100.0) if decided > 0 else 0.0
    net_profit = sum(float(r.net_pnl_units or 0.0) for r in rows)
    return PerformanceSummaryOut(
        total_settled=total,
        wins=wins,
        losses=losses,
        ties=ties,
        win_rate=round(win_rate, 2),
        net_profit_units=round(net_profit, 2),
        payout_ratio=settings.payout_ratio,
        by_asset=_group_performance(rows, lambda r: r.symbol),
        by_timeframe=_group_performance(rows, lambda r: r.timeframe),
        by_session=_group_performance(rows, lambda r: r.session_name or "GLOBAL"),
    )


@app.post("/api/backtest", response_model=BacktestResultOut)
async def run_backtest(req: BacktestRequest, db: AsyncSession = Depends(get_db)) -> BacktestResultOut:
    symbol = req.symbol.strip().upper()
    tf = req.timeframe.strip().upper()
    if symbol not in ASSETS_BY_SYMBOL:
        raise HTTPException(status_code=404, detail=f"Unsupported asset: {symbol}")
    if tf not in SUPPORTED_TIMEFRAMES:
        raise HTTPException(status_code=400, detail=f"Unsupported timeframe: {tf}")
    if not candle_store.get_candles(symbol, tf):
        await bootstrap_symbol_history(symbol)
    df = candle_store.get_dataframe(symbol, tf, include_developing=False)
    if df.empty:
        raise HTTPException(status_code=400, detail="No historical candles available for backtest")
    result, (is_cal, platt_a, platt_b) = run_walk_forward_backtest(
        symbol=symbol,
        timeframe=tf,
        df=df.tail(req.bars).reset_index(drop=True),
        min_confidence=req.min_confidence,
        payout_ratio=req.payout_ratio,
        train_split=req.train_split,
    )
    signal_manager.set_calibration(symbol, tf, is_cal, platt_a, platt_b)
    existing = (
        await db.execute(
            select(CalibrationMetric).where(
                CalibrationMetric.symbol == symbol,
                CalibrationMetric.timeframe == tf,
            )
        )
    ).scalars().first()
    if existing:
        existing.sample_size = result.out_of_sample_signals
        existing.out_of_sample_win_rate = result.out_of_sample_win_rate
        existing.expected_value_per_trade = result.expected_value_per_trade
        existing.platt_a = platt_a
        existing.platt_b = platt_b
        existing.is_calibrated = is_cal
        existing.updated_at = datetime.now(timezone.utc)
    else:
        db.add(
            CalibrationMetric(
                symbol=symbol,
                timeframe=tf,
                sample_size=result.out_of_sample_signals,
                out_of_sample_win_rate=result.out_of_sample_win_rate,
                expected_value_per_trade=result.expected_value_per_trade,
                platt_a=platt_a,
                platt_b=platt_b,
                is_calibrated=is_cal,
                updated_at=datetime.now(timezone.utc),
            )
        )
    await db.commit()
    return result


@app.websocket("/ws/signals")
async def ws_signals(ws: WebSocket) -> None:
    await hub.connect(ws)
    try:
        latest_tick = candle_store.get_latest_tick("XAU/USD")
        m1_candles = candle_store.get_candles("XAU/USD", "M1", include_developing=True)
        last_price = latest_tick.price if latest_tick else (m1_candles[-1].close if m1_candles else None)
        active = BestSignalScanner.rank_signals(signal_manager.get_active_signals())
        diags = signal_manager.get_diagnostics(symbol="XAU/USD")
        await hub.send_json(
            ws,
            {
                "type": "SNAPSHOT",
                "symbol": "XAU/USD",
                "price": last_price,
                "latency_ms": market_provider.latency_ms,
                "server_time": datetime.now(timezone.utc).isoformat(),
                "rate_limited": market_provider.is_rate_limited,
                "rate_limit_retry_after_seconds": market_provider.rate_limit_retry_after_seconds,
                "rate_limit_message": market_provider.rate_limit_message,
                "signals": [_serialize_signal_out(s) for s in active],
                "diagnostics": [_serialize_diagnostic(d) for d in diags],
            },
        )
        while True:
            msg = await ws.receive_text()
            if msg == "ping":
                await hub.send_json(ws, {"type": "PONG", "server_time": datetime.now(timezone.utc).isoformat()})
    except WebSocketDisconnect:
        hub.disconnect(ws)
    except Exception:
        hub.disconnect(ws)
