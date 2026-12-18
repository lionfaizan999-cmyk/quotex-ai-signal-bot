import React, { useEffect, useMemo, useState } from "react";

type SignalDirection = "UP" | "DOWN" | "CALL" | "PUT" | string;

interface RawSignal {
  id?: string | number;
  symbol?: string;
  pair?: string;
  asset?: string;
  name?: string;
  direction?: SignalDirection;
  signal?: SignalDirection;
  side?: SignalDirection;
  timeframe?: string;
  tf?: string;
  score?: number;
  confidence?: number;
  entry?: number | string;
  entry_price?: number | string;
  price?: number | string;
  created_at?: string | number;
  timestamp?: string | number;
  time?: string | number;
  expires_at?: string | number;
  expiry_time?: string | number;
  expiry_seconds?: number;
  duration_seconds?: number;
  market_open?: boolean;
  is_market_open?: boolean;
}

interface NormalizedSignal {
  key: string;
  assetLabel: string;
  symbol: string;
  action: "UP" | "DOWN";
  timeframe: string;
  score: number | null;
  entryPrice: number | null;
  generatedAtMs: number;
  expiresAtMs: number;
  isWeekendClosedPair: boolean;
}

const DEFAULT_API_URL = "https://quotex-ai-signal-bot-yjtp.onrender.com";

function getApiBase(): string {
  const envUrl = (import.meta.env.VITE_API_URL as string | undefined)?.trim();
  const base = envUrl && envUrl.length > 0 ? envUrl : DEFAULT_API_URL;
  return base.replace(/\/+$/, "");
}

function getWsBase(apiBase: string): string {
  if (apiBase.startsWith("https://")) {
    return `wss://${apiBase.slice("https://".length)}`;
  }
  if (apiBase.startsWith("http://")) {
    return `ws://${apiBase.slice("http://".length)}`;
  }
  return apiBase;
}

const API_BASE = getApiBase();
const WS_BASE = getWsBase(API_BASE);

