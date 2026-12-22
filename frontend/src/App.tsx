import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { SignalDiagnostic, SignalStatus, SystemHealth } from "./types/trading";

type SignalDirection = "UP" | "DOWN" | "CALL" | "PUT" | string;
type TimeframeFilter = "ALL" | "M1" | "M2" | "M3" | "M5";

interface RawSignal {
  id?: string | number;
  symbol?: string;
  pair?: string;
  asset?: string;
  name?: string;
  display_name?: string;
  direction?: SignalDirection;
  signal?: SignalDirection;
  side?: SignalDirection;
  status?: SignalStatus | string;
  timeframe?: string;
  tf?: string;
  score?: number;
  confidence?: number;
  confidence_score?: number;
  score_type?: string;
  market_trend?: string;
  entry?: number | string;
  entry_price?: number | string;
  entry_reference?: number | string;
  price?: number | string;
  created_at?: string | number;
  generated_at?: string | number;
  timestamp?: string | number;
  time?: string | number;
  expires_at?: string | number;
  expiry_time?: string | number;
  expiry_seconds?: number;
  duration_seconds?: number;
  suggested_entry_window?: string;
  reasons?: string[];
  data_age_ms?: number;
}

interface NormalizedSignal {
  key: string;
  assetLabel: string;
  symbol: string;
  action: "UP" | "DOWN";
  status: "DEVELOPING" | "CONFIRMED";
  timeframe: string;
  score: number | null;
  scoreType: string;
  marketTrend: string;
  entryPrice: number | null;
  generatedAtMs: number;
  expiresAtMs: number;
  dataAgeMs: number | null;
  entryWindow: string;
  reasons: string[];
  isWeekendClosedPair: boolean;
}

const GOLD_SYMBOL = "XAU/USD";
const PROD_API_BASE = "https://quotex-ai-signal-bot-yjtp.onrender.com";
const PROD_WS_BASE = "wss://quotex-ai-signal-bot-yjtp.onrender.com";

function resolveApiBase(): string {
  const envUrl = import.meta.env.VITE_API_BASE as string | undefined;
  if (envUrl && envUrl.trim()) {
    return envUrl.trim().replace(/\/+$/, "");
  }
  if (typeof window !== "undefined") {
    const { hostname, protocol } = window.location;
    if (hostname === "localhost" || hostname === "127.0.0.1") {
      return `${protocol}//${hostname}:8000`;
    }
  }
  return PROD_API_BASE;
}

function resolveWsBase(apiBase: string): string {
  const envWs = import.meta.env.VITE_WS_BASE as string | undefined;
  if (envWs && envWs.trim()) {
    return envWs.trim().replace(/\/+$/, "");
  }
  if (typeof window !== "undefined") {
    const { hostname } = window.location;
    if (hostname === "localhost" || hostname === "127.0.0.1") {
      return `ws://${hostname}:8000`;
    }
  }
  if (apiBase === PROD_API_BASE) {
    return PROD_WS_BASE;
  }
  return apiBase.replace(/^http/i, "ws");
}

const API_BASE = resolveApiBase();
const WS_BASE = resolveWsBase(API_BASE);

function parseEpochMs(value: unknown): number | null {
  if (typeof value === "number" && Number.isFinite(value)) {
    return value < 1e12 ? value * 1000 : value;
  }
  if (typeof value === "string" && value.trim() !== "") {
    const trimmed = value.trim();
    const num = Number(trimmed);
    if (Number.isFinite(num)) {
      return num < 1e12 ? num * 1000 : num;
    }
    let iso = trimmed.replace(" ", "T");
    if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?$/.test(iso)) {
      iso += "Z";
    }
    const parsed = Date.parse(iso);
    if (!Number.isNaN(parsed)) {
      return parsed;
    }
  }
  return null;
}

function timeframeToSeconds(tf: string): number {
  const upper = tf.toUpperCase().trim();
  if (upper === "M1" || upper === "1M") return 60;
  if (upper === "M2" || upper === "2M") return 120;
  if (upper === "M3" || upper === "3M") return 180;
  if (upper === "M5" || upper === "5M") return 300;
  if (upper === "M15" || upper === "15M") return 900;
  if (upper === "M30" || upper === "30M") return 1800;
  if (upper === "H1" || upper === "1H") return 3600;
  const match = upper.match(/(\d+)\s*(S|M|H)/);
  if (match) {
    const val = Number(match[1]);
    if (match[2] === "S") return val;
    if (match[2] === "M") return val * 60;
    if (match[2] === "H") return val * 3600;
  }
  return 60;
}

function timeframeFriendlyLabel(tf: string): string {
  const upper = tf.toUpperCase().trim();
  if (upper === "M1") return "1-Minute";
  if (upper === "M2") return "2-Minute";
  if (upper === "M3") return "3-Minute";
  if (upper === "M5") return "5-Minute";
  if (upper === "ALL") return "All Timeframes";
  return upper;
}

function normalizeTimeframe(tf: unknown): string {
  const upper = String(tf ?? "M1").toUpperCase().trim();
  if (upper === "1M") return "M1";
  if (upper === "2M") return "M2";
  if (upper === "3M") return "M3";
  if (upper === "5M") return "M5";
  return upper || "M1";
}

function isWeekendClosed(symbol: string, nowMs: number): boolean {
  const upper = symbol.toUpperCase();
  if (upper.includes("BTC") || upper.includes("ETH") || upper.includes("CRYPTO")) {
    return false;
  }
  const date = new Date(nowMs);
  const day = date.getUTCDay();
  return day === 5 && date.getUTCHours() >= 22
    ? true
    : day === 6 || (day === 0 && date.getUTCHours() < 21);
}

function isRemovedStatus(raw: RawSignal): boolean {
  const st = String(raw.status ?? "").toUpperCase().trim();
  return st === "INVALIDATED" || st === "EXPIRED";
}

function extractSignalKey(raw: RawSignal, fallbackIndex: number): string {
  if (raw.id !== undefined && raw.id !== null && String(raw.id).trim() !== "") {
    return String(raw.id);
  }
  const sym = (raw.symbol || GOLD_SYMBOL).trim().toUpperCase();
  const tf = normalizeTimeframe(raw.timeframe || raw.tf);
  const gen =
    parseEpochMs(raw.generated_at) ??
    parseEpochMs(raw.created_at) ??
    parseEpochMs(raw.timestamp) ??
    parseEpochMs(raw.time) ??
    fallbackIndex;
  return `${sym}-${tf}-${gen}`;
}

function normalizeSignal(raw: RawSignal, serverNowMs: number, fallbackIndex: number): NormalizedSignal | null {
  if (isRemovedStatus(raw)) return null;

  const rawSym = (raw.symbol || raw.pair || raw.asset || raw.display_name || raw.name || "")
    .trim()
    .toUpperCase();
  const rawDir = (raw.direction || raw.signal || raw.side || "").toString().toUpperCase().trim();
  if (!rawSym && !rawDir) return null;

  const isGold =
    rawSym.includes("XAU") || rawSym.includes("GOLD") || rawSym === GOLD_SYMBOL;
  if (!isGold) return null;

  const action: "UP" | "DOWN" =
    rawDir.includes("DOWN") || rawDir.includes("PUT") || rawDir.includes("SELL")
      ? "DOWN"
      : "UP";

  const rawStatus = String(raw.status ?? "CONFIRMED").toUpperCase().trim();
  const status: "DEVELOPING" | "CONFIRMED" =
    rawStatus === "DEVELOPING" ? "DEVELOPING" : "CONFIRMED";

  const tf = normalizeTimeframe(raw.timeframe || raw.tf);

  const generatedAtMs =
    parseEpochMs(raw.generated_at) ??
    parseEpochMs(raw.created_at) ??
    parseEpochMs(raw.timestamp) ??
    parseEpochMs(raw.time) ??
    serverNowMs;

  const durationSec =
    typeof raw.expiry_seconds === "number" && raw.expiry_seconds > 0
      ? raw.expiry_seconds
      : typeof raw.duration_seconds === "number" && raw.duration_seconds > 0
      ? raw.duration_seconds
      : timeframeToSeconds(tf);

  const expiresAtMs =
    parseEpochMs(raw.expires_at) ??
    parseEpochMs(raw.expiry_time) ??
    generatedAtMs + durationSec * 1000;

  if (expiresAtMs <= serverNowMs) return null;

  const scoreVal =
    typeof raw.score === "number"
      ? raw.score
      : typeof raw.confidence_score === "number"
      ? raw.confidence_score
      : typeof raw.confidence === "number"
      ? raw.confidence
      : null;

  const entryRaw =
    raw.entry ?? raw.entry_price ?? raw.entry_reference ?? raw.price;
  const entryNum = entryRaw !== undefined && entryRaw !== null ? Number(entryRaw) : NaN;
  const entryPrice = Number.isFinite(entryNum) ? entryNum : null;

  const symbol = rawSym.includes("XAU") ? GOLD_SYMBOL : rawSym || GOLD_SYMBOL;

  return {
    key: extractSignalKey(raw, fallbackIndex),
    assetLabel: "Gold (XAU/USD)",
    symbol,
    action,
    status,
    timeframe: tf,
    score: scoreVal !== null ? Math.round(scoreVal) : null,
    scoreType: String(raw.score_type ?? "INDICATOR_CONFLUENCE"),
    marketTrend: String(raw.market_trend ?? ""),
    entryPrice,
    generatedAtMs,
    expiresAtMs,
    dataAgeMs: typeof raw.data_age_ms === "number" ? raw.data_age_ms : null,
    entryWindow: String(raw.suggested_entry_window ?? ""),
    reasons: Array.isArray(raw.reasons) ? raw.reasons.map(String).slice(0, 4) : [],
    isWeekendClosedPair: isWeekendClosed(symbol, serverNowMs),
  };
}

function formatPrice(val: number | null): string {
  if (val === null || !Number.isFinite(val)) return "—";
  return val.toFixed(2);
}

