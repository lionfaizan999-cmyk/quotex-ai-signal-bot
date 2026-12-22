export type SignalDirection = 'UP' | 'DOWN';
export type SignalStatus = 'DEVELOPING' | 'CONFIRMED' | 'INVALIDATED' | 'EXPIRED' | string;

export interface AssetInfo {
  symbol: string;
  twelve_data_symbol: string;
  display_name: string;
  category: string;
  is_otc: boolean;
  pip_precision: number;
  available: boolean;
  unavailable_reason?: string;
}

export interface CandleData {
  time: number;
  open: number;
  high: number;
  low: number;
  close: number;
}

export interface TradingSignal {
  id: string;
  symbol: string;
  display_name: string;
  category: string;
  is_otc: boolean;
  timeframe: string;
  direction: SignalDirection;
  status: SignalStatus;
  confidence_score: number;
  score_type: 'CALIBRATED_PROBABILITY' | 'INDICATOR_CONFLUENCE';
  market_trend: string;
  entry_reference: number;
  expiry_seconds: number;
  suggested_entry_window: string;
  generated_at: string;
  data_age_ms: number;
  signal_age_seconds: number;
  reasons: string[];
  result: string;
  net_pnl_units: number;
  rank_score: number;
}

export interface SignalDiagnostic {
  symbol: string;
  timeframe: string;
  code: string;
  market_trend: string;
  direction_bias: string;
  score: number;
  min_confidence: number;
  adx_14: number;
  rsi_14: number;
  bars_count: number;
  bar_progress_pct: number;
}

export interface SystemHealth {
  server_time?: string | number;
  market_open?: boolean;
  market_data_status?: string;
  feed_latency_ms?: number;
  rate_limited?: boolean;
  rate_limit_retry_after_seconds?: number;
  rate_limit_message?: string;
  last_error?: string | null;
}
