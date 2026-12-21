import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression
from app.engine.indicators import compute_indicators
from app.schemas import BacktestResultOut


def run_walk_forward_backtest(
    symbol: str,
    timeframe: str,
    df: pd.DataFrame,
    min_confidence: float = 80.0,
    payout_ratio: float = 0.85,
    train_split: float = 0.6,
) -> tuple[BacktestResultOut, tuple[bool, float, float]]:
    total_bars = len(df)
    split_idx = int(total_bars * train_split)
    is_recs, oos_recs = [], []

    if total_bars < 62:
        return BacktestResultOut(
            symbol=symbol,
            timeframe=timeframe,
            total_bars_tested=total_bars,
            in_sample_signals=0,
            in_sample_win_rate=0.0,
            out_of_sample_signals=0,
            out_of_sample_wins=0,
            out_of_sample_losses=0,
            out_of_sample_win_rate=0.0,
            expected_value_per_trade=0.0,
            net_return_units=0.0,
            calibrated=False,
            sample_warning=f"Need at least 62 bars to backtest (got {total_bars}).",
            recent_trades=[],
        ), (False, -0.08, 5.5)

    for i in range(60, total_bars - 1):
        ta = compute_indicators(df.iloc[: i + 1])
        if not ta or ta.direction_bias == "NEUTRAL":
            continue
        entry = float(df["close"].iloc[i])
        expiry = float(df["close"].iloc[i + 1])
        if not np.isfinite(entry) or not np.isfinite(expiry) or expiry == entry:
            continue
        won = 1 if ((ta.direction_bias == "UP" and expiry > entry) or (ta.direction_bias == "DOWN" and expiry < entry)) else 0
        rec = {"time": int(df["time"].iloc[i]), "direction": ta.direction_bias, "raw_score": ta.raw_confluence_score, "won": won}
        (is_recs if i < split_idx else oos_recs).append(rec)

    calibrated = False
    platt_a, platt_b = -0.08, 5.5
    if len(is_recs) >= 30:
        X = np.array([[r["raw_score"]] for r in is_recs])
        y = np.array([r["won"] for r in is_recs])
        if len(np.unique(y)) == 2:
            clf = LogisticRegression().fit(X, y)
            platt_a, platt_b = float(-clf.coef_[0][0]), float(-clf.intercept_[0])
            calibrated = True

    def score_fn(raw: float) -> float:
        if not calibrated:
            return raw
        z = float(np.clip(platt_a * raw + platt_b, -60.0, 60.0))
        return float(100.0 / (1.0 + np.exp(z)))

    is_f = [r for r in is_recs if score_fn(r["raw_score"]) >= min_confidence]
    oos_f = [r for r in oos_recs if score_fn(r["raw_score"]) >= min_confidence]

    is_wr = round((sum(r["won"] for r in is_f) / len(is_f)) * 100.0, 2) if is_f else 0.0
    oos_wins = sum(r["won"] for r in oos_f)
    oos_losses = len(oos_f) - oos_wins
    oos_wr = round((oos_wins / len(oos_f)) * 100.0, 2) if oos_f else 0.0
    wp = oos_wr / 100.0
    ev = round((wp * payout_ratio) - ((1.0 - wp) * 1.0), 4) if oos_f else 0.0
    net_u = round((oos_wins * payout_ratio) - oos_losses, 2)

    return BacktestResultOut(
        symbol=symbol,
        timeframe=timeframe,
        total_bars_tested=total_bars,
        in_sample_signals=len(is_f),
        in_sample_win_rate=is_wr,
        out_of_sample_signals=len(oos_f),
        out_of_sample_wins=oos_wins,
        out_of_sample_losses=oos_losses,
        out_of_sample_win_rate=oos_wr,
        expected_value_per_trade=ev,
        net_return_units=net_u,
        calibrated=calibrated and len(oos_f) >= 30,
        sample_warning=f"Low OOS sample ({len(oos_f)} signals)." if len(oos_f) < 30 else None,
        recent_trades=oos_f[-15:],
    ), (calibrated and len(oos_f) >= 30, platt_a, platt_b)
