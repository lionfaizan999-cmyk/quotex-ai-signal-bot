import asyncio
import json
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import List, Set

from fastapi import FastAPI, Depends, HTTPException, WebSocket, WebSocketDisconnect, Query
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import select, desc
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import init_db, get_db, AsyncSessionLocal
from app.models import SignalRecord, CalibrationMetric
from app.schemas import AssetInfo, CandleOut, SignalOut, SystemHealthOut, PerformanceSummaryOut, BacktestRequest, BacktestResultOut
from app.assets import ASSET_CATALOG, ASSETS_BY_SYMBOL, SUPPORTED_TIMEFRAMES
from app.market_data.base import MarketTick
from app.market_data.twelvedata import TwelveDataProvider
from app.engine.candles import MultiTimeframeCandleStore
from app.engine.indicators import compute_indicators
from app.engine.signal_generator import SignalLifecycleManager
from app.engine.scanner import BestSignalScanner
from app.engine.settlement import settle_expired_signals, detect_trading_session
from app.backtest.engine import run_walk_forward_backtest

logging.basicConfig(level=logging.INFO)

candle_store = MultiTimeframeCandleStore(max_bars=600)
signal_manager = SignalLifecycleManager()
market_provider = TwelveDataProvider()

active_watchlist: Set[str] = {"XAU/USD", "EUR/USD", "GBP/USD", "USD/JPY", "BTC/USD"}
active_timeframes: Set[str] = {"M1", "M2", "M3", "M5"}
min_confidence_threshold: float = settings.default_min_confidence


class ConnectionHub:
    def __init__(self) -> None:
        self.clients: Set[WebSocket] = set()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self.clients.add(ws)

    def disconnect(self, ws: WebSocket) -> None:
        self.clients.discard(ws)

    async def broadcast(self, payload: dict) -> None:
        msg = json.dumps(payload, default=str)
        for ws in list(self.clients):
            try:
                await ws.send_text(msg)
            except Exception:
                self.clients.discard(ws)


hub = ConnectionHub()


async def persist_signal(sig: SignalOut) -> None:
    async with AsyncSessionLocal() as db:
        existing = await db.get(SignalRecord, sig.id)
        if existing:
            existing.status = sig.status
            existing.confidence_score = sig.confidence_score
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
                    expires_at=sig.expires_at,
                    generated_at=sig.generated_at,
                    data_timestamp=sig.data_timestamp,
                    data_age_ms=sig.data_age_ms,
                    reasons=sig.reasons,
                    indicators_snapshot=sig.indicators_snapshot,
                    result="PENDING",
                    payout_ratio=settings.payout_ratio,
                    session_name=detect_trading_session(sig.generated_at),
                )
            )
        await db.commit()


async def process_incoming_tick(tick: MarketTick) -> None:
    updates = candle_store.ingest_tick(tick)
    emitted: List[SignalOut] = []
    for tf in list(active_timeframes):
        if tf not in updates:
            continue
        active_candle, did_close = updates[tf]
        ta = compute_indicators(candle_store.get_dataframe(tick.symbol, tf, include_developing=True))
        if not ta:
            continue
        sig = signal_manager.evaluate_tick(tick.symbol, tf, active_candle, did_close, ta, tick.timestamp_sec, min_confidence_threshold)
        if sig:
            emitted.append(sig)
            await persist_signal(sig)

    m1 = updates.get("M1")
    await hub.broadcast(
        {
            "type": "TICK_UPDATE",
            "symbol": tick.symbol,
            "price": tick.price,
            "latency_ms": market_provider.latency_ms,
            "candle_m1": {"time": m1[0].time, "open": m1[0].open, "high": m1[0].high, "low": m1[0].low, "close": m1[0].close} if m1 else None,
            "signals": [s.model_dump() for s in emitted],
        }
    )


async def bootstrap_symbol_history(symbol: str) -> None:
    bars = await market_provider.fetch_historical_1m(symbol, outputsize=500)
    if bars:
        candle_store.load_historical_1m(symbol, bars)


async def settlement_loop() -> None:
    while True:
        await asyncio.sleep(3.0)
        async with AsyncSessionLocal() as db:
            if await settle_expired_signals(db, candle_store) > 0:
                await hub.broadcast({"type": "SETTLEMENT_UPDATE"})


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    async with AsyncSessionLocal() as db:
        for r in (await db.execute(select(CalibrationMetric))).scalars().all():
            signal_manager.set_calibration(r.symbol, r.timeframe, r.is_calibrated, r.platt_a, r.platt_b)
    await asyncio.gather(*(bootstrap_symbol_history(s) for s in active_watchlist))
    await market_provider.start_stream(list(active_watchlist), process_incoming_tick)
    task = asyncio.create_task(settlement_loop())
    yield
    task.cancel()
    await market_provider.stop()


