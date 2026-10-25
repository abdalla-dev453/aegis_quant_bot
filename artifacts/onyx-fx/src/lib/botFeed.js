/**
 * lib/botFeed.js
 * -----------------------------------------------------------------------
 * API client + single source of truth for "what shape does bot data come
 * in as". Mirrors server/models.py exactly — if a field changes there,
 * change it here (and only here).
 *
 * All endpoints are served by the Python bot's FastAPI bridge:
 *   GET /api/account      -> AccountState
 *   GET /api/risk         -> RiskState
 *   GET /api/performance  -> PerformanceState
 *   GET /api/confluence   -> ConfluenceState
 *   GET /api/calendar     -> CalendarState
 *   GET /api/positions    -> Position[]
 *   GET /api/equity-curve -> EquityPoint[]
 *   GET /api/price-series -> PricePoint[]
 *   GET /api/logs         -> LogEntry[]
 */

const rawFeedBase = (import.meta.env?.VITE_API_BASE ?? "").trim().replace(/\/+$/, "");
const API_BASE = rawFeedBase;
const getApiToken = () => window.sessionStorage.getItem("onyx-api-token") || "";

// Symbols come from the server (TRADING_SYMBOLS in config.py) inside the
// /api/price-series and /api/positions payloads — no client-side list.

/** Shared request wrapper: JSON, timeout, and normalized error handling. */
async function apiRequest(
  path,
  { method = "GET", body, timeoutMs = 5000 } = {},
) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  const API_TOKEN = getApiToken();
  try {
    const res = await fetch(`${API_BASE}${path}`, {
      method,
      headers: {
        Accept: "application/json",
        ...(API_TOKEN ? { "X-API-Key": API_TOKEN } : {}),
      },
      ...(body === undefined
        ? {}
        : {
            body: JSON.stringify(body),
            headers: {
              Accept: "application/json",
              "Content-Type": "application/json",
              ...(API_TOKEN ? { "X-API-Key": API_TOKEN } : {}),
            },
          }),
      signal: controller.signal,
    });
    const contentType = res.headers.get("content-type") || "";
    if (!contentType.includes("application/json")) {
      const error = new Error(`API ${path} returned non-JSON response (${contentType || "empty"})`);
      error.status = res.status;
      throw error;
    }
    const payload = await res.json().catch(() => ({}));
    if (!res.ok) {
      const detail = payload.detail;
      const error = new Error(
        typeof detail === "string" ? detail : detail ? JSON.stringify(detail) : `API ${path} failed: HTTP ${res.status}`,
      );
      error.status = res.status;
      error.payload = payload;
      throw error;
    }
    return payload;
  } finally {
    clearTimeout(timer);
  }
}

async function apiGet(path, options) {
  return apiRequest(path, options);
}

// ---------------------------------------------------------------------------
// Coercion helpers — a partial/NaN payload must never crash the UI.
// ---------------------------------------------------------------------------

const num = (v, fallback = 0) => {
  const n = Number(v);
  return Number.isFinite(n) ? n : fallback;
};

const clamp1 = (v) => Math.max(-1, Math.min(1, num(v)));

// ---------------------------------------------------------------------------
// Typed accessors — each returns the exact shape in server/models.py.
// ---------------------------------------------------------------------------

export async function fetchAccount() {
  const d = await apiGet("/api/account");
  return {
    netEquity: num(d.netEquity),
    balance: num(d.balance),
    todaysPnl: num(d.todaysPnl),
    freeMargin: num(d.freeMargin),
    marginLevel: num(d.marginLevel),
    login: String(d.login ?? ""),
    server: String(d.server ?? ""),
    currency: String(d.currency ?? ""),
    leverage: Math.max(0, Math.trunc(num(d.leverage))),
    tradeMode: num(d.tradeMode),
    marginMode: num(d.marginMode),
    tradeAllowed: Boolean(d.tradeAllowed),
    expertAllowed: Boolean(d.expertAllowed),
  };
}

export async function fetchRisk() {
  const d = await apiGet("/api/risk");
  return {
    drawdownPct: num(d.drawdownPct),
    maxDrawdownCeilingPct: num(d.maxDrawdownCeilingPct, 5.0),
    dailyLossCeilingPct: num(d.dailyLossCeilingPct, 4.0),
    marginUtilizedPct: num(d.marginUtilizedPct),
    openPositions: Math.max(0, Math.trunc(num(d.openPositions))),
    maxPositionsPerSymbol: Math.max(0, Math.trunc(num(d.maxPositionsPerSymbol))),
    maxSymbolRiskPct: num(d.maxSymbolRiskPct),
    tradesToday: Math.max(0, Math.trunc(num(d.tradesToday))),
    maxTradesPerDay: Math.max(0, Math.trunc(num(d.maxTradesPerDay))),
    consecutiveLosses: Math.max(0, Math.trunc(num(d.consecutiveLosses))),
    maxConsecutiveLosses: Math.max(0, Math.trunc(num(d.maxConsecutiveLosses))),
    consecutiveLossHalted: Boolean(d.consecutiveLossHalted),
    peakDrawdownHalted: Boolean(d.peakDrawdownHalted),
    dailyLossHalted: Boolean(d.dailyLossHalted),
    weeklyLossHalted: Boolean(d.weeklyLossHalted),
    riskPerTradePct: d.riskPerTradePct != null ? num(d.riskPerTradePct) : null,
  };
}