function formatClock(ms: number): string {
  return new Date(ms).toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

function formatCountdown(remainingMs: number): string {
  if (remainingMs <= 0) return "Expired";
  const totalSec = Math.ceil(remainingMs / 1000);
  const mins = Math.floor(totalSec / 60);
  const secs = totalSec % 60;
  return mins > 0 ? `${mins}m ${secs.toString().padStart(2, "0")}s` : `${secs}s`;
}

function formatFreshness(ms: number | null): string {
  if (ms === null || ms <= 0) return "";
  if (ms < 1500) return "Real-time";
  const secs = Math.round(ms / 1000);
  return secs <= 1 ? "1s ago" : `${secs}s ago`;
}

function friendlyReason(reason: string): string {
  if (/EMA 9\/20\/50 bullish/i.test(reason)) return "Short-term trend is pointing UP";
  if (/EMA 9\/20\/50 bearish/i.test(reason)) return "Short-term trend is pointing DOWN";
  if (/EMA 200/i.test(reason)) return /above/i.test(reason) ? "Long-term trend supports UP" : "Long-term trend supports DOWN";
  if (/RSI.*bullish/i.test(reason)) return "Buying momentum is strong";
  if (/RSI.*bearish/i.test(reason)) return "Selling momentum is strong";
  if (/MACD bullish/i.test(reason)) return "Upward momentum is speeding up";
  if (/MACD bearish/i.test(reason)) return "Downward momentum is speeding up";
  if (/Trend strength ADX/i.test(reason)) return "Market trend is strong";
  if (/Price above VWAP/i.test(reason)) return "Price is trading above average";
  if (/Price below VWAP/i.test(reason)) return "Price is trading below average";
  if (/breakout/i.test(reason)) return "Strong upward breakout candle";
  if (/breakdown/i.test(reason)) return "Strong downward breakout candle";
  return reason;
}

interface PlainDiagnostic {
  badge: string;
  headline: string;
  summary: string;
  hint: string;
  checks: {
    label: string;
    detail: string;
    ok: boolean;
    almost?: boolean;
  }[];
}

function describeDiagnosticForUser(d: SignalDiagnostic): PlainDiagnostic {
  const hasEnoughData = d.bars_count >= 55;
  const hasTrend = d.market_trend !== "RANGING";
  const trendAlmost = !hasTrend && d.adx_14 >= 15.0;
  const scoreOk = d.score >= d.min_confidence;
  const scoreAlmost = !scoreOk && d.score >= d.min_confidence - 10;
  const hasBias = d.direction_bias === "UP" || d.direction_bias === "DOWN";
  const timingOk = d.bar_progress_pct >= 35;

  const directionWord =
    d.direction_bias === "UP"
      ? "UP (Buy)"
      : d.direction_bias === "DOWN"
      ? "DOWN (Sell)"
      : "Unclear";

  let badge = "Waiting";
  let headline = "Checking Gold for a safe trade";
  let summary = "No signal yet because not all safety checks have passed.";
  let hint = "Stay patient — a signal will appear automatically as soon as every check turns green.";

  if (d.code === "NOT_ENOUGH_CANDLES") {
    badge = "Loading Data";
    headline = "Still loading chart history";
    summary = `We have ${d.bars_count} of 55 price candles needed before checking signals.`;
    hint = "This usually finishes in a few seconds right after startup.";
  } else if (d.code === "STALE_TICK") {
    badge = "Price Delayed";
    headline = "Waiting for a fresh Gold price";
    summary = "The latest price update is a bit old, so the bot paused new signals to keep entries accurate.";
    hint = "Signals will resume as soon as a fresh live price arrives.";
  } else if (d.code === "RANGING_MARKET") {
    const gap = Math.max(0, Math.round(d.min_confidence - d.score));
    if (!scoreOk && !scoreAlmost) {
      badge = "Too Weak";
      headline = "Not strong enough to trade yet";
      summary = `Gold is leaning ${directionWord}, but signal strength is only ${Math.round(d.score)} out of ${Math.round(d.min_confidence)} (needs ${gap} more) and the market is slightly sideways.`;
      hint = "Wait for a stronger, clearer push before entering any trade.";
    } else if (trendAlmost && scoreOk) {
      badge = "Almost Ready";
      headline = "Trend is almost strong enough";
      summary = `Signal strength is already ready (${Math.round(d.score)}/${Math.round(d.min_confidence)}) leaning ${directionWord}, and the market is just slightly too calm right now.`;
      hint = "If price makes one more clear push, a signal can trigger on the next update.";
    } else {
      badge = "Sideways Market";
      headline = "No clear trend right now";
      summary = "Gold price is moving sideways up and down. Entering now is risky, so the bot is protecting you by waiting.";
      hint = "Signals appear automatically once Gold starts moving clearly UP or DOWN.";
    }
  } else if (d.code === "NO_DIRECTION_BIAS") {
    badge = "Mixed Signals";
    headline = "Buyers and sellers are fighting";
    summary = "Our indicators disagree on whether Gold is going UP or DOWN right now.";
    hint = "Skipping mixed markets helps avoid false trades.";
  } else if (d.code === "LOW_CONFIDENCE") {
    const gap = Math.max(0, Math.round(d.min_confidence - d.score));
    badge = scoreAlmost ? "Almost Ready" : "Too Weak";
    headline = scoreAlmost ? "Signal is close to ready" : "Trade strength is too low";
    summary = `Current strength is ${Math.round(d.score)} out of ${Math.round(d.min_confidence)} needed (leaning ${directionWord}). It needs ${gap} more points.`;
    hint = "Only high-confidence setups are shown so you don't get weak signals.";
  } else if (d.code === "WAITING_CANDLE_PROGRESS") {
    badge = "Get Ready";
    headline = "Good setup forming — waiting a few seconds";
    summary = `Gold is leaning ${directionWord} and already passes the strength check! Waiting for the candle to settle before showing it.`;
    hint = "Keep an eye on this screen — it may pop up right away or at the next candle close.";
  } else if (d.code === "INVALIDATED_THIS_BAR") {
    badge = "Canceled";
    headline = "Previous setup lost strength";
    summary = "Gold moved against the earlier setup, so the bot canceled it to keep you safe.";
    hint = "Waiting cleanly for the next candle to close.";
  }

  const trendDetail = hasTrend
    ? `Clear ${d.market_trend === "BULLISH" ? "UP" : "DOWN"} trend`
    : d.adx_14 < 18.0
    ? trendAlmost
      ? `Almost there — moving slightly sideways (${d.adx_14.toFixed(1)} of 18 strength)`
      : `Moving sideways (${d.adx_14.toFixed(1)} of 18 strength needed)`
    : "Price direction lines don't match yet";

  const strengthDetail = scoreOk
    ? `${Math.round(d.score)} / ${Math.round(d.min_confidence)} — Strong enough!`
    : `${Math.round(d.score)} / ${Math.round(d.min_confidence)} — Needs ${Math.ceil(d.min_confidence - d.score)} more`;

  const checks: PlainDiagnostic["checks"] = [
    {
      label: "Price Data Ready",
      detail: hasEnoughData ? "Enough recent price history loaded" : `Loading (${d.bars_count}/55 candles)`,
      ok: hasEnoughData,
    },
    {
      label: "Clear Market Trend",
      detail: trendDetail,
      ok: hasTrend,
      almost: trendAlmost,
    },
    {
      label: "Signal Strength",
      detail: strengthDetail,
      ok: scoreOk,
      almost: scoreAlmost,
    },
    {
      label: "Direction & Timing",
      detail: !hasBias
        ? "Waiting for a clear UP or DOWN direction"
        : timingOk
        ? `Ready — leaning ${directionWord}`
        : `Candle just started (${d.bar_progress_pct}%) — waiting a few seconds`,
      ok: hasBias && timingOk,
      almost: hasBias && !timingOk,
    },
  ];

  return { badge, headline, summary, hint, checks };
}

export default function App() {
  const [signals, setSignals] = useState<NormalizedSignal[]>([]);
  const [diagnostics, setDiagnostics] = useState<SignalDiagnostic[]>([]);
  const [showTechDetails, setShowTechDetails] = useState<boolean>(false);
  const [wsConnected, setWsConnected] = useState<boolean>(false);
  const [health, setHealth] = useState<SystemHealth | null>(null);
  const [rateLimitInfo, setRateLimitInfo] = useState<{
    active: boolean;
    message: string;
    retryUntilMs: number;
  } | null>(null);
  const [livePrice, setLivePrice] = useState<number | null>(null);
  const [latencyMs, setLatencyMs] = useState<number | null>(null);
  const [nowMs, setNowMs] = useState<number>(() => Date.now());
  const [selectedTimeframe, setSelectedTimeframe] = useState<TimeframeFilter>("M1");

  const timeframeRef = useRef<TimeframeFilter>(selectedTimeframe);
  timeframeRef.current = selectedTimeframe;
  const serverOffsetRef = useRef<number>(0);

  const getServerNowMs = useCallback(() => Date.now() + serverOffsetRef.current, []);

  const syncServerTime = useCallback((value: unknown) => {
    const parsed = parseEpochMs(value);
    if (parsed !== null) {
      serverOffsetRef.current = parsed - Date.now();
    }
  }, []);

  const updateRateLimitState = useCallback(
    (isLimited: unknown, retryAfterSec: unknown, message: unknown) => {
      if (isLimited === true) {
        const sec = typeof retryAfterSec === "number" && retryAfterSec > 0 ? retryAfterSec : 60;
        setRateLimitInfo({
          active: true,
          message:
            typeof message === "string" && message.trim()
              ? message
              : "Twelve Data API request limit reached. Live price checks are temporarily paused.",
          retryUntilMs: getServerNowMs() + sec * 1000,
        });
      } else if (isLimited === false) {
        setRateLimitInfo(null);
      }
    },
    [getServerNowMs]
  );

  useEffect(() => {
    const timer = window.setInterval(() => {
      const current = getServerNowMs();
      setNowMs(current);
      setSignals((prev) => {
        const next = prev.filter((s) => s.expiresAtMs > current);
        return next.length === prev.length ? prev : next;
      });
    }, 250);
    return () => window.clearInterval(timer);
  }, [getServerNowMs]);

  const applySignalUpdates = useCallback(
    (rawList: RawSignal[], activeTf: TimeframeFilter, replaceAll: boolean) => {
      const serverNow = getServerNowMs();
      setSignals((prev) => {
        const map = new Map<string, NormalizedSignal>();
        if (!replaceAll) {
          for (const s of prev) {
            if (s.expiresAtMs > serverNow && (activeTf === "ALL" || s.timeframe === activeTf)) {
              map.set(s.key, s);
            }
          }
        }
        rawList.forEach((item, idx) => {
          const itemKey = extractSignalKey(item, idx);
          if (isRemovedStatus(item)) {
            map.delete(itemKey);
            return;
          }
          const normalized = normalizeSignal(item, serverNow, idx);
          if (!normalized) return;
          if (activeTf !== "ALL" && normalized.timeframe !== activeTf) return;
          map.set(normalized.key, normalized);
        });
        return Array.from(map.values()).sort((a, b) => {
          if (a.status !== b.status) {
            return a.status === "CONFIRMED" ? -1 : 1;
          }
          return b.generatedAtMs - a.generatedAtMs;
        });
      });
    },
    [getServerNowMs]
  );

  useEffect(() => {
    let active = true;
    const currentTf = selectedTimeframe;
    const serverNow = getServerNowMs();

    setSignals((prev) =>
      prev.filter(
        (s) => s.expiresAtMs > serverNow && (currentTf === "ALL" || s.timeframe === currentTf)
      )
    );

    const loadHealth = async () => {
      try {
        const res = await fetch(`${API_BASE}/api/health`);
        if (res.ok && active) {
          const data: SystemHealth = await res.json();
          syncServerTime(data.server_time);
          setHealth(data);
          updateRateLimitState(
            data.rate_limited,
            data.rate_limit_retry_after_seconds,
            data.rate_limit_message
          );
          if (typeof data.feed_latency_ms === "number" && data.feed_latency_ms > 0) {
            setLatencyMs(data.feed_latency_ms);
          }
        }
      } catch {
        if (active) {
          setHealth(null);
        }
      }
    };

    const loadDiagnostics = async () => {
      try {
        const query =
          currentTf === "ALL"
            ? `?symbol=${encodeURIComponent(GOLD_SYMBOL)}`
            : `?symbol=${encodeURIComponent(GOLD_SYMBOL)}&timeframe=${currentTf}`;
        const res = await fetch(`${API_BASE}/api/signals/diagnostics${query}`);
        if (res.ok && active) {
          const data = await res.json();
          if (Array.isArray(data)) {
            setDiagnostics(data);
          }
        }
      } catch {
        // Ignore transient fetch errors while WS is connecting
      }
    };

    const loadActiveSignals = async () => {
      try {
        const query =
          currentTf === "ALL"
            ? `?symbol=${encodeURIComponent(GOLD_SYMBOL)}`
            : `?symbol=${encodeURIComponent(GOLD_SYMBOL)}&timeframe=${currentTf}`;
        const res = await fetch(`${API_BASE}/api/signals/active${query}`);
        if (res.ok && active) {
          const data = await res.json();
          if (Array.isArray(data)) {
            applySignalUpdates(data, timeframeRef.current, true);
          }
        }
      } catch {
        // Ignore transient fetch errors while WS is connecting
      }
    };

    loadHealth();
    loadActiveSignals();
    loadDiagnostics();
    const signalPollId = window.setInterval(() => {
      loadActiveSignals();
      loadDiagnostics();
    }, 5000);
    const healthPollId = window.setInterval(loadHealth, 10000);

    let ws: WebSocket | null = null;
    let reconnectTimer: number | null = null;
    let heartbeatTimer: number | null = null;

    const connectWs = () => {
      if (!active) return;
      try {
        ws = new WebSocket(`${WS_BASE}/ws/signals`);
        ws.onopen = () => {
          if (!active) return;
          setWsConnected(true);
          heartbeatTimer = window.setInterval(() => {
            if (ws && ws.readyState === WebSocket.OPEN) {
              ws.send("ping");
            }
          }, 20000);
        };
        ws.onmessage = (event) => {
          if (!active) return;
          try {
            const parsed = JSON.parse(event.data);
            if (!parsed || typeof parsed !== "object") return;

            if (parsed.server_time) {
              syncServerTime(parsed.server_time);
            }
            if (typeof parsed.rate_limited === "boolean") {
              updateRateLimitState(
                parsed.rate_limited,
                parsed.rate_limit_retry_after_seconds,
                parsed.rate_limit_message
              );
            }
            if (Array.isArray(parsed.diagnostics)) {
              const tfNow = timeframeRef.current;
              setDiagnostics(
                tfNow === "ALL"
                  ? parsed.diagnostics
                  : parsed.diagnostics.filter((d: SignalDiagnostic) => d.timeframe === tfNow)
              );
            }
            if (parsed.type === "PONG") {
              return;
            }
            if (parsed.type === "SETTLEMENT_UPDATE") {
              loadActiveSignals();
              return;
            }
            if (parsed.type === "SIGNAL_EXPIRED" && Array.isArray(parsed.signals)) {
              applySignalUpdates(parsed.signals, timeframeRef.current, false);
              return;
            }
            if (typeof parsed.price === "number" && Number.isFinite(parsed.price) && parsed.price > 0) {
              setLivePrice(parsed.price);
            }
            if (typeof parsed.latency_ms === "number" && parsed.latency_ms > 0) {
              setLatencyMs(parsed.latency_ms);
            }
            if (parsed.type === "SNAPSHOT" && Array.isArray(parsed.signals)) {
              applySignalUpdates(parsed.signals, timeframeRef.current, true);
              return;
            }
            if (parsed.type === "TICK_UPDATE" && Array.isArray(parsed.signals)) {
              if (parsed.signals.length > 0) {
                applySignalUpdates(parsed.signals, timeframeRef.current, false);
              }
              return;
            }
            if (Array.isArray(parsed)) {
              applySignalUpdates(parsed, timeframeRef.current, false);
            }
          } catch {
            // Ignore non-JSON frames
          }
        };
        ws.onerror = () => {
          if (active) setWsConnected(false);
        };
        ws.onclose = () => {
          if (heartbeatTimer !== null) {
            window.clearInterval(heartbeatTimer);
            heartbeatTimer = null;
          }
          if (!active) return;
          setWsConnected(false);
          reconnectTimer = window.setTimeout(connectWs, 3000);
        };
      } catch {
        if (active) setWsConnected(false);
      }
    };

    connectWs();

    return () => {
      active = false;
      window.clearInterval(signalPollId);
      window.clearInterval(healthPollId);
      if (heartbeatTimer !== null) {
        window.clearInterval(heartbeatTimer);
        heartbeatTimer = null;
      }
      if (reconnectTimer !== null) {
        window.clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
      if (ws) {
        ws.onopen = null;
        ws.onmessage = null;
        ws.onerror = null;
        ws.onclose = null;
        if (ws.readyState === WebSocket.OPEN) {
          ws.close();
        }
      }
    };
  }, [selectedTimeframe, applySignalUpdates, getServerNowMs, syncServerTime, updateRateLimitState]);

  const visibleSignals = useMemo(() => {
    return signals.filter((s) => {
      const matchesTf = selectedTimeframe === "ALL" || s.timeframe === selectedTimeframe;
      return matchesTf && s.expiresAtMs > nowMs;
    });
  }, [signals, selectedTimeframe, nowMs]);

  const nextCloseLabel = useMemo(() => {
    const periodSec = selectedTimeframe === "ALL" ? 60 : timeframeToSeconds(selectedTimeframe);
    const nowSec = nowMs / 1000;
    const nextBoundarySec = Math.ceil(nowSec / periodSec) * periodSec;
    const remMs = Math.max(0, (nextBoundarySec - nowSec) * 1000);
    return formatCountdown(remMs);
  }, [selectedTimeframe, nowMs]);

  const marketClosed = health ? health.market_open === false : isWeekendClosed(GOLD_SYMBOL, nowMs);
  const feedStatus = health?.market_data_status ?? (wsConnected ? "LIVE_WS" : "DISCONNECTED");
  const rateLimitRemainingMs =
    rateLimitInfo && rateLimitInfo.active ? Math.max(0, rateLimitInfo.retryUntilMs - nowMs) : 0;
  const isRateLimited = Boolean(rateLimitInfo?.active && rateLimitRemainingMs > 0);

  const visibleDiagnostics = useMemo(() => {
    return diagnostics.filter(
      (d) => selectedTimeframe === "ALL" || d.timeframe === selectedTimeframe
    );
  }, [diagnostics, selectedTimeframe]);

  const primaryBlockReason = useMemo(() => {
    if (marketClosed) {
      return {
        title: "Gold Market Is Closed Right Now",
        detail: "The Gold market takes a break every weekend (Friday 22:00 UTC to Sunday 21:00 UTC). Signals will start automatically when it reopens.",
        tone: "amber" as const,
      };
    }
    if (feedStatus === "NO_API_KEY") {
      return {
        title: "Price Feed Key Is Missing",
        detail: "Please add your Twelve Data API key in the backend settings so the app can read live Gold prices.",
        tone: "rose" as const,
      };
    }
    if (isRateLimited) {
      return {
        title: "Twelve Data API Limit Reached",
        detail: `${rateLimitInfo?.message || "Your free/plan request limit was reached."} It will automatically try again in ${formatCountdown(rateLimitRemainingMs)}.`,
        tone: "rose" as const,
      };
    }
    if (health?.last_error && /401|unauthorized/i.test(health.last_error)) {
      return {
        title: "Twelve Data API Key Was Rejected",
        detail: "Your API key appears invalid or expired. Please double-check TWELVE_DATA_API_KEY in backend settings.",
        tone: "rose" as const,
      };
    }
    if (!wsConnected && feedStatus === "DISCONNECTED") {
      return {
        title: "Connecting to Live Gold Prices...",
        detail: "The app is reconnecting to the price server. Signals will appear once the connection is back.",
        tone: "rose" as const,
      };
    }
    return null;
  }, [marketClosed, feedStatus, isRateLimited, rateLimitInfo, rateLimitRemainingMs, health, wsConnected]);

  const statusPillLabel = isRateLimited
    ? "API Limit Reached"
    : marketClosed
    ? "Market Closed"
    : feedStatus === "LIVE_WS"
    ? "Live Prices"
    : feedStatus === "REST_POLLING"
    ? "Backup Feed"
    : feedStatus === "NO_API_KEY"
    ? "No API Key"
    : "Connecting...";

  const statusPillDot =
    isRateLimited || feedStatus === "NO_API_KEY" || feedStatus === "DISCONNECTED"
      ? "bg-rose-400"
      : marketClosed || feedStatus === "REST_POLLING"
      ? "bg-amber-400"
      : "bg-emerald-400 animate-pulse";

  const statusPillClasses =
    isRateLimited || feedStatus === "NO_API_KEY" || feedStatus === "DISCONNECTED"
      ? "bg-rose-500/10 text-rose-200 border-rose-500/30"
      : marketClosed || feedStatus === "REST_POLLING"
      ? "bg-amber-500/10 text-amber-200 border-amber-500/30"
      : "bg-emerald-500/10 text-emerald-200 border-emerald-500/30";

  const freshnessText =
    !isRateLimited && !marketClosed && feedStatus !== "DISCONNECTED"
      ? formatFreshness(latencyMs)
      : "";

  return (
    <div className="min-h-screen bg-[#070b14] text-slate-100 p-4 sm:p-6 font-sans">
      <div className="max-w-5xl mx-auto space-y-5">
        {/* Header */}
        <div className="flex flex-wrap items-center justify-between gap-4 border-b border-slate-800 pb-4">
          <div>
            <h1 className="text-xl font-bold tracking-wide text-white flex items-center gap-2">
              <span className="text-cyan-400">~</span> Gold AI Signal Bot
            </h1>
            <p className="text-xs text-slate-400 mt-1">
              Watches live Gold (XAU/USD) prices and only alerts you when a clear trade appears.
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2.5">
            {livePrice !== null && (
              <div className="px-3 py-1.5 rounded-lg text-xs font-bold bg-slate-900 border border-slate-700 text-cyan-300 tabular-nums">
                Gold: ${formatPrice(livePrice)}
              </div>
            )}

            <div className="px-3 py-1.5 rounded-lg text-xs font-medium bg-slate-900 border border-slate-700 text-slate-200 tabular-nums">
              Next {selectedTimeframe === "ALL" ? "M1" : selectedTimeframe} check:{" "}
              <span className="font-bold text-amber-300">{nextCloseLabel}</span>
            </div>

            <label htmlFor="timeframe-select" className="sr-only">
              Trade Time
            </label>
            <select
              id="timeframe-select"
              value={selectedTimeframe}
              onChange={(e) => setSelectedTimeframe(e.target.value as TimeframeFilter)}
              className="px-3 py-1.5 rounded-lg text-xs font-medium bg-slate-900 hover:bg-slate-800 text-slate-100 border border-slate-700 focus:outline-none focus:border-cyan-400 transition"
            >
              <option value="M1">1 Minute (M1)</option>
              <option value="M2">2 Minutes (M2)</option>
              <option value="M3">3 Minutes (M3)</option>
              <option value="M5">5 Minutes (M5)</option>
              <option value="ALL">All Times</option>
            </select>

            <div
              className={`px-3 py-1.5 rounded-full text-xs font-semibold border flex items-center gap-2 ${statusPillClasses}`}
              title={freshnessText ? `Last price update: ${freshnessText}` : undefined}
            >
              <span className={`inline-block h-2 w-2 rounded-full ${statusPillDot}`} />
              <span>{statusPillLabel}</span>
              {freshnessText && (
                <span className="text-[10px] opacity-75">· {freshnessText}</span>
              )}
            </div>
          </div>
        </div>

        {/* Special Twelve Data API Limit Reached Banner */}
        {isRateLimited && (
          <div className="rounded-xl border-2 border-rose-500/70 bg-gradient-to-r from-rose-950/90 via-orange-950/70 to-rose-950/90 p-4 shadow-lg shadow-rose-950/40">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="space-y-1">
                <div className="flex items-center gap-2 flex-wrap">
                  <span className="inline-flex h-2.5 w-2.5 rounded-full bg-rose-400 animate-pulse" />
                  <span className="text-[11px] font-extrabold tracking-wider uppercase px-2 py-0.5 rounded bg-rose-500/20 text-rose-200 border border-rose-400/40">
                    Twelve Data API Limit Reached
                  </span>
                </div>
                <p className="text-sm font-semibold text-white">
                  {rateLimitInfo?.message || "Your Twelve Data API limit has been used up for now."}
                </p>
                <p className="text-xs text-rose-200/90">
                  Live price checks are paused briefly so your account isn't blocked. Everything will resume automatically when the timer hits zero.
                </p>
              </div>
              <div className="text-right shrink-0 bg-black/30 border border-rose-500/40 rounded-lg px-4 py-2">
                <div className="text-[10px] uppercase tracking-wider text-rose-300">Resumes In</div>
                <div className="text-lg font-extrabold text-amber-300 tabular-nums">
                  {formatCountdown(rateLimitRemainingMs)}
                </div>
              </div>
            </div>
          </div>
        )}

        {/* Generic Notice Banner */}
        {(marketClosed || (!isRateLimited && (health?.last_error || feedStatus === "NO_API_KEY"))) && (
          <div className="bg-amber-500/10 border border-amber-500/30 text-amber-200 rounded-xl px-4 py-3 text-xs">
            {marketClosed
              ? "The Gold market is closed for the weekend. Live signals resume Sunday at 21:00 UTC."
              : feedStatus === "NO_API_KEY"
              ? "No Twelve Data API key found. Add TWELVE_DATA_API_KEY in the backend .env file to start receiving live signals."
              : `Connection note: ${health?.last_error}`}
          </div>
        )}

        {/* Simple Quick Guide */}
        <div className="grid grid-cols-1 md:grid-cols-3 gap-3 text-xs bg-slate-900/60 border border-slate-800 rounded-xl p-4">
          <div>
            <span className="font-semibold text-emerald-300">1. Ready vs. Getting Ready</span>
            <p className="text-slate-400 mt-1">
              <strong className="text-slate-200">Ready (Confirmed)</strong> means enter now.{" "}
              <strong className="text-amber-200">Getting Ready</strong> means wait for the candle to close first.
            </p>
          </div>
          <div>
            <span className="font-semibold text-amber-300">2. When to Skip a Trade</span>
            <p className="text-slate-400 mt-1">
              Expired or canceled signals disappear automatically. Skip if the live Gold price already moved far past the entry price.
            </p>
          </div>
          <div>
            <span className="font-semibold text-cyan-300">3. Why It Sometimes Waits</span>
            <p className="text-slate-400 mt-1">
              No signal is shown when Gold moves sideways or feels risky — waiting protects you from bad trades.
            </p>
          </div>
        </div>

        {/* Main Content: Either Active Signals OR Friendly "Why No Signal?" View */}
        {visibleSignals.length === 0 ? (
          <div className="bg-slate-900/60 border border-slate-800 rounded-xl p-5 sm:p-6 space-y-5">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div>
                <h2 className="text-base font-bold text-white">
                  No {selectedTimeframe === "ALL" ? "Gold" : `${timeframeFriendlyLabel(selectedTimeframe)} Gold`} signal right now — here's why
                </h2>
                <p className="text-xs text-slate-400 mt-1">
                  This updates live every few seconds. You don't need to refresh the page.
                </p>
              </div>
              <button
                type="button"
                onClick={() => setShowTechDetails((v) => !v)}
                className="text-[11px] px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 border border-slate-700 transition"
              >
                {showTechDetails ? "Hide advanced numbers" : "Show advanced numbers"}
              </button>
            </div>

            {primaryBlockReason ? (
              <div
                className={`rounded-xl border p-4 ${
                  primaryBlockReason.tone === "rose"
                    ? "bg-rose-950/30 border-rose-500/30 text-rose-100"
                    : "bg-amber-950/30 border-amber-500/30 text-amber-100"
                }`}
              >
                <div className="font-bold text-sm">{primaryBlockReason.title}</div>
                <p className="text-xs mt-1 opacity-90">{primaryBlockReason.detail}</p>
              </div>
            ) : visibleDiagnostics.length === 0 ? (
              <div className="text-sm text-slate-300 bg-slate-950/40 border border-slate-800 rounded-xl p-5">
                Checking the latest Gold price candles... Please wait a moment.
              </div>
            ) : (
              <div
                className={`grid gap-4 ${
                  visibleDiagnostics.length === 1 ? "grid-cols-1" : "grid-cols-1 md:grid-cols-2"
                }`}
              >
                {visibleDiagnostics.map((d) => {
                  const info = describeDiagnosticForUser(d);
                  const badgeTone =
                    info.badge === "Almost Ready" || info.badge === "Get Ready"
                      ? "bg-emerald-500/15 text-emerald-300 border-emerald-500/30"
                      : "bg-amber-500/15 text-amber-300 border-amber-500/30";
                  const readyCount = info.checks.filter((c) => c.ok).length;

                  return (
                    <div
                      key={`${d.symbol}-${d.timeframe}`}
                      className="rounded-xl bg-[#0c1322] border border-slate-800 p-5 space-y-4"
                    >
                      <div className="flex flex-wrap items-start justify-between gap-2">
                        <div>
                          <div className="text-xs font-medium text-slate-400">
                            {timeframeFriendlyLabel(d.timeframe)} Gold ({d.timeframe})
                          </div>
                          <h3 className="text-base font-bold text-white mt-0.5">
                            {info.headline}
                          </h3>
                        </div>
                        <span className={`text-[11px] font-semibold px-2.5 py-1 rounded-full border ${badgeTone}`}>
                          {info.badge} · {readyCount}/{info.checks.length} ready
                        </span>
                      </div>

                      <p className="text-sm text-slate-200 leading-relaxed">
                        {info.summary}
                      </p>

                      {/* Plain-English Checklist */}
                      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                        {info.checks.map((c) => (
                          <div
                            key={c.label}
                            className={`rounded-lg border px-3.5 py-2.5 text-xs flex items-start gap-2.5 ${
                              c.ok
                                ? "bg-emerald-950/20 border-emerald-500/25 text-emerald-100"
                                : c.almost
                                ? "bg-amber-950/25 border-amber-500/30 text-amber-100"
                                : "bg-slate-900/70 border-slate-800 text-slate-300"
                            }`}
                          >
                            <span
                              className={`mt-0.5 inline-flex h-4 w-4 shrink-0 items-center justify-center rounded-full text-[10px] font-bold ${
                                c.ok
                                  ? "bg-emerald-500/25 text-emerald-300"
                                  : c.almost
                                  ? "bg-amber-500/25 text-amber-300"
                                  : "bg-slate-700 text-slate-300"
                              }`}
                            >
                              {c.ok ? "✓" : c.almost ? "!" : "·"}
                            </span>
                            <div>
                              <div className="font-semibold text-white">{c.label}</div>
                              <div className="text-[11px] opacity-85 mt-0.5">{c.detail}</div>
                            </div>
                          </div>
                        ))}
                      </div>

                      <div className="rounded-lg bg-slate-900/70 border border-slate-800 px-3.5 py-2.5 text-xs text-slate-300">
                        <span className="font-semibold text-cyan-300">What to do: </span>
                        {info.hint}
                      </div>

                      {showTechDetails && (
                        <div className="pt-2 border-t border-slate-800/80 flex flex-wrap gap-2 text-[10px] text-slate-400">
                          <span className="px-2 py-0.5 rounded bg-slate-900 border border-slate-800">
                            Score: <strong className="text-slate-200">{d.score.toFixed(1)}/{d.min_confidence.toFixed(0)}</strong>
                          </span>
                          <span className="px-2 py-0.5 rounded bg-slate-900 border border-slate-800">
                            Trend: <strong className="text-slate-200">{d.market_trend}</strong>
                          </span>
                          <span className="px-2 py-0.5 rounded bg-slate-900 border border-slate-800">
                            Bias: <strong className="text-slate-200">{d.direction_bias}</strong>
                          </span>
                          <span className="px-2 py-0.5 rounded bg-slate-900 border border-slate-800">
                            ADX: <strong className="text-slate-200">{d.adx_14.toFixed(1)}</strong> (min 18)
                          </span>
                          <span className="px-2 py-0.5 rounded bg-slate-900 border border-slate-800">
                            RSI: <strong className="text-slate-200">{d.rsi_14.toFixed(1)}</strong>
                          </span>
                          <span className="px-2 py-0.5 rounded bg-slate-900 border border-slate-800">
                            Bars: <strong className="text-slate-200">{d.bars_count}</strong> (min 55)
                          </span>
                          <span className="px-2 py-0.5 rounded bg-slate-900 border border-slate-800">
                            Candle: <strong className="text-slate-200">{d.bar_progress_pct}%</strong>
                          </span>
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        ) : (
          <div className={`grid gap-4 ${visibleSignals.length === 1 ? "grid-cols-1" : "grid-cols-1 md:grid-cols-2"}`}>
            {visibleSignals.map((sig) => {
              const remainingMs = Math.max(0, sig.expiresAtMs - nowMs);
              const isUp = sig.action === "UP";
              const isConfirmed = sig.status === "CONFIRMED";

              let guidanceText = "";
              if (sig.isWeekendClosedPair) {
                guidanceText =
                  "The Gold market is closed over the weekend. Only treat this as a test signal.";
              } else if (!isConfirmed) {
                guidanceText =
                  sig.entryPrice !== null
                    ? `Possible ${isUp ? "UP (Buy)" : "DOWN (Sell)"} trade forming near $${formatPrice(sig.entryPrice)}. Wait for the candle to close before entering.`
                    : `Possible ${isUp ? "UP (Buy)" : "DOWN (Sell)"} trade forming. Wait for the candle to close before entering.`;
              } else if (isUp) {
                guidanceText =
                  sig.entryPrice !== null
                    ? `Ready! Place an UP (Buy / Call) trade near $${formatPrice(sig.entryPrice)} before time runs out.`
                    : "Ready! Place an UP (Buy / Call) trade before time runs out.";
              } else {
                guidanceText =
                  sig.entryPrice !== null
                    ? `Ready! Place a DOWN (Sell / Put) trade near $${formatPrice(sig.entryPrice)} before time runs out.`
                    : "Ready! Place a DOWN (Sell / Put) trade before time runs out.";
              }

              return (
                <div
                  key={sig.key}
                  className={`rounded-xl border p-5 transition bg-[#0c1322] ${
                    isConfirmed
                      ? isUp
                        ? "border-emerald-500/50"
                        : "border-rose-500/50"
                      : "border-amber-500/30"
                  }`}
                >
                  <div className="flex items-start justify-between gap-3">
                    <div>
                      <div className="flex items-center gap-2 flex-wrap">
                        <h2 className="text-base font-bold text-white tracking-wide">
                          {sig.assetLabel}
                        </h2>
                        <span
                          className={`text-[10px] px-2 py-0.5 rounded-full font-semibold border ${
                            isConfirmed
                              ? "bg-emerald-500/15 text-emerald-300 border-emerald-500/30"
                              : "bg-amber-500/15 text-amber-300 border-amber-500/30"
                          }`}
                        >
                          {isConfirmed ? "Ready — Confirmed" : "Getting Ready"}
                        </span>
                      </div>
                      <div className="text-xs text-slate-400 mt-1.5 flex flex-wrap gap-x-3 gap-y-1">
                        <span>
                          Time: <strong className="text-slate-200">{timeframeFriendlyLabel(sig.timeframe)}</strong>
                        </span>
                        {sig.score !== null && (
                          <span>
                            Strength: <strong className="text-slate-200">{sig.score}/100</strong>
                          </span>
                        )}
                        {sig.entryPrice !== null && (
                          <span>
                            Entry Price: <strong className="text-cyan-300">${formatPrice(sig.entryPrice)}</strong>
                          </span>
                        )}
                      </div>
                    </div>

                    <div
                      className={`px-3.5 py-1.5 rounded-lg text-sm font-extrabold tracking-wide ${
                        isUp
                          ? "bg-emerald-500/15 text-emerald-300 border border-emerald-500/40"
                          : "bg-rose-500/15 text-rose-300 border border-rose-500/40"
                      }`}
                    >
                      {isUp ? "▲ UP" : "▼ DOWN"}
                    </div>
                  </div>

                  <div className="mt-4 pt-3 border-t border-slate-800/90 grid grid-cols-3 gap-2 text-xs">
                    <div>
                      <div className="text-slate-500">Started</div>
                      <div className="font-semibold text-slate-200 mt-0.5 tabular-nums">
                        {formatClock(sig.generatedAtMs)}
                      </div>
                    </div>
                    <div>
                      <div className="text-slate-500">Valid Until</div>
                      <div className="font-semibold text-slate-200 mt-0.5 tabular-nums">
                        {formatClock(sig.expiresAtMs)}
                      </div>
                    </div>
                    <div className="text-right">
                      <div className="text-slate-500">Time Left</div>
                      <div
                        className={`font-bold mt-0.5 tabular-nums ${
                          remainingMs <= 10000 ? "text-amber-300" : "text-emerald-300"
                        }`}
                      >
                        {formatCountdown(remainingMs)}
                      </div>
                    </div>
                  </div>

                  <div
                    className={`mt-3 rounded-lg p-3 text-xs leading-relaxed ${
                      isUp
                        ? "bg-emerald-950/30 border border-emerald-500/25 text-emerald-100"
                        : "bg-rose-950/30 border border-rose-500/25 text-rose-100"
                    }`}
                  >
                    <span className="font-semibold">What to do: </span>
                    {guidanceText}
                  </div>

                  {sig.reasons.length > 0 && (
                    <div className="mt-2.5 flex flex-wrap gap-1.5">
                      {sig.reasons.map((r, idx) => (
                        <span
                          key={idx}
                          className="text-[11px] px-2.5 py-0.5 rounded-full bg-slate-800/80 text-slate-300 border border-slate-700/70"
                        >
                          {friendlyReason(r)}
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