app = FastAPI(title="Quotex AI Ultra-Fast Signal Engine", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in settings.allowed_origins.split(",")],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health", response_model=SystemHealthOut)
async def get_health() -> SystemHealthOut:
    active = signal_manager.get_active_signals()
    md_status = "NO_API_KEY" if not settings.twelve_data_api_key else ("LIVE_WS" if market_provider.is_connected else "DISCONNECTED")
    return SystemHealthOut(
        backend_status="ONLINE",
        market_data_status=md_status,
        ws_connected=market_provider.is_connected,
        feed_latency_ms=market_provider.latency_ms,
        monitored_assets_count=len(active_watchlist),
        active_signals_count=len(active),
        up_opportunities_count=sum(1 for s in active if s.direction == "UP"),
        down_opportunities_count=sum(1 for s in active if s.direction == "DOWN"),
        server_time=datetime.now(timezone.utc),
        otc_feed_connected=bool(settings.authorized_otc_ws_url),
    )


@app.get("/api/assets", response_model=List[AssetInfo])
async def list_assets() -> List[AssetInfo]:
    return ASSET_CATALOG


@app.get("/api/watchlist")
async def get_watchlist():
    return {"symbols": sorted(active_watchlist), "timeframes": sorted(active_timeframes), "min_confidence": min_confidence_threshold}


@app.post("/api/watchlist/toggle")
async def toggle_watchlist_symbol(symbol: str = Query(...)):
    asset = ASSETS_BY_SYMBOL.get(symbol)
    if not asset:
        raise HTTPException(status_code=404, detail="Unsupported asset")
    if symbol in active_watchlist and len(active_watchlist) > 1:
        active_watchlist.remove(symbol)
    else:
        active_watchlist.add(symbol)
        await bootstrap_symbol_history(symbol)
    await market_provider.update_subscriptions(list(active_watchlist))
    return {"symbols": sorted(active_watchlist)}


@app.post("/api/settings")
async def update_runtime_settings(min_confidence: float = Query(default=80.0), timeframes: List[str] = Query(default=["M1", "M2", "M3", "M5"])):
    global min_confidence_threshold, active_timeframes
    min_confidence_threshold = min_confidence
    active_timeframes = {tf for tf in timeframes if tf in SUPPORTED_TIMEFRAMES} or {"M1"}
    return {"min_confidence": min_confidence_threshold, "timeframes": sorted(active_timeframes)}


@app.get("/api/candles/{symbol:path}", response_model=List[CandleOut])
async def get_candles(symbol: str, timeframe: str = Query(default="M1")):
    if not candle_store.get_candles(symbol, timeframe):
        await bootstrap_symbol_history(symbol)
    return [CandleOut(**c.__dict__) for c in candle_store.get_candles(symbol, timeframe)[-250:]]


@app.get("/api/signals/active", response_model=List[SignalOut])
async def get_active_signals():
    return BestSignalScanner.rank_signals(signal_manager.get_active_signals())


@app.get("/api/signals/history")
async def get_signal_history(limit: int = Query(default=50), db: AsyncSession = Depends(get_db)):
    return (await db.execute(select(SignalRecord).order_by(desc(SignalRecord.generated_at)).limit(limit))).scalars().all()


@app.get("/api/performance", response_model=PerformanceSummaryOut)
async def get_performance(db: AsyncSession = Depends(get_db)) -> PerformanceSummaryOut:
    rows = (await db.execute(select(SignalRecord).where(SignalRecord.result.in_(["WIN", "LOSS", "TIE"])))).scalars().all()
    wins = sum(1 for r in rows if r.result == "WIN")
    losses = sum(1 for r in rows if r.result == "LOSS")
    ties = sum(1 for r in rows if r.result == "TIE")
    decided = wins + losses
    return PerformanceSummaryOut(
        total_settled=len(rows),
        wins=wins,
        losses=losses,
        ties=ties,
        win_rate=round((wins / decided) * 100.0, 2) if decided else 0.0,
        net_profit_units=round(sum(r.net_pnl_units for r in rows), 2),
        payout_ratio=settings.payout_ratio,
        by_asset=[],
        by_timeframe=[],
        by_session=[],
    )


@app.post("/api/backtest", response_model=BacktestResultOut)
async def execute_backtest(req: BacktestRequest, db: AsyncSession = Depends(get_db)) -> BacktestResultOut:
    bars_1m = await market_provider.fetch_historical_1m(req.symbol, outputsize=min(req.bars * 5, 5000))
    if len(bars_1m) < 120:
        raise HTTPException(status_code=503, detail="Insufficient historical data")
    tmp = MultiTimeframeCandleStore(max_bars=5000)
    tmp.load_historical_1m(req.symbol, bars_1m)
    df = tmp.get_dataframe(req.symbol, req.timeframe, include_developing=False)
    res, (is_cal, a, b) = run_walk_forward_backtest(req.symbol, req.timeframe, df, req.min_confidence, req.payout_ratio, req.train_split)
    signal_manager.set_calibration(req.symbol, req.timeframe, is_cal, a, b)
    return res


@app.websocket("/ws/signals")
async def websocket_endpoint(websocket: WebSocket):
    await hub.connect(websocket)
    try:
        ranked = BestSignalScanner.rank_signals(signal_manager.get_active_signals())
        await websocket.send_text(json.dumps({"type": "INITIAL_SNAPSHOT", "signals": [s.model_dump() for s in ranked]}, default=str))
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        hub.disconnect(websocket)
