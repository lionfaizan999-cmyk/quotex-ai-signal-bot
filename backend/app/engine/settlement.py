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


async def settle_expired_signals(db: AsyncSession, candle_store: MultiTimeframeCandleStore) -> int:
    now = datetime.now(timezone.utc)
    stmt = select(SignalRecord).where(
        SignalRecord.result == "PENDING",
        SignalRecord.expires_at <= now,
    )
    rows = (await db.execute(stmt)).scalars().all()
    settled = 0
    for sig in rows:
        tick = candle_store.get_latest_tick(sig.symbol)
        if not tick:
            continue
        if (now.timestamp() - tick.timestamp_sec) > 60:
            sig.result = "VOID"
            sig.status = "EXPIRED"
            settled += 1
            continue
        sig.close_price = tick.price
        sig.status = "EXPIRED"
        if tick.price == sig.entry_reference:
            sig.result = "TIE"
            sig.net_pnl_units = 0.0
        elif (sig.direction == "UP" and tick.price > sig.entry_reference) or (
            sig.direction == "DOWN" and tick.price < sig.entry_reference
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
