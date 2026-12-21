import math
from dataclasses import dataclass
from typing import List
import numpy as np
import pandas as pd


def _safe_float(val: object, default: float = 0.0) -> float:
    try:
        f = float(val)  # type: ignore[arg-type]
        return f if math.isfinite(f) else default
    except (TypeError, ValueError):
        return default


@dataclass
class TechnicalAnalysisSnapshot:
    close: float
    ema_9: float
    ema_20: float
    ema_50: float
    ema_200: float
    sma_20: float
    rsi_14: float
    macd_line: float
    macd_signal: float
    macd_hist: float
    bb_upper: float
    bb_middle: float
    bb_lower: float
    stoch_k: float
    stoch_d: float
    adx_14: float
    atr_14: float
    vwap: float
    nearest_support: float
    nearest_resistance: float
    market_structure: str
    candlestick_pattern: str
    breakout_state: str
    raw_confluence_score: float
    direction_bias: str
    confirmations: List[str]


def compute_indicators(df: pd.DataFrame) -> TechnicalAnalysisSnapshot | None:
    if df is None or len(df) < 55:
        return None

    close = df["close"].astype(float)
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    open_ = df["open"].astype(float)
    volume = df["volume"].astype(float)

    ema_9 = close.ewm(span=9, adjust=False).mean()
    ema_20 = close.ewm(span=20, adjust=False).mean()
    ema_50 = close.ewm(span=50, adjust=False).mean()
    ema_200 = close.ewm(span=min(200, len(df)), adjust=False).mean()
    sma_20 = close.rolling(20).mean()

    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    rsi = (100 - (100 / (1 + gain / loss.replace(0, np.nan)))).fillna(50.0)

    macd_line = close.ewm(span=12, adjust=False).mean() - close.ewm(span=26, adjust=False).mean()
    macd_signal = macd_line.ewm(span=9, adjust=False).mean()
    macd_hist = macd_line - macd_signal

    bb_std = close.rolling(20).std().fillna(0.0)
    bb_upper = sma_20 + 2.0 * bb_std
    bb_lower = sma_20 - 2.0 * bb_std

    lowest_14 = low.rolling(14).min()
    highest_14 = high.rolling(14).max()
    stoch_k = (((close - lowest_14) / (highest_14 - lowest_14).replace(0, np.nan)) * 100.0).fillna(50.0)
    stoch_d = stoch_k.rolling(3).mean().fillna(50.0)

    prev_close = close.shift(1)
    tr = pd.concat([high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1).max(axis=1)
    atr_14 = tr.ewm(alpha=1 / 14, adjust=False).mean()

    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
    minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)
    plus_di = 100 * pd.Series(plus_dm, index=df.index).ewm(alpha=1 / 14, adjust=False).mean() / atr_14.replace(0, np.nan)
    minus_di = 100 * pd.Series(minus_dm, index=df.index).ewm(alpha=1 / 14, adjust=False).mean() / atr_14.replace(0, np.nan)
    dx = (100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)).fillna(0.0)
    adx_14 = dx.ewm(alpha=1 / 14, adjust=False).mean()

    typical = (high + low + close) / 3.0
    vol_roll = volume.rolling(50).sum()
    if float(vol_roll.iloc[-1] or 0.0) > 0.0:
        vwap_val = _safe_float(((typical * volume).rolling(50).sum() / vol_roll.replace(0, np.nan)).iloc[-1], float(typical.rolling(30).mean().iloc[-1]))
    else:
        vwap_val = _safe_float(typical.rolling(30).mean().iloc[-1], float(close.iloc[-1]))

    sup = _safe_float(low.iloc[-21:-1].min(), float(low.iloc[-1]))
    res = _safe_float(high.iloc[-21:-1].max(), float(high.iloc[-1]))

    c_now = _safe_float(close.iloc[-1])
    o_now = _safe_float(open_.iloc[-1], c_now)
    c_prev = _safe_float(close.iloc[-2], c_now)
    o_prev = _safe_float(open_.iloc[-2], c_prev)
    e9 = _safe_float(ema_9.iloc[-1], c_now)
    e20 = _safe_float(ema_20.iloc[-1], c_now)
    e50 = _safe_float(ema_50.iloc[-1], c_now)
    e200 = _safe_float(ema_200.iloc[-1], c_now)
    rsi_val = _safe_float(rsi.iloc[-1], 50.0)
    m_line = _safe_float(macd_line.iloc[-1], 0.0)
    m_sig = _safe_float(macd_signal.iloc[-1], 0.0)
    m_hist = _safe_float(macd_hist.iloc[-1], 0.0)
    m_hist_prev = _safe_float(macd_hist.iloc[-2], 0.0)
    sk = _safe_float(stoch_k.iloc[-1], 50.0)
    sd = _safe_float(stoch_d.iloc[-1], 50.0)
    adx_val = _safe_float(adx_14.iloc[-1], 0.0)

    structure = "BULLISH" if (e9 > e20 > e50 and adx_val >= 18.0) else "BEARISH" if (e9 < e20 < e50 and adx_val >= 18.0) else "RANGING"

    pattern = "NONE"
    if c_now > o_now and c_prev < o_prev and c_now >= o_prev and o_now <= c_prev:
        pattern = "BULLISH_ENGULFING"
    elif c_now < o_now and c_prev > o_prev and c_now <= o_prev and o_now >= c_prev:
        pattern = "BEARISH_ENGULFING"

    breakout = "BULLISH_BREAKOUT" if (c_now > res and c_prev <= res) else "BEARISH_BREAKOUT" if (c_now < sup and c_prev >= sup) else "NONE"

    bull_pts, bear_pts = 0.0, 0.0
    bull_r, bear_r = [], []

    if e9 > e20 > e50:
        bull_pts += 25.0
        bull_r.append("EMA 9/20/50 bullish alignment")
        if c_now > e200:
            bull_pts += 5.0
            bull_r.append("Price above EMA 200 trend filter")
    elif e9 < e20 < e50:
        bear_pts += 25.0
        bear_r.append("EMA 9/20/50 bearish alignment")
        if c_now < e200:
            bear_pts += 5.0
            bear_r.append("Price below EMA 200 trend filter")

    if 50.0 <= rsi_val <= 75.0 and sk > sd:
        bull_pts += 20.0
        bull_r.append(f"RSI ({rsi_val:.1f}) & Stochastic bullish momentum")
    if 25.0 <= rsi_val <= 50.0 and sk < sd:
        bear_pts += 20.0
        bear_r.append(f"RSI ({rsi_val:.1f}) & Stochastic bearish momentum")

    if m_line > m_sig and m_hist > m_hist_prev:
        bull_pts += 20.0
        bull_r.append("MACD bullish momentum expansion")
    elif m_line < m_sig and m_hist < m_hist_prev:
        bear_pts += 20.0
        bear_r.append("MACD bearish momentum expansion")

    if adx_val >= 20.0:
        bull_pts += 15.0
        bear_pts += 15.0
        bull_r.append(f"Trend strength ADX {adx_val:.1f}")
        bear_r.append(f"Trend strength ADX {adx_val:.1f}")
    elif adx_val < 15.0:
        bull_pts -= 20.0
        bear_pts -= 20.0

    if c_now > vwap_val:
        bull_pts += 10.0
        bull_r.append("Price above VWAP")
    elif c_now < vwap_val:
        bear_pts += 10.0
        bear_r.append("Price below VWAP")

    if pattern == "BULLISH_ENGULFING" or breakout == "BULLISH_BREAKOUT":
        bull_pts += 12.0
        bull_r.append("Price action / breakout confirmation")
    if pattern == "BEARISH_ENGULFING" or breakout == "BEARISH_BREAKOUT":
        bear_pts += 12.0
        bear_r.append("Price action / breakdown confirmation")

    bull_pts = max(0.0, min(99.0, bull_pts))
    bear_pts = max(0.0, min(99.0, bear_pts))

    if bull_pts > bear_pts and len(bull_r) >= 3:
        direction, score, reasons = "UP", bull_pts, bull_r
    elif bear_pts > bull_pts and len(bear_r) >= 3:
        direction, score, reasons = "DOWN", bear_pts, bear_r
    else:
        direction, score, reasons = "NEUTRAL", max(bull_pts, bear_pts), []

    return TechnicalAnalysisSnapshot(
        close=c_now,
        ema_9=e9,
        ema_20=e20,
        ema_50=e50,
        ema_200=e200,
        sma_20=_safe_float(sma_20.iloc[-1], c_now),
        rsi_14=rsi_val,
        macd_line=m_line,
        macd_signal=m_sig,
        macd_hist=m_hist,
        bb_upper=_safe_float(bb_upper.iloc[-1], c_now),
        bb_middle=_safe_float(sma_20.iloc[-1], c_now),
        bb_lower=_safe_float(bb_lower.iloc[-1], c_now),
        stoch_k=sk,
        stoch_d=sd,
        adx_14=adx_val,
        atr_14=max(_safe_float(atr_14.iloc[-1], 1e-8), 1e-8),
        vwap=vwap_val,
        nearest_support=sup,
        nearest_resistance=res,
        market_structure=structure,
        candlestick_pattern=pattern,
        breakout_state=breakout,
        raw_confluence_score=round(score, 1),
        direction_bias=direction,
        confirmations=reasons,
    )
