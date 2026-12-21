import asyncio
import json
import logging
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional, Set, Tuple
import httpx
import websockets

from app.config import settings
from app.assets import ASSETS_BY_SYMBOL
from app.market_data.base import MarketDataProvider, MarketTick, HistoricalBar, TickCallback

logger = logging.getLogger(__name__)

GOLD_ONLY_SYMBOLS: Set[str] = {"XAU/USD"}


def _is_gold_market_open(now_utc: Optional[datetime] = None) -> bool:
    dt = now_utc or datetime.now(timezone.utc)
    weekday = dt.weekday()  # Mon=0 ... Fri=4, Sat=5, Sun=6
    hour = dt.hour

    if weekday == 5:
        return False
    if weekday == 4 and hour >= 22:
        return False
    if weekday == 6 and hour < 21:
        return False
    return True


class TwelveDataProvider(MarketDataProvider):
    REST_BASE = "https://api.twelvedata.com"
    WS_URL = "wss://ws.twelvedata.com/v1/quotes/price"

    def __init__(self) -> None:
        self._api_key = (settings.twelve_data_api_key or "").strip()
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

        # Cooldowns & caches (prevents 429/401 storms)
        self._td_disabled_until: float = 0.0
        self._hist_cache: Dict[str, Tuple[float, List[HistoricalBar]]] = {}
        self._price_cache: Dict[str, Tuple[float, float]] = {}
        self._hist_locks: Dict[str, asyncio.Lock] = {}
        self._last_closed_log_at: float = 0.0
        self._last_ws_tick_at: float = 0.0
        self._last_rest_tick_at: float = 0.0
        self._last_tick_at: float = 0.0
        self._last_error: Optional[str] = None
        self._last_stale_log_at: float = 0.0
        self._last_rest_poll_at: float = 0.0
        self._rate_limited_until: float = 0.0
        self._rate_limit_message: Optional[str] = None

    @property
    def is_rate_limited(self) -> bool:
        return time.monotonic() < self._rate_limited_until

    @property
    def rate_limit_retry_after_seconds(self) -> int:
        rem = self._rate_limited_until - time.monotonic()
        return max(0, int(round(rem))) if rem > 0 else 0

    @property
    def rate_limit_message(self) -> Optional[str]:
        return self._rate_limit_message if self.is_rate_limited else None

    @property
    def market_open(self) -> bool:
        return _is_gold_market_open()

    @property
    def ws_connected(self) -> bool:
        return self._ws_connected

    @property
    def rest_polling_active(self) -> bool:
        if not self._api_key or not self._subscribed or not _is_gold_market_open():
            return False
        if time.monotonic() < self._td_disabled_until:
            return False
        return (time.time() - self._last_rest_tick_at) <= max(90.0, settings.rest_poll_interval_seconds * 3.0)

    @property
    def last_tick_at(self) -> Optional[datetime]:
        if self._last_tick_at <= 0:
            return None
        return datetime.fromtimestamp(self._last_tick_at, tz=timezone.utc)

    @property
    def last_error(self) -> Optional[str]:
        return self._last_error

    @property
    def is_connected(self) -> bool:
        return self._ws_connected or self.rest_polling_active

    @property
    def latency_ms(self) -> int:
        return self._latency_ms

    def _filter_valid_spot_symbols(self, symbols: List[str]) -> List[str]:
        return [
            s for s in symbols
            if s in GOLD_ONLY_SYMBOLS
            and (a := ASSETS_BY_SYMBOL.get(s))
            and not a.is_otc
            and a.twelve_data_symbol
        ]

    def _td_blocked(self) -> bool:
        if not self._api_key:
            return True
        if not _is_gold_market_open():
            now = time.monotonic()
            if now - self._last_closed_log_at >= 300.0:
                self._last_closed_log_at = now
                logger.info("Gold market closed (weekend UTC window); skipping TwelveData API calls")
            return True
        return time.monotonic() < self._td_disabled_until

    def _trip_td(self, seconds: float, reason: str, is_rate_limit: bool = False, api_message: Optional[str] = None) -> None:
        self._last_error = reason
        until = time.monotonic() + seconds
        if is_rate_limit:
            self._rate_limited_until = max(self._rate_limited_until, until)
            detail = f" — {api_message}" if api_message else ""
            self._rate_limit_message = f"Twelve Data API limit reached (429){detail}"
        if until > self._td_disabled_until:
            self._td_disabled_until = until
            logger.warning("TwelveData muted for %.0fs (%s)", seconds, reason)

    def _clear_rate_limit(self) -> None:
        if self._rate_limited_until > 0 and time.monotonic() >= self._rate_limited_until:
            self._rate_limited_until = 0.0
            self._rate_limit_message = None

    def _lock_for(self, key: str) -> asyncio.Lock:
        lock = self._hist_locks.get(key)
        if not lock:
            lock = asyncio.Lock()
            self._hist_locks[key] = lock
        return lock

    async def fetch_historical_1m(self, symbol: str, outputsize: int = 500) -> List[HistoricalBar]:
        if symbol not in GOLD_ONLY_SYMBOLS:
            return []

        asset = ASSETS_BY_SYMBOL.get(symbol)
        if not asset or asset.is_otc or not asset.twelve_data_symbol:
            return []

        limit = min(max(outputsize, 50), 500)
        cache_ttl = 300.0
        cached = self._hist_cache.get(symbol)
        if cached and (time.monotonic() - cached[0]) <= cache_ttl:
            return cached[1]

        async with self._lock_for(symbol):
            cached = self._hist_cache.get(symbol)
            if cached and (time.monotonic() - cached[0]) <= cache_ttl:
                return cached[1]

            if self._td_blocked():
                return cached[1] if cached else []

            params = {
                "symbol": asset.twelve_data_symbol,
                "interval": "1min",
                "outputsize": limit,
                "timezone": "UTC",
                "order": "ASC",
                "apikey": self._api_key,
            }

            try:
                t0 = time.perf_counter()
                resp = await self._http.get(f"{self.REST_BASE}/time_series", params=params)
                self._latency_ms = int((time.perf_counter() - t0) * 1000)

                if resp.status_code == 401:
                    self._trip_td(1800.0, "HTTP 401 Unauthorized")
                    return cached[1] if cached else []
                if resp.status_code == 429:
                    api_msg = None
                    try:
                        api_msg = resp.json().get("message")
                    except Exception:
                        pass
                    self._trip_td(300.0, "HTTP 429 Rate Limit", is_rate_limit=True, api_message=api_msg)
                    return cached[1] if cached else []

                data = resp.json()
                if isinstance(data, dict) and data.get("status") == "error":
                    code = data.get("code")
                    api_msg = data.get("message")
                    if code == 401:
                        self._trip_td(1800.0, f"API 401 Unauthorized: {api_msg or 'Invalid key'}")
                    elif code == 429:
                        self._trip_td(300.0, "API 429 Rate Limit", is_rate_limit=True, api_message=api_msg)
                    else:
                        self._last_error = str(api_msg or "Twelve Data API error")
                    return cached[1] if cached else []

                bars: List[HistoricalBar] = []
                for row in data.get("values", []):
                    dt_str = str(row["datetime"]).strip().replace("T", " ")
                    try:
                        dt = datetime.strptime(dt_str, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
                    except ValueError:
                        try:
                            dt = datetime.strptime(dt_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
                        except ValueError:
                            continue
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
                if bars:
                    bars.sort(key=lambda b: b.timestamp_sec)
                    self._last_error = None
                    self._clear_rate_limit()
                    self._hist_cache[symbol] = (time.monotonic(), bars)
                    return bars
            except Exception as exc:
                self._last_error = f"History fetch failed: {exc}"
                logger.warning("TwelveData history failed for %s: %s", symbol, exc)

            return cached[1] if cached else []

    async def start_stream(self, symbols: List[str], on_tick: TickCallback) -> None:
        self._on_tick = on_tick
        self._subscribed = set(self._filter_valid_spot_symbols(symbols))
        self._running = True
        if not self._api_key or not self._subscribed:
            return
        self._ws_task = asyncio.create_task(self._ws_loop())
        self._poll_task = asyncio.create_task(self._fallback_rest_poller())

    async def update_subscriptions(self, symbols: List[str]) -> None:
        new_set = set(self._filter_valid_spot_symbols(symbols))
        added = new_set - self._subscribed
        removed = self._subscribed - new_set
        self._subscribed = new_set
        if self._ws and self._ws_connected and not self._td_blocked():
            try:
                if removed:
                    await self._ws.send(json.dumps({"action": "unsubscribe", "params": {"symbols": ",".join(removed)}}))
                if added:
                    await self._ws.send(json.dumps({"action": "subscribe", "params": {"symbols": ",".join(added)}}))
            except Exception:
                pass

    async def _ws_loop(self) -> None:
        backoff = 5.0
        while self._running:
            if not self._subscribed or self._td_blocked():
                if self._ws and self._ws_connected:
                    try:
                        await self._ws.close()
                    except Exception:
                        pass
                    self._ws = None
                    self._ws_connected = False
                await asyncio.sleep(30.0)
                continue
            try:
                async with websockets.connect(f"{self.WS_URL}?apikey={self._api_key}", ping_interval=15) as ws:
                    self._ws = ws
                    self._ws_connected = True
                    backoff = 5.0
                    self._ws_failed_symbols.clear()
                    await ws.send(json.dumps({"action": "subscribe", "params": {"symbols": ",".join(self._subscribed)}}))
                    async for raw_msg in ws:
                        if not _is_gold_market_open():
                            break
                        await self._handle_ws_message(raw_msg)
            except asyncio.CancelledError:
                self._ws_connected = False
                self._ws = None
                raise
            except Exception as exc:
                self._ws_connected = False
                self._ws = None
                self._last_error = f"WS disconnected: {exc}"
                logger.warning("TwelveData WS error: %s (reconnecting in %.0fs)", exc, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60.0)

    async def _handle_ws_message(self, raw_msg: str) -> None:
        try:
            msg = json.loads(raw_msg)
        except Exception:
            return
        if not isinstance(msg, dict):
            return

        if msg.get("status") == "error":
            code = msg.get("code")
            err_msg = msg.get("message", "Unknown WS error")
            if code == 401:
                self._trip_td(1800.0, f"WS 401 Unauthorized: {err_msg}")
            elif code == 429:
                self._trip_td(300.0, f"WS 429 Rate Limit: {err_msg}", is_rate_limit=True, api_message=str(err_msg))
            else:
                self._last_error = str(err_msg)
                logger.warning("TwelveData WS error payload: %s", err_msg)
            return

        event = msg.get("event")
        if event == "subscribe-status":
            if msg.get("status") == "error":
                self._last_error = str(msg.get("message", "WS subscribe error"))
                logger.warning("TwelveData WS subscribe error: %s", msg)
            for item in msg.get("fails") or []:
                if sym := item.get("symbol"):
                    self._ws_failed_symbols.add(sym)
                    logger.warning("TwelveData WS failed to subscribe symbol %s", sym)
            return
        if event == "price":
            sym = msg.get("symbol")
            if sym not in GOLD_ONLY_SYMBOLS:
                return
            try:
                price = float(msg.get("price", 0))
                raw_ts = float(msg.get("timestamp", time.time()))
                ts = raw_ts / 1000.0 if raw_ts > 1e12 else raw_ts
            except (TypeError, ValueError):
                return
            now = time.time()
            age = now - ts
            if price <= 0:
                return
            if age > settings.max_tick_staleness_seconds:
                if (time.monotonic() - self._last_stale_log_at) >= 60.0:
                    self._last_stale_log_at = time.monotonic()
                    logger.warning("Dropped stale WS tick for %s (age=%.1fs)", sym, age)
                return
            self._latency_ms = max(1, int(abs(age) * 1000))
            self._last_ws_tick_at = now
            self._last_tick_at = now
            self._last_error = None
            self._clear_rate_limit()
            self._price_cache[sym] = (time.monotonic(), price)
            if self._on_tick:
                try:
                    await self._on_tick(MarketTick(symbol=sym, price=price, timestamp_sec=ts, source="twelvedata_ws"))
                except Exception as exc:
                    logger.exception("Tick callback failed for %s: %s", sym, exc)

    async def _fallback_rest_poller(self) -> None:
        # Short grace period so WS can connect first without spending REST credits
        await asyncio.sleep(3.0)
        while self._running:
            try:
                if self._td_blocked() or not self._subscribed:
                    await asyncio.sleep(5.0)
                    continue

                now = time.time()
                sec_in_min = int(now) % 60
                ws_stale = (not self._ws_connected) or ((now - self._last_ws_tick_at) > 25.0)
                candle_boundary_due = ws_stale and (1 <= sec_in_min <= 4) and (now - self._last_rest_poll_at) >= 5.0
                interval_due = (now - self._last_rest_poll_at) >= max(10, settings.rest_poll_interval_seconds)

                if self._ws_connected and not self._ws_failed_symbols and not ws_stale:
                    await asyncio.sleep(2.0)
                    continue

                if not (candle_boundary_due or interval_due):
                    await asyncio.sleep(1.0)
                    continue

                targets = [
                    s
                    for s in (
                        list(self._ws_failed_symbols)
                        if (self._ws_connected and not ws_stale)
                        else list(self._subscribed)
                    )
                    if s in GOLD_ONLY_SYMBOLS
                ]
                if not targets:
                    await asyncio.sleep(2.0)
                    continue

                self._last_rest_poll_at = now
                t0 = time.perf_counter()
                resp = await self._http.get(
                    f"{self.REST_BASE}/price",
                    params={"symbol": ",".join(targets), "apikey": self._api_key},
                )
                req_ms = int((time.perf_counter() - t0) * 1000)

                if resp.status_code == 401:
                    self._trip_td(1800.0, "HTTP 401 Unauthorized")
                    continue
                if resp.status_code == 429:
                    api_msg = None
                    try:
                        api_msg = resp.json().get("message")
                    except Exception:
                        pass
                    self._trip_td(300.0, "HTTP 429 Rate Limit", is_rate_limit=True, api_message=api_msg)
                    continue

                payload = resp.json()
                if isinstance(payload, dict) and payload.get("status") == "error":
                    code = payload.get("code")
                    api_msg = payload.get("message")
                    if code == 401:
                        self._trip_td(1800.0, f"API 401 Unauthorized: {api_msg or 'Invalid key'}")
                    elif code == 429:
                        self._trip_td(300.0, "API 429 Rate Limit", is_rate_limit=True, api_message=api_msg)
                    else:
                        self._last_error = str(api_msg or "REST price error")
                    continue

                tick_now = time.time()
                if len(targets) == 1 and isinstance(payload, dict) and "price" in payload:
                    payload = {targets[0]: payload}
                for sym, obj in payload.items():
                    if sym in GOLD_ONLY_SYMBOLS and isinstance(obj, dict) and "price" in obj and self._on_tick:
                        price = float(obj["price"])
                        if price <= 0:
                            continue
                        self._latency_ms = max(1, req_ms)
                        self._last_rest_tick_at = tick_now
                        self._last_tick_at = tick_now
                        self._last_error = None
                        self._clear_rate_limit()
                        self._price_cache[sym] = (time.monotonic(), price)
                        try:
                            await self._on_tick(MarketTick(symbol=sym, price=price, timestamp_sec=tick_now, source="twelvedata_rest"))
                        except Exception as exc:
                            logger.exception("REST tick callback failed for %s: %s", sym, exc)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._last_error = f"REST poll error: {exc}"
                logger.warning("TwelveData REST poll error: %s", exc)
                await asyncio.sleep(5.0)

    async def stop(self) -> None:
        self._running = False
        tasks = [t for t in (self._ws_task, self._poll_task) if t]
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if self._ws:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None
        self._ws_connected = False
        await self._http.aclose()