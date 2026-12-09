"use client";

import { useEffect, useState } from "react";
import { format } from "date-fns";

type ConnectionStatus = "connected" | "disconnected" | "stale" | "unverified" | "loading" | "error";

interface GridPosition {
  ticket: number;
  position_id: number;
  symbol: string;
  side: "buy" | "sell";
  volume: number;
  entry_price: number;
  current_price: number | null;
  stop_loss: number | null;
  take_profit: number | null;
  profit: number | null;
  swap: number;
  commission: number;
  net_profit: number | null;
  opened_at: string;
  magic_number: number;
  comment: string;
  owner: "bot" | "manual" | "unknown";
  ai_signal: "buy" | "sell" | "hold" | null;
  ai_confidence: number | null;
  strategy_version: string | null;
}

interface GridOrder {
  ticket: number;
  symbol: string;
  order_type: "buy_limit" | "sell_limit" | "buy_stop" | "sell_stop" | "unknown";
  volume: number;
  price: number;
  stop_loss: number | null;
  take_profit: number | null;
  created_at: string;
  expires_at: string | null;
  magic_number: number;
  comment: string;
  owner: "bot" | "manual" | "unknown";
}

interface ConnectionInfo {
  status: ConnectionStatus;
  account_login: string | null;
  broker: string | null;
  server: string | null;
  mode: "demo" | "live" | "unknown";
  last_heartbeat_at: string | null;
  last_updated_at: string | null;
  data_age_seconds: number | null;
}

interface AccountInfo {
  balance: number | null;
  equity: number | null;
  margin: number | null;
  free_margin: number | null;
  margin_level: number | null;
  currency: string | null;
}

interface GridSummary {
  open_positions: number;
  pending_orders: number;
  total_volume: number;
  floating_profit: number | null;
  bot_positions: number;
  manual_positions: number;
}

interface GridResponse {
  connection: ConnectionInfo;
  account: AccountInfo;
  positions: GridPosition[];
  orders: GridOrder[];
  summary: GridSummary;
}

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "";
const API_TOKEN = process.env.NEXT_PUBLIC_API_TOKEN || "";

function formatPrice(price: number | null, digits = 5): string {
  if (price === null || price === undefined) return "—";
  return price.toFixed(digits);
}

function formatVolume(vol: number): string {
  return vol.toFixed(2);
}

function formatTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  try {
    return format(new Date(iso), "yyyy-MM-dd HH:mm:ss");
  } catch {
    return iso;
  }
}

function formatAge(seconds: number | null): string {
  if (seconds === null || seconds === undefined) return "—";
  if (seconds < 60) return `${seconds}s ago`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`;
  return `${Math.floor(seconds / 3600)}h ago`;
}

function getStatusBadge(status: ConnectionStatus) {
  const styles: Record<ConnectionStatus, { bg: string; text: string; label: string }> = {
    connected: { bg: "bg-[#10B981]/20", text: "text-[#10B981]", label: "Connected" },
    disconnected: { bg: "bg-[#EF4444]/20", text: "text-[#EF4444]", label: "Disconnected" },
    stale: { bg: "bg-[#F59E0B]/20", text: "text-[#F59E0B]", label: "Stale" },
    unverified: { bg: "bg-[#6366F1]/20", text: "text-[#6366F1]", label: "Unverified" },
    loading: { bg: "bg-[#94A3B8]/20", text: "text-[#94A3B8]", label: "Loading" },
    error: { bg: "bg-[#EF4444]/20", text: "text-[#EF4444]", label: "Error" },
  };
  const s = styles[status];
  return (
    <span className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-mono ${s.bg} ${s.text}`}>
      <span className="h-1.5 w-1.5 rounded-full" style={{ backgroundColor: s.text }} />
      {s.label}
    </span>
  );
}

function ProfitCell({ value, isNet = false }: { value: number | null; isNet?: boolean }) {
  if (value === null || value === undefined) return <span className="text-[#94A3B8]">—</span>;
  const color = value > 0 ? "text-[#10B981]" : value < 0 ? "text-[#EF4444]" : "text-[#94A3B8]";
  const sign = value > 0 ? "+" : "";
  return <span className={`font-mono tabular-nums ${color}`}>{sign}{value.toFixed(2)}</span>;
}

function SideBadge({ side }: { side: "buy" | "sell" }) {
  return (
    <span className={`inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-xs font-medium ${side === "buy" ? "bg-[#10B981]/20 text-[#10B981]" : "bg-[#EF4444]/20 text-[#EF4444]"}`}>
      {side.toUpperCase()}
    </span>
  );
}

function OwnerBadge({ owner }: { owner: "bot" | "manual" | "unknown" }) {
  const styles = {
    bot: "bg-[#3B82F6]/20 text-[#3B82F6]",
    manual: "bg-[#8B5CF6]/20 text-[#8B5CF6]",
    unknown: "bg-[#94A3B8]/20 text-[#94A3B8]",
  };
  return <span className={`inline-flex items-center px-1.5 py-0.5 rounded text-xs font-medium ${styles[owner]}`}>{owner.toUpperCase()}</span>;
}

function OrderTypeBadge({ type }: { type: string }) {
  const labels: Record<string, string> = {
    buy_limit: "Buy Limit",
    sell_limit: "Sell Limit",
    buy_stop: "Buy Stop",
    sell_stop: "Sell Stop",
    unknown: "Unknown",
  };
  return <span className="text-xs font-mono text-[#94A3B8]">{labels[type] || type}</span>;
}