function parseEpochMs(value: unknown): number | null {
  if (typeof value === "number" && Number.isFinite(value)) {
    return value < 1e12 ? value * 1000 : value;
  }
  if (typeof value === "string" && value.trim() !== "") {
    const num = Number(value);
    if (Number.isFinite(num)) {
      return num < 1e12 ? num * 1000 : num;
    }
    const parsed = Date.parse(value);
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
  const match = upper.match(/(\d+)\s*(S|M|H)/);
  if (match) {
    const val = Number(match[1]);
    if (match[2] === "S") return val;
    if (match[2] === "M") return val * 60;
    if (match[2] === "H") return val * 3600;
  }
  return 180;
}

function isWeekendClosed(symbol: string, nowMs: number): boolean {
  const upper = symbol.toUpperCase();
  if (upper.includes("BTC") || upper.includes("ETH") || upper.includes("CRYPTO")) {
    return false;
  }
  const day = new Date(nowMs).getUTCDay();
  return day === 6 || (day === 0 && new Date(nowMs).getUTCHours() < 21);
}

function normalizeSignal(raw: RawSignal, fallbackIndex: number): NormalizedSignal | null {
  const rawSym = (raw.symbol || raw.pair || raw.asset || raw.name || "").trim();
  const rawDir = (raw.direction || raw.signal || raw.side || "").toString().toUpperCase().trim();
  if (!rawSym && !rawDir) return null;

  const action: "UP" | "DOWN" =
    rawDir.includes("DOWN") || rawDir.includes("PUT") || rawDir.includes("SELL")
      ? "DOWN"
      : "UP";

  const tf = (raw.timeframe || raw.tf || "M3").toString().toUpperCase();
  const now = Date.now();

  const generatedAtMs =
    parseEpochMs(raw.created_at) ??
    parseEpochMs(raw.timestamp) ??
    parseEpochMs(raw.time) ??
    now;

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

  const scoreVal =
    typeof raw.score === "number"
      ? raw.score
      : typeof raw.confidence === "number"
      ? raw.confidence
      : null;

  const entryRaw = raw.entry ?? raw.entry_price ?? raw.price;
  const entryNum = entryRaw !== undefined && entryRaw !== null ? Number(entryRaw) : NaN;
  const entryPrice = Number.isFinite(entryNum) ? entryNum : null;

  const displayName =
    raw.name && !raw.name.includes("/") ? `${raw.name} (${rawSym || "PAIR"})` : rawSym || "UNKNOWN";

  return {
    key: String(raw.id ?? `${rawSym}-${tf}-${generatedAtMs}-${fallbackIndex}`),
    assetLabel: displayName,
    symbol: rawSym || displayName,
    action,
    timeframe: tf,
    score: scoreVal !== null ? Math.round(scoreVal) : null,
    entryPrice,
    generatedAtMs,
    expiresAtMs,
    isWeekendClosedPair: isWeekendClosed(rawSym || displayName, now),
  };
}

function formatClock(ms: number): string {
  return new Date(ms).toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

function formatCountdown(remainingMs: number): string {
  if (remainingMs <= 0) return "EXPIRED";
  const totalSec = Math.ceil(remainingMs / 1000);
  const mins = Math.floor(totalSec / 60);
  const secs = totalSec % 60;
  return mins > 0 ? `${mins}m ${secs.toString().padStart(2, "0")}s` : `${secs}s`;
}

export default function App() {
  const [signals, setSignals] = useState<NormalizedSignal[]>([]);
  const [feedMode, setFeedMode] = useState<"LIVE_WS" | "POLLING" | "DISCONNECTED">("POLLING");
  const [nowMs, setNowMs] = useState<number>(() => Date.now());
  const [showExpired, setShowExpired] = useState<boolean>(true);

  useEffect(() => {
    const timer = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);

  const mergeIncoming = (payload: unknown) => {
    const list: RawSignal[] = Array.isArray(payload)
      ? payload
      : payload && typeof payload === "object" && Array.isArray((payload as { signals?: unknown }).signals)
      ? (payload as { signals: RawSignal[] }).signals
      : payload && typeof payload === "object" && Array.isArray((payload as { data?: unknown }).data)
      ? (payload as { data: RawSignal[] }).data
      : payload && typeof payload === "object"
      ? [payload as RawSignal]
      : [];

    const normalized = list
      .map((item, idx) => normalizeSignal(item, idx))
      .filter((s): s is NormalizedSignal => s !== null);

    if (normalized.length === 0) return;

    setSignals((prev) => {
      const map = new Map<string, NormalizedSignal>();
      for (const s of prev) {
        map.set(`${s.symbol}-${s.timeframe}`, s);
      }
      for (const s of normalized) {
        map.set(`${s.symbol}-${s.timeframe}`, s);
      }
      return Array.from(map.values()).sort((a, b) => b.generatedAtMs - a.generatedAtMs);
    });
  };

  useEffect(() => {
    let active = true;

    const loadActiveSignals = async () => {
      try {
        const res = await fetch(`${API_BASE}/api/signals/active`);
        if (res.ok && active) {
          const data = await res.json();
          mergeIncoming(data);
        }
      } catch {
        // Ignore transient fetch errors while WS is connecting
      }
    };

    loadActiveSignals();
    const pollId = window.setInterval(loadActiveSignals, 5000);

    let ws: WebSocket | null = null;
    try {
      ws = new WebSocket(`${WS_BASE}/ws/signals`);
      ws.onopen = () => {
        if (active) setFeedMode("LIVE_WS");
      };
      ws.onmessage = (event) => {
        if (!active) return;
        try {
          const parsed = JSON.parse(event.data);
          mergeIncoming(parsed);
        } catch {
          // Ignore non-JSON ping frames
        }
      };
      ws.onerror = () => {
        if (active) setFeedMode("POLLING");
      };
      ws.onclose = () => {
        if (active) setFeedMode("POLLING");
      };
    } catch {
      setFeedMode("POLLING");
    }

    return () => {
      active = false;
      window.clearInterval(pollId);
      if (ws) ws.close();
    };
  }, []);

  const visibleSignals = useMemo(() => {
    return signals.filter((s) => showExpired || s.expiresAtMs > nowMs);
  }, [signals, showExpired, nowMs]);

  return (
    <div className="min-h-screen bg-[#070b14] text-slate-100 p-6 font-sans">
      <div className="max-w-6xl mx-auto space-y-6">
        <div className="flex flex-wrap items-center justify-between gap-4 border-b border-slate-800 pb-4">
          <div>
            <h1 className="text-xl font-bold tracking-wide text-white flex items-center gap-2">
              <span className="text-cyan-400">~</span> QUOTEX AI SIGNAL ENGINE (SIGNAL-ONLY)
            </h1>
            <p className="text-xs text-slate-400 mt-1">
              Verify signal timing, remaining validity, and live price context before taking any trade.
            </p>
          </div>

          <div className="flex items-center gap-3">
            <button
              onClick={() => setShowExpired((prev) => !prev)}
              className="px-3 py-1.5 rounded-lg text-xs font-medium bg-slate-800 hover:bg-slate-700 text-slate-200 border border-slate-700 transition"
            >
              {showExpired ? "Hide Expired" : "Show Expired"}
            </button>

            <div className="px-3 py-1.5 rounded-full text-xs font-semibold bg-emerald-500/10 text-emerald-300 border border-emerald-500/30">
              FEED: {feedMode}
            </div>
          </div>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-3 gap-3 text-xs bg-slate-900/70 border border-slate-800 rounded-xl p-4">
          <div>
            <span className="font-semibold text-cyan-400">1. UP vs. DOWN Setup:</span>{" "}
            While the timer is active and price is near <span className="text-white font-medium">ENTRY</span>, look for{" "}
            <span className="text-emerald-400 font-semibold">UP</span> (Call/Buy) or{" "}
            <span className="text-rose-400 font-semibold">DOWN</span> (Put/Sell) confirmation on your chart.
          </div>
          <div>
            <span className="font-semibold text-amber-400">2. When to Skip:</span>{" "}
            Avoid entries once a signal is <span className="text-rose-400 font-semibold">EXPIRED</span> or if live price has already moved far past the entry level.
          </div>
          <div>
            <span className="font-semibold text-purple-400">3. Weekend Market Hours:</span>{" "}
            Crypto (<span className="text-white">BTC/USD</span>) trades 24/7, whereas Forex and Gold markets are closed on weekends.
          </div>
        </div>

        {visibleSignals.length === 0 ? (
          <div className="bg-slate-900/60 border border-slate-800 rounded-xl p-8 text-center text-slate-400 text-sm">
            Waiting for live market signals meeting your confidence threshold...
          </div>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            {visibleSignals.map((sig) => {
              const remainingMs = sig.expiresAtMs - nowMs;
              const isExpired = remainingMs <= 0;
              const isUp = sig.action === "UP";

              let guidanceText = "";
              if (isExpired) {
                guidanceText = "This signal has expired. Do not enter a new trade on it.";
              } else if (sig.isWeekendClosedPair) {
                guidanceText =
                  "Forex/Gold markets are closed over the weekend. Treat this as a cached or test signal and verify live chart availability first.";
              } else if (isUp) {
                guidanceText =
                  sig.entryPrice !== null
                    ? `Look for an UP (Call) setup near ${sig.entryPrice} with bullish support or pullback confirmation.`
                    : "Look for an UP (Call) setup with bullish confirmation on the live chart.";
              } else {
                guidanceText =
                  sig.entryPrice !== null
                    ? `Look for a DOWN (Put) setup near ${sig.entryPrice} with bearish resistance or rejection confirmation.`
                    : "Look for a DOWN (Put) setup with bearish confirmation on the live chart.";
              }

              return (
                <div
                  key={sig.key}
                  className={`rounded-xl border p-5 transition ${
                    isExpired
                      ? "bg-slate-900/40 border-slate-800/80 opacity-65"
                      : "bg-[#0c1322] border-slate-800 hover:border-slate-700"
                  }`}
                >
                  <div className="flex items-start justify-between gap-3">
                    <div>
                      <div className="flex items-center gap-2 flex-wrap">
                        <h2 className="text-base font-bold text-white tracking-wide">
                          {sig.assetLabel}
                        </h2>
                        {sig.isWeekendClosedPair && (
                          <span className="text-[10px] px-2 py-0.5 rounded bg-amber-500/15 text-amber-300 border border-amber-500/30 font-medium">
                            WEEKEND / MARKET CLOSED
                          </span>
                        )}
                      </div>
                      <div className="text-xs text-slate-400 mt-1 flex flex-wrap gap-x-3 gap-y-1">
                        <span>
                          TF: <strong className="text-slate-200">{sig.timeframe}</strong>
                        </span>
                        {sig.score !== null && (
                          <span>
                            SCORE: <strong className="text-slate-200">{sig.score}/100</strong>
                          </span>
                        )}
                        {sig.entryPrice !== null && (
                          <span>
                            ENTRY: <strong className="text-cyan-300">{sig.entryPrice}</strong>
                          </span>
                        )}
                      </div>
                    </div>

                    <div
                      className={`px-3 py-1 rounded-md text-xs font-extrabold tracking-wider ${
                        isUp
                          ? "bg-emerald-500/15 text-emerald-400 border border-emerald-500/30"
                          : "bg-rose-500/15 text-rose-400 border border-rose-500/30"
                      }`}
                    >
                      {sig.action}
                    </div>
                  </div>

                  <div className="mt-4 pt-3 border-t border-slate-800/90 grid grid-cols-3 gap-2 text-xs">
                    <div>
                      <div className="text-slate-500">Signal Time</div>
                      <div className="font-semibold text-slate-200 mt-0.5">
                        {formatClock(sig.generatedAtMs)}
                      </div>
                    </div>
                    <div>
                      <div className="text-slate-500">Valid Till</div>
                      <div className="font-semibold text-slate-200 mt-0.5">
                        {formatClock(sig.expiresAtMs)}
                      </div>
                    </div>
                    <div className="text-right">
                      <div className="text-slate-500">Remaining</div>
                      <div
                        className={`font-bold mt-0.5 ${
                          isExpired ? "text-rose-400" : "text-emerald-400"
                        }`}
                      >
                        {formatCountdown(remainingMs)}
                      </div>
                    </div>
                  </div>

                  <div
                    className={`mt-3 rounded-lg p-3 text-xs leading-relaxed ${
                      isExpired
                        ? "bg-slate-800/60 text-slate-400"
                        : isUp
                        ? "bg-emerald-950/30 border border-emerald-500/20 text-emerald-200"
                        : "bg-rose-950/30 border border-rose-500/20 text-rose-200"
                    }`}
                  >
                    <span className="font-semibold">Action: </span>
                    {guidanceText}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