export function resetPeakDrawdownGuard() {
  return apiRequest("/api/risk/reset-peak-drawdown", { method: "POST" });
}

export function resetConsecutiveLossGuard(evidence) {
  return apiRequest("/api/risk/reset-consecutive-losses", {
    method: "POST",
    body: { evidence },
  });
}

export function closeBotPositions() {
  return apiRequest("/api/positions/close-all", { method: "POST", timeoutMs: 15000 });
}

export function flattenEntireAccount() {
  return apiRequest("/api/account/flatten", {
    method: "POST",
    body: { confirmation: "CLOSE ENTIRE ACCOUNT" },
    timeoutMs: 60000,
  });
}

export async function fetchPerformance() {
  const d = await apiGet("/api/performance");
  return {
    winRatePct: num(d.winRatePct),
    profitFactor: num(d.profitFactor),
    totalTrades: Math.max(0, Math.trunc(num(d.totalTrades))),
    avgWin: num(d.avgWin),
    avgLoss: num(d.avgLoss),
  };
}

export async function fetchConfluence() {
  const d = await apiGet("/api/confluence");
  return {
    composite: clamp1(d.composite),
    label: typeof d.label === "string" ? d.label : "NEUTRAL",
    technical: clamp1(d.technical),
    sentiment: clamp1(d.sentiment),
    momentum: clamp1(d.momentum),
  };
}

export async function fetchCalendar() {
  const d = await apiGet("/api/calendar");
  return {
    autoHaltActive: Boolean(d.autoHaltActive),
    autoHaltEtaSeconds: Math.max(0, Math.trunc(num(d.autoHaltEtaSeconds))),
    nextEvent: d.nextEvent
      ? {
          name: String(d.nextEvent.name ?? "Unknown"),
          currency: String(d.nextEvent.currency ?? ""),
          impact: String(d.nextEvent.impact ?? "LOW"),
          timeUtc: String(d.nextEvent.timeUtc ?? "--:--"),
          minutesAway: num(d.nextEvent.minutesAway),
        }
      : null,
  };
}

export async function fetchPositions() {
  const rows = await apiGet("/api/positions");
  if (!Array.isArray(rows)) return [];
  return rows.map((d) => ({
    ticket: String(d.ticket ?? ""),
    symbol: String(d.symbol ?? ""),
    type: d.type === "SELL" ? "SELL" : "BUY",
    lot: num(d.lot),
    entry: num(d.entry),
    sl: num(d.sl),
    tp: num(d.tp),
    trailing: Boolean(d.trailing),
    current: num(d.current),
    pnl: num(d.pnl),
    digits: Number.isFinite(Number(d.digits)) ? Number(d.digits) : undefined,
  }));
}

export async function fetchEquityCurve() {
  const rows = await apiGet("/api/equity-curve");
  if (!Array.isArray(rows)) return [];
  return rows.map((d) => ({ date: String(d.date), equity: num(d.equity) }));
}

export async function fetchPriceSeries() {
  const payload = await apiGet("/api/price-series");
  // Contract: { symbol: string, points: PricePoint[] }
  const rows = Array.isArray(payload) ? payload : payload?.points;
  const points = Array.isArray(rows)
    ? rows.map((d) => ({
        time: String(d.time),
        price: num(d.price),
        ema50: num(d.ema50),
        ema200: num(d.ema200),
      }))
    : [];
  return {
    symbol: Array.isArray(payload) ? "" : String(payload?.symbol ?? ""),
    points,
  };
}

export async function fetchLogs() {
  const rows = await apiGet("/api/logs");
  if (!Array.isArray(rows)) return [];
  return rows.map((d) => ({
    id: String(d.id ?? `${Date.now()}-${Math.random()}`),
    time: String(d.time ?? ""),
    level: ["INFO", "WARN", "ERROR"].includes(d.level) ? d.level : "INFO",
    message: String(d.message ?? ""),
  }));
}

