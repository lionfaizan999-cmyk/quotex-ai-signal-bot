import asyncio
import json
import logging
import time
from datetime import datetime, timezone
from typing import List, Set, Optional
import httpx
import websockets

from app.config import settings
from app.assets import ASSETS_BY_SYMBOL
from app.market_data.base import MarketDataProvider, MarketTick, HistoricalBar, TickCallback

logger = logging.getLogger(__name__)


class TwelveDataProvider(MarketDataProvider):
    REST_BASE = "https://api.twelvedata.com"
    WS_URL = "wss://ws.twelvedata.com/v1/quotes/price"

    def __init__(self) -> None:
        self._api_key = settings.twelve_data_api_key
        self._subscribed: Set[str] = set()
        self._on_tick: Optional[TickCallback] = None
        self._ws = None
        self._ws_connected = False
        self._running = False
        self._latency_ms = 0
        self._ws_task: Optional[asyncio.Task] = None
        self._poll_task: Optional[asyncio.Task] = None
        self._ws_failed_symbols: Set[str] = set()
        self._http = httpx.AsyncClient(timeout=12.0)

    @property
    def is_connected(self) -> bool:
        return self._ws_connected or (bool(self._api_key) and len(self._subscribed) > 0)

    @property
    def latency_ms(self) -> int:
        return self._latency_ms

    def _filter_valid_spot_symbols(self, symbols: List[str]) -> List[str]:
        return [
            s for s in symbols
            if (a := ASSETS_BY_SYMBOL.get(s)) and not a.is_otc and a.twelve_data_symbol
        ]

    async def fetch_historical_1m(self, symbol: str, outputsize: int = 500) -> List[HistoricalBar]:
        asset = ASSETS_BY_SYMBOL.get(symbol)
        if not asset or asset.is_otc or not asset.twelve_data_symbol or not self._api_key:
            return []

        params = {
            "symbol": asset.twelve_data_symbol,
            "interval": "1min",
            "outputsize": min(outputsize, 5000),
            "timezone": "UTC",
            "order": "ASC",
            "apikey": self._api_key,
        }

        backoff = 1.0
        for _ in range(4):
            try:
                t0 = time.perf_counter()
                resp = await self._http.get(f"{self.REST_BASE}/time_series", params=params)
                self._latency_ms = int((time.perf_counter() - t0) * 1000)
                data = resp.json()
                if data.get("status") == "error":
                    if data.get("code") == 429:
                        await asyncio.sleep(backoff)
                        backoff *= 2
                        continue
                    return []
                bars: List[HistoricalBar] = []
                for row in data.get("values", []):
                    dt = datetime.strptime(row["datetime"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
                    o, h, l, c = float(row["open"]), float(row["high"]), float(row["low"]), float(row["close"])
                    if min(o, h, l, c) <= 0 or h < l:
                        continue
                    bars.append(
                        HistoricalBar(
                            symbol=symbol,
                            timestamp_sec=int(dt.timestamp()),
                            open=o,
                            high=h,
                            low=l,
                            close=c,
                            volume=float(row.get("volume", 0) or 0),
                        )
                    )
                return bars
            except Exception:
                await asyncio.sleep(backoff)
                backoff *= 2
        return []

    async def start_stream(self, symbols: List[str], on_tick: TickCallback) -> None:
        self._on_tick = on_tick
        self._subscribed = set(self._filter_valid_spot_symbols(symbols))
        self._running = True
        if not self._api_key:
            return
        self._ws_task = asyncio.create_task(self._ws_loop())
        self._poll_task = asyncio.create_task(self._fallback_rest_poller())

    async def update_subscriptions(self, symbols: List[str]) -> None:
        new_set = set(self._filter_valid_spot_symbols(symbols))
        added = new_set - self._subscribed
        removed = self._subscribed - new_set
        self._subscribed = new_set
        if self._ws and self._ws_connected:
            try:
                if removed:
                    await self._ws.send(json.dumps({"action": "unsubscribe", "params": {"symbols": ",".join(removed)}}))
                if added:
                    await self._ws.send(json.dumps({"action": "subscribe", "params": {"symbols": ",".join(added)}}))
            except Exception:
                pass

    async def _ws_loop(self) -> None:
        backoff = 1.0
        while self._running:
            if not self._subscribed:
                await asyncio.sleep(1.0)
                continue
            try:
                async with websockets.connect(f"{self.WS_URL}?apikey={self._api_key}", ping_interval=15) as ws:
                    self._ws = ws
                    self._ws_connected = True
                    backoff = 1.0
                    self._ws_failed_symbols.clear()
                    await ws.send(json.dumps({"action": "subscribe", "params": {"symbols": ",".join(self._subscribed)}}))
                    async for raw_msg in ws:
                        await self._handle_ws_message(raw_msg)
            except Exception:
                self._ws_connected = False
                self._ws = None
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30.0)

    async def _handle_ws_message(self, raw_msg: str) -> None:
        msg = json.loads(raw_msg)
        event = msg.get("event")
        if event == "subscribe-status":
            for item in msg.get("fails") or []:
                if sym := item.get("symbol"):
                    self._ws_failed_symbols.add(sym)
            return
        if event == "price":
            sym = msg.get("symbol")
            price = float(msg.get("price", 0))
            ts = float(msg.get("timestamp", time.time()))
            now = time.time()
            if price <= 0 or not sym or (now - ts) > settings.max_tick_staleness_seconds:
                return
            self._latency_ms = max(1, int((now - ts) * 1000))
            if self._on_tick:
                await self._on_tick(MarketTick(symbol=sym, price=price, timestamp_sec=ts, source="twelvedata_ws"))

    async def _fallback_rest_poller(self) -> None:
        while self._running:
            await asyncio.sleep(8.0)
            if not self._api_key or not self._subscribed:
                continue
            if self._ws_connected and not self._ws_failed_symbols:
                continue
            targets = list(self._ws_failed_symbols) if self._ws_connected else list(self._subscribed)
            if not targets:
                continue
            try:
                resp = await self._http.get(
                    f"{self.REST_BASE}/price",
                    params={"symbol": ",".join(targets), "apikey": self._api_key},
                )
                payload = resp.json()
                now = time.time()
                if len(targets) == 1 and "price" in payload:
                    payload = {targets[0]: payload}
                for sym, obj in payload.items():
                    if isinstance(obj, dict) and "price" in obj and self._on_tick:
                        await self._on_tick(MarketTick(symbol=sym, price=float(obj["price"]), timestamp_sec=now, source="twelvedata_rest"))
            except Exception:
                pass

    async def stop(self) -> None:
        self._running = False
        for t in (self._ws_task, self._poll_task):
            if t:
                t.cancel()
        if self._ws:
            await self._ws.close()
        await self._http.aclose()
