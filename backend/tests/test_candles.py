from app.engine.candles import MultiTimeframeCandleStore
from app.market_data.base import MarketTick


def test_candle_aggregation():
    store = MultiTimeframeCandleStore()
    u1 = store.ingest_tick(MarketTick(symbol="EUR/USD", price=1.1000, timestamp_sec=605))
    assert u1["M1"][1] is False
    u2 = store.ingest_tick(MarketTick(symbol="EUR/USD", price=1.1025, timestamp_sec=645))
    assert u2["M1"][0].high == 1.1025
    u3 = store.ingest_tick(MarketTick(symbol="EUR/USD", price=1.1010, timestamp_sec=661))
    assert u3["M1"][1] is True