export async function fetchSettings() {
  const d = await apiGet("/api/settings");
  return {
    credentialsConfigured: Boolean(d.credentialsConfigured),
    aiConfigured: Boolean(d.aiConfigured),
    tradingMode: String(d.tradingMode ?? "UNKNOWN").toUpperCase(),
    symbols: Array.isArray(d.symbols) ? d.symbols.map(String) : [],
    timeframeTrigger: String(d.timeframeTrigger ?? "H1"),
    timeframeBias: String(d.timeframeBias ?? "H4"),
    riskPerTradePct: num(d.riskPerTradePct),
    atrStopMultiplier: num(d.atrStopMultiplier),
    atrTakeProfitMultiplier: num(d.atrTakeProfitMultiplier),
    maxConcurrentPositions: Math.max(
      0,
      Math.trunc(num(d.maxConcurrentPositions)),
    ),
    maxTickAgeSeconds: Math.max(1, Math.trunc(num(d.maxTickAgeSeconds, 60))),
    minFreeDiskGb: Math.max(0.1, num(d.minFreeDiskGb, 5.0)),
    magicNumber: String(d.magicNumber ?? ""),
  };
}

export function saveCredentials(credentials) {
  return apiRequest("/api/settings/credentials", {
    method: "POST",
    body: credentials,
    timeoutMs: 10000,
  });
}

export async function fetchControl() {
  const d = await apiGet("/api/control");
  return {
    status: String(d.status ?? "RUNNING"),
    entriesAllowed: Boolean(d.entriesAllowed),
    managementAllowed: Boolean(d.managementAllowed),
    reason: d.reason ?? null,
    source: String(d.source ?? "STARTUP"),
    changedAt: String(d.changedAt ?? ""),
    revision: Number.isFinite(Number(d.revision)) ? Number(d.revision) : 0,
  };
}

export async function fetchRecovery() {
  return apiGet("/api/recovery");
}

export async function fetchHealth() {
  try {
    return await apiGet("/api/health");
  } catch (error) {
    if (error.payload && typeof error.payload === "object") return error.payload;
    throw error;
  }
}

export function acknowledgeBrokerRecovery(evidence) {
  return apiRequest("/api/recovery/acknowledge", {
    method: "POST",
    body: { evidence },
    timeoutMs: 10000,
  });
}

export async function setControl(status, reason) {
  return apiRequest("/api/control", {
    method: "POST",
    body: { status, reason: reason ?? null, source: "UI" },
    timeoutMs: 10000,
  });
}

export async function fetchProposals() {
  const rows = await apiGet("/api/proposals");
  if (!Array.isArray(rows)) return [];
  return rows.map((d) => ({
    symbol: String(d.symbol ?? ""),
    action: String(d.action ?? "HOLD"),
    volume: num(d.volume),
    stop_loss: num(d.stop_loss),
    take_profit: num(d.take_profit),
    confidence_score: num(d.confidence_score),
    reasoning: String(d.reasoning ?? ""),
    status: String(d.status ?? "received"),
    blocked_by: d.blocked_by ? String(d.blocked_by) : null,
    signal_reason: d.signal_reason ? String(d.signal_reason) : null,
    candle_time: String(d.candle_time ?? ""),
  }));
}

export async function fetchOrders() {
  const rows = await apiGet("/api/orders");
  if (!Array.isArray(rows)) return [];
  return rows.map((d) => ({
    ticket: String(d.ticket ?? ""),
    symbol: String(d.symbol ?? ""),
    direction: String(d.direction ?? ""),
    fill_price: num(d.fill_price),
    volume: num(d.volume),
    sl: num(d.sl),
    tp: num(d.tp),
    atr: num(d.atr),
    reason: String(d.reason ?? ""),
    pnl: num(d.pnl),
    status: String(d.status ?? "filled"),
  }));
}

export async function fetchTradeAnalysis() {
  const d = await apiGet("/api/trade-analysis");
  const summary = d.summary ?? { totalTrades: 0, netPnl: 0.0 };
  return {
    summary: {
      totalTrades: Math.max(0, Math.trunc(num(summary.totalTrades))),
      netPnl: num(summary.netPnl),
    },
    recentTrades: Array.isArray(d.recentTrades) ? d.recentTrades : [],
  };
}

/**
 * Format a price with the correct decimal precision for a symbol.
 * Prefers server-provided digits; falls back to a broker-neutral heuristic.
 */
export function formatPrice(symbol, value, digits) {
  const d =
    digits ?? (symbol === "XAUUSD" ? 2 : symbol.endsWith("JPY") ? 3 : 5);
  return num(value).toFixed(d);
}

// ---------------------------------------------------------------------------
// Advanced Features API Accessors
// ---------------------------------------------------------------------------

export async function fetchAdvancedAnalysisStatus() {
  const d = await apiGet("/api/advanced-analysis");
  return {
    enabled: d.enabled || {},
    config: d.config || {}
  };
}

export async function fetchSelfHealingStatus() {
  return await apiGet("/api/self-healing");
}

export async function fetchAdaptiveOptimizationStatus() {
  return await apiGet("/api/adaptive-optimization");
}

export async function runAdaptiveOptimization() {
  return await apiRequest("/api/adaptive-optimization/run", { method: "POST" });
}

export async function fetchPortfolioRiskStatus() {
  return await apiGet("/api/portfolio-risk");
}

export async function fetchSystemHealth() {
  return await apiGet("/api/system-health");
}
