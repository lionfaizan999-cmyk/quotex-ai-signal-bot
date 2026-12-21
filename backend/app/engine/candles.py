from collections import deque
from dataclasses import dataclass
from typing import Dict, List, Deque, Optional, Tuple
import pandas as pd
from app.assets import SUPPORTED_TIMEFRAMES
from app.market_data.base import HistoricalBar, MarketTick


@dataclass
class Candle:
    time: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    tick_count: int
    is_closed: bool


class MultiTimeframeCandleStore:
    def __init__(self, max_bars: int = 600) -> None:
        self.max_bars = max_bars
        self._candles: Dict[str, Dict[str, Deque[Candle]]] = {}
        self._last_tick: Dict[str, MarketTick] = {}

    def _ensure_bucket(self, symbol: str, tf: str) -> Deque[Candle]:
        self._candles.setdefault(symbol, {})
        if tf not in self._candles[symbol]:
            self._candles[symbol][tf] = deque(maxlen=self.max_bars)
        return self._candles[symbol][tf]

    def load_historical_1m(self, symbol: str, bars_1m: List[HistoricalBar]) -> None:
        if not bars_1m:
            return
        # Sort chronologically and deduplicate by timestamp to keep bucket aggregation exact
        dedup: Dict[int, HistoricalBar] = {}
        for bar in bars_1m:
            if bar.open <= 0 or bar.high <= 0 or bar.low <= 0 or bar.close <= 0 or bar.high < bar.low:
                continue
            dedup[int(bar.timestamp_sec)] = bar
        sorted_bars = [dedup[ts] for ts in sorted(dedup)]
        if not sorted_bars:
            return

        for tf, period_sec in SUPPORTED_TIMEFRAMES.items():
            dq = self._ensure_bucket(symbol, tf)
            existing_latest_bars: List[Candle] = []
            last_hist_bucket = (sorted_bars[-1].timestamp_sec // period_sec) * period_sec
            if dq:
                existing_latest_bars = [c for c in dq if c.time > last_hist_bucket]

            rebuilt: Deque[Candle] = deque(maxlen=self.max_bars)
            for bar in sorted_bars:
                bucket_start = (int(bar.timestamp_sec) // period_sec) * period_sec
                if not rebuilt or rebuilt[-1].time < bucket_start:
                    if rebuilt:
                        rebuilt[-1].is_closed = True
                    rebuilt.append(
                        Candle(
                            time=bucket_start,
                            open=bar.open,
                            high=bar.high,
                            low=bar.low,
                            close=bar.close,
                            volume=bar.volume,
                            tick_count=1,
                            is_closed=False,
                        )
                    )
                elif rebuilt[-1].time == bucket_start:
                    cur = rebuilt[-1]
                    cur.high = max(cur.high, bar.high)
                    cur.low = min(cur.low, bar.low)
                    cur.close = bar.close
                    cur.volume += bar.volume
                    cur.tick_count += 1

            # Preserve live candles formed after the historical snapshot
            if existing_latest_bars and rebuilt:
                rebuilt[-1].is_closed = True
                for c in existing_latest_bars:
                    rebuilt.append(c)

            self._candles[symbol][tf] = rebuilt

    def ingest_tick(self, tick: MarketTick) -> Dict[str, Tuple[Candle, bool]]:
        self._last_tick[tick.symbol] = tick
        updates: Dict[str, Tuple[Candle, bool]] = {}
        ts_int = int(tick.timestamp_sec)
        for tf, period_sec in SUPPORTED_TIMEFRAMES.items():
            dq = self._ensure_bucket(tick.symbol, tf)
            bucket_start = (ts_int // period_sec) * period_sec
            did_close = False
            if not dq:
                dq.append(Candle(bucket_start, tick.price, tick.price, tick.price, tick.price, tick.volume, 1, False))
            elif bucket_start > dq[-1].time:
                dq[-1].is_closed = True
                did_close = True
                dq.append(Candle(bucket_start, tick.price, tick.price, tick.price, tick.price, tick.volume, 1, False))
            elif bucket_start == dq[-1].time:
                cur = dq[-1]
                cur.high = max(cur.high, tick.price)
                cur.low = min(cur.low, tick.price)
                cur.close = tick.price
                cur.volume = max(cur.volume, tick.volume)
                cur.tick_count += 1
            else:
                continue
            updates[tf] = (dq[-1], did_close)
        return updates

    def get_candles(self, symbol: str, timeframe: str, include_developing: bool = True) -> List[Candle]:
        dq = self._candles.get(symbol, {}).get(timeframe)
        if not dq:
            return []
        return list(dq) if include_developing else [c for c in dq if c.is_closed]

    def get_dataframe(self, symbol: str, timeframe: str, include_developing: bool = True) -> pd.DataFrame:
        candles = self.get_candles(symbol, timeframe, include_developing=include_developing)
        if not candles:
            return pd.DataFrame()
        return pd.DataFrame([c.__dict__ for c in candles])

    def get_latest_tick(self, symbol: str) -> Optional[MarketTick]:
        return self._last_tick.get(symbol)