export default function Terminal() {
  const [grid, setGrid] = useState<GridResponse | null>(null);
  const [status, setStatus] = useState<ConnectionStatus>("loading");
  const [error, setError] = useState<string | null>(null);
  const [lastFetch, setLastFetch] = useState<Date | null>(null);

  async function fetchGrid() {
    setStatus("loading");
    setError(null);
    try {
      const res = await fetch(`${API_BASE}/api/grid`, {
        headers: { "X-API-Key": API_TOKEN },
      });
      if (!res.ok) {
        if (res.status === 401) throw new Error("Unauthorized");
        if (res.status === 429) throw new Error("Rate limited");
        throw new Error(`HTTP ${res.status}`);
      }
      const data = await res.json();
      setGrid(data);
      setStatus(data.connection.status);
      setLastFetch(new Date());
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load grid");
      setStatus("error");
      setGrid(null);
    }
  }

  useEffect(() => {
    fetchGrid();
    const interval = setInterval(fetchGrid, 10000);
    return () => clearInterval(interval);
  }, []);

  if (status === "loading" && !grid) {
    return (
      <main className="flex min-h-screen flex-col p-6">
        <div className="w-full max-w-7xl mx-auto space-y-6">
          <div className="flex items-center justify-between">
            <div>
              <h1 className="text-xl font-bold tracking-tight text-[#F8FAFC]">AegisQuant Terminal</h1>
              <p className="text-xs text-[#94A3B8]">Live Trading Grid — Real MT5 Positions & Orders</p>
            </div>
            <div className="flex items-center gap-2">
              {getStatusBadge("loading")}
            </div>
          </div>
          <div className="space-y-4">
            {[1, 2, 3].map((i) => (
              <div key={i} className="rounded-lg border border-[#232734] bg-[#11131A] p-4 animate-pulse">
                <div className="h-4 w-1/4 bg-[#1E2230] rounded" />
              </div>
            ))}
          </div>
        </div>
      </main>
    );
  }

  const connection = grid?.connection;
  const account = grid?.account;
  const positions = grid?.positions || [];
  const orders = grid?.orders || [];
  const summary = grid?.summary;

  const isConnected = connection?.status === "connected";
  const isStale = connection?.status === "stale";
  const isDisconnected = connection?.status === "disconnected";
  const isUnverified = connection?.status === "unverified";

  return (
    <main className="flex min-h-screen flex-col p-6">
      <div className="w-full max-w-7xl mx-auto space-y-6">
        {/* Header */}
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4 border-b border-[#232734] pb-4">
          <div>
            <h1 className="text-xl font-bold tracking-tight text-[#F8FAFC]">AegisQuant Terminal</h1>
            <p className="text-xs text-[#94A3B8]">Live Trading Grid — Real MT5 Positions & Orders</p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {getStatusBadge(connection?.status || "disconnected")}
            {lastFetch && (
              <span className="text-xs text-[#94A3B8] font-mono">
                Updated: {format(lastFetch, "HH:mm:ss")}
              </span>
            )}
            <button
              onClick={fetchGrid}
              disabled={status === "loading"}
              className="inline-flex items-center gap-1.5 rounded border border-[#232734] bg-[#11131A] px-3 py-1.5 text-xs font-medium text-[#E2E8F0] hover:bg-[#1E2230] disabled:opacity-50"
            >
              <svg className="h-3.5 w-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                <path d="M23 4v6h-6" />
                <path d="M1 20v-6h6" />
                <path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15" />
              </svg>
              Refresh
            </button>
          </div>
        </div>

        {/* Connection Status Banner */}
        <div className="rounded-lg border p-4 bg-[#11131A]">
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
            <div>
              <p className="text-xs text-[#94A3B8]">Connection</p>
              <p className="text-sm font-mono text-[#F8FAFC]">
                {isConnected
                  ? "Connected — Live data"
                  : isStale
                  ? "Stale data — Entries blocked"
                  : isUnverified
                  ? "Unverified — Cannot confirm broker state"
                  : "Not connected"}
              </p>
            </div>
            <div>
              <p className="text-xs text-[#94A3B8]">Account</p>
              <p className="text-sm font-mono text-[#F8FAFC]">
                {connection?.account_login ? `#${connection.account_login}` : "—"}
              </p>
            </div>
            <div>
              <p className="text-xs text-[#94A3B8]">Broker / Server</p>
              <p className="text-sm font-mono text-[#F8FAFC] truncate">
                {connection?.broker && connection?.server
                  ? `${connection.broker} / ${connection.server}`
                  : connection?.server || "—"}
              </p>
            </div>
            <div>
              <p className="text-xs text-[#94A3B8]">Mode / Data Age</p>
              <p className="text-sm font-mono text-[#F8FAFC]">
                {connection?.mode?.toUpperCase() || "UNKNOWN"} · {formatAge(connection?.data_age_seconds ?? null)}
              </p>
            </div>
          </div>
        </div>

        {/* Account Summary */}
        {account && (
          <div className="rounded-lg border border-[#232734] bg-[#11131A] p-4">
            <h2 className="text-sm font-medium text-[#F8FAFC] mb-3">Account</h2>
            <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-4">
              <div>
                <p className="text-xs text-[#94A3B8]">Balance</p>
                <p className="font-mono text-[#F8FAFC]">{account.balance !== null ? `${account.balance.toFixed(2)} ${account.currency || ""}` : "—"}</p>
              </div>
              <div>
                <p className="text-xs text-[#94A3B8]">Equity</p>
                <p className="font-mono text-[#F8FAFC]">{account.equity !== null ? `${account.equity.toFixed(2)} ${account.currency || ""}` : "—"}</p>
              </div>
              <div>
                <p className="text-xs text-[#94A3B8]">Free Margin</p>
                <p className="font-mono text-[#F8FAFC]">{account.free_margin !== null ? `${account.free_margin.toFixed(2)}` : "—"}</p>
              </div>
              <div>
                <p className="text-xs text-[#94A3B8]">Margin Level</p>
                <p className="font-mono text-[#F8FAFC]">{account.margin_level !== null ? `${account.margin_level.toFixed(1)}%` : "—"}</p>
              </div>
              <div>
                <p className="text-xs text-[#94A3B8]">Floating P/L</p>
                <ProfitCell value={summary?.floating_profit ?? null} />
              </div>
              <div>
                <p className="text-xs text-[#94A3B8]">Total Volume</p>
                <p className="font-mono text-[#F8FAFC]">{summary?.total_volume.toFixed(2) ?? "—"}</p>
              </div>
            </div>
          </div>
        )}

        {/* Positions Grid */}
        <section className="rounded-lg border border-[#232734] bg-[#11131A]">
          <div className="border-b border-[#232734] px-4 py-3 flex items-center justify-between">
            <h2 className="text-sm font-medium text-[#F8FAFC]">Open Positions ({positions.length})</h2>
            <div className="flex items-center gap-2">
              <OwnerBadge owner="bot" />
              <OwnerBadge owner="manual" />
            </div>
          </div>

          {positions.length === 0 ? (
            <div className="p-8 text-center text-[#94A3B8]">
              {isDisconnected && <p>Not connected to MT5</p>}
              {isStale && <p>Stale data — positions unavailable</p>}
              {isUnverified && <p>Unverified — cannot confirm positions</p>}
              {isConnected && <p>No open positions</p>}
            </div>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="border-b border-[#232734] text-left text-xs text-[#94A3B8] uppercase tracking-wider">
                    <th className="p-3 font-mono">Symbol</th>
                    <th className="p-3">Side</th>
                    <th className="p-3 font-mono tabular-nums">Volume</th>
                    <th className="p-3 font-mono tabular-nums">Entry</th>
                    <th className="p-3 font-mono tabular-nums">Current</th>
                    <th className="p-3 font-mono tabular-nums">SL</th>
                    <th className="p-3 font-mono tabular-nums">TP</th>
                    <th className="p-3 font-mono tabular-nums">Floating P/L</th>
                    <th className="p-3 font-mono tabular-nums">Net P/L</th>
                    <th className="p-3 font-mono">Opened</th>
                    <th className="p-3">Owner</th>
                    <th className="p-3">AI Signal</th>
                    <th className="p-3">Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {positions.map((pos) => (
                    <tr key={pos.ticket} className="border-b border-[#1E2230] hover:bg-[#1E2230]/50">
                      <td className="p-3 font-mono text-[#F8FAFC]">{pos.symbol}</td>
                      <td className="p-3"><SideBadge side={pos.side} /></td>
                      <td className="p-3 font-mono tabular-nums text-[#F8FAFC]">{formatVolume(pos.volume)}</td>
                      <td className="p-3 font-mono tabular-nums text-[#94A3B8]">{formatPrice(pos.entry_price)}</td>
                      <td className="p-3 font-mono tabular-nums text-[#F8FAFC]">{formatPrice(pos.current_price)}</td>
                      <td className="p-3 font-mono tabular-nums text-[#94A3B8]">{formatPrice(pos.stop_loss)}</td>
                      <td className="p-3 font-mono tabular-nums text-[#94A3B8]">{formatPrice(pos.take_profit)}</td>
                      <td className="p-3"><ProfitCell value={pos.profit} /></td>
                      <td className="p-3"><ProfitCell value={pos.net_profit} isNet /></td>
                      <td className="p-3 font-mono text-xs text-[#94A3B8]">{formatTime(pos.opened_at)}</td>
                      <td className="p-3"><OwnerBadge owner={pos.owner} /></td>
                      <td className="p-3 text-xs text-[#94A3B8]">
                        {pos.ai_signal ? pos.ai_signal.toUpperCase() : "—"}
                        {pos.ai_confidence !== null && ` (${(pos.ai_confidence * 100).toFixed(0)}%)`}
                      </td>
                      <td className="p-3">
                        <button
                          className="text-xs text-[#3B82F6] hover:underline"
                          disabled
                        >
                          View
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>

        {/* Pending Orders Grid */}
        <section className="rounded-lg border border-[#232734] bg-[#11131A]">
          <div className="border-b border-[#232734] px-4 py-3 flex items-center justify-between">
            <h2 className="text-sm font-medium text-[#F8FAFC]">Pending Orders ({orders.length})</h2>
          </div>

          {orders.length === 0 ? (
            <div className="p-8 text-center text-[#94A3B8]">
              {isDisconnected && <p>Not connected to MT5</p>}
              {isStale && <p>Stale data — orders unavailable</p>}
              {isUnverified && <p>Unverified — cannot confirm orders</p>}
              {isConnected && <p>No pending orders</p>}
            </div>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="border-b border-[#232734] text-left text-xs text-[#94A3B8] uppercase tracking-wider">
                    <th className="p-3 font-mono">Symbol</th>
                    <th className="p-3">Type</th>
                    <th className="p-3 font-mono tabular-nums">Volume</th>
                    <th className="p-3 font-mono tabular-nums">Price</th>
                    <th className="p-3 font-mono tabular-nums">SL</th>
                    <th className="p-3 font-mono tabular-nums">TP</th>
                    <th className="p-3 font-mono">Created</th>
                    <th className="p-3 font-mono">Expiry</th>
                    <th className="p-3">Owner</th>
                    <th className="p-3">Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {orders.map((order) => (
                    <tr key={order.ticket} className="border-b border-[#1E2230] hover:bg-[#1E2230]/50">
                      <td className="p-3 font-mono text-[#F8FAFC]">{order.symbol}</td>
                      <td className="p-3"><OrderTypeBadge type={order.order_type} /></td>
                      <td className="p-3 font-mono tabular-nums text-[#F8FAFC]">{formatVolume(order.volume)}</td>
                      <td className="p-3 font-mono tabular-nums text-[#94A3B8]">{formatPrice(order.price)}</td>
                      <td className="p-3 font-mono tabular-nums text-[#94A3B8]">{formatPrice(order.stop_loss)}</td>
                      <td className="p-3 font-mono tabular-nums text-[#94A3B8]">{formatPrice(order.take_profit)}</td>
                      <td className="p-3 font-mono text-xs text-[#94A3B8]">{formatTime(order.created_at)}</td>
                      <td className="p-3 font-mono text-xs text-[#94A3B8]">{formatTime(order.expires_at)}</td>
                      <td className="p-3"><OwnerBadge owner={order.owner} /></td>
                      <td className="p-3">
                        <button
                          className="text-xs text-[#3B82F6] hover:underline"
                          disabled
                        >
                          View
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>

        {/* Summary Footer */}
        <div className="rounded-lg border border-[#232734] bg-[#11131A] p-4">
          <h3 className="text-sm font-medium text-[#F8FAFC] mb-2">Summary</h3>
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-4 text-xs">
            <div>
              <p className="text-[#94A3B8]">Bot Positions</p>
              <p className="font-mono text-[#3B82F6]">{summary?.bot_positions ?? 0}</p>
            </div>
            <div>
              <p className="text-[#94A3B8]">Manual Positions</p>
              <p className="font-mono text-[#8B5CF6]">{summary?.manual_positions ?? 0}</p>
            </div>
            <div>
              <p className="text-[#94A3B8]">Pending Orders</p>
              <p className="font-mono text-[#F8FAFC]">{summary?.pending_orders ?? 0}</p>
            </div>
            <div>
              <p className="text-[#94A3B8]">Total Volume</p>
              <p className="font-mono text-[#F8FAFC]">{summary?.total_volume.toFixed(2) ?? "—"}</p>
            </div>
          </div>
        </div>

        {error && (
          <div className="rounded-lg border border-[#EF4444]/30 bg-[#EF4444]/10 p-4 text-[#EF4444] text-sm">
            Error: {error}
          </div>
        )}
      </div>
    </main>
  );
}