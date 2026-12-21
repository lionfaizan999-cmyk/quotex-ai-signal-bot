from datetime import datetime, timezone
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.models import SignalRecord
from app.engine.candles import MultiTimeframeCandleStore


def detect_trading_session(dt: datetime) -> str:
    h = dt.hour
    if 0 <= h < 7:
        return "ASIAN"
    if 7 <= h < 12:
        return "LONDON"
    if 12 <= h < 17:
        return "LONDON_NY_OVERLAP"
    if 17 <= h < 22:
        return "NEW_YORK"
    return "LATE_US"


def ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _find_settlement_price(candle_store: MultiTimeframeCandleStore, symbol: str, timeframe: str, expires_ts: float, now_ts: float) -> float | None:
    tick = candle_store.get_latest_tick(symbol)
    if tick and (now_ts - tick.timestamp_sec) <= 60:
        return tick.price
    # Fallback: use the closed candle that contains or just precedes the expiry timestamp
    for tf in (timeframe, "M1"):
        candles = candle_store.get_candles(symbol, tf, include_developing=True)
        for c in reversed(candles):
            if c.time <= expires_ts and c.is_closed:
                return c.close
    return None


async def settle_expired_signals(db: AsyncSession, candle_store: MultiTimeframeCandleStore) -> int:
    now = datetime.now(timezone.utc)
    now_ts = now.timestamp()
    stmt = select(SignalRecord).where(SignalRecord.result == "PENDING")
    rows = (await db.execute(stmt)).scalars().all()
    settled = 0
    for sig in rows:
        # Never settle invalidated signals as WIN/LOSS; mark them VOID
        if sig.status == "INVALIDATED":
            sig.result = "VOID"
            sig.net_pnl_units = 0.0
            settled += 1
            continue

        expires_at = ensure_utc(sig.expires_at)
        if expires_at > now:
            continue

        expires_ts = expires_at.timestamp()
        settle_price = _find_settlement_price(candle_store, sig.symbol, sig.timeframe, expires_ts, now_ts)
        if settle_price is None:
            # Allow a brief grace period for a delayed tick before voiding
            if (now_ts - expires_ts) <= 60:
                continue
            sig.result = "VOID"
            sig.status = "EXPIRED"
            sig.net_pnl_units = 0.0
            settled += 1
            continue

        sig.close_price = settle_price
        sig.status = "EXPIRED"
        if settle_price == sig.entry_reference:
            sig.result = "TIE"
            sig.net_pnl_units = 0.0
        elif (sig.direction == "UP" and settle_price > sig.entry_reference) or (
            sig.direction == "DOWN" and settle_price < sig.entry_reference
        ):
            sig.result = "WIN"
            sig.net_pnl_units = round(sig.payout_ratio, 4)
        else:
            sig.result = "LOSS"
            sig.net_pnl_units = -1.0
        settled += 1
    if settled:
        await db.commit()
    return settled
