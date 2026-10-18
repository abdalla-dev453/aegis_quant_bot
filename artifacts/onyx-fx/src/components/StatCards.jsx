import React from "react";
import Panel from "./Panel.jsx";

function money(n, currency = "USD", opts = {}) {
  return n.toLocaleString("en-US", { style: "currency", currency: /^[A-Z]{3}$/.test(currency) ? currency : "USD", ...opts });
}

export function AccountCard({ account }) {
  const pnlPositive = account.todaysPnl >= 0;
  return (
    <Panel title="Account · Equity & Balance">
      <div className="font-mono text-2xl font-semibold text-ink">{money(account.netEquity, account.currency)}</div>
      <div className="mt-4 grid grid-cols-2 gap-y-3 text-[12px]">
        <Metric label="Balance" value={money(account.balance, account.currency)} />
        <Metric
          label="Today's P/L"
          value={`${pnlPositive ? "+" : ""}${money(account.todaysPnl, account.currency)}`}
          tone={pnlPositive ? "bull" : "bear"}
        />
        <Metric label="Free Margin" value={money(account.freeMargin)} />
        <Metric label="Margin Level" value={`${account.marginLevel.toFixed(1)}%`} />
        <Metric label="Leverage" value={`1:${account.leverage}`} />
        <Metric label="Account" value={`${account.login} · ${account.server}`} />
        <Metric label="Account Mode" value={account.tradeMode === 0 ? "Demo" : account.tradeMode === 2 ? "Real" : `Other (${account.tradeMode})`} />
        <Metric label="Margin Mode" value={account.marginMode === 2 ? "Hedging" : account.marginMode === 0 ? "Netting" : `Other (${account.marginMode})`} />
        <Metric label="Trading Permission" value={account.tradeAllowed && account.expertAllowed ? "Enabled" : "Disabled"} tone={account.tradeAllowed && account.expertAllowed ? "bull" : "bear"} />
      </div>
    </Panel>
  );
}

export function RiskCard({ risk, onResetPeakGuard, onResetConsecutiveLosses }) {
  const pct = Math.min(100, (risk.drawdownPct / risk.maxDrawdownCeilingPct) * 100);
  return (
    <Panel title="Risk Exposure · Live">
      <div className="flex items-baseline justify-between">
        <span className="text-[12px] text-ink-dim">Drawdown</span>
        <span className="font-mono text-[12px] text-ink">
          {risk.drawdownPct.toFixed(2)}% / {risk.maxDrawdownCeilingPct.toFixed(0)}%
        </span>
      </div>
      <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-surface-alt">
        <div
          className={`h-full rounded-full ${pct > 80 ? "bg-bear" : pct > 50 ? "bg-warn" : "bg-bull"}`}
          style={{ width: `${pct}%` }}
        />
      </div>
      <div className="mt-4 grid grid-cols-2 gap-y-3 text-[12px]">
        <Metric label="Margin Utilized" value={`${risk.marginUtilizedPct.toFixed(1)}%`} />
        <Metric label="Open Positions" value={risk.openPositions} />
        <Metric label="Per-symbol Cap" value={`${risk.maxPositionsPerSymbol} trade · ${risk.maxSymbolRiskPct.toFixed(2)}% risk`} />
        <Metric label="Max DD Ceiling" value={`${risk.maxDrawdownCeilingPct.toFixed(2)}%`} />
        <Metric label="Daily Loss Limit" value={`${risk.dailyLossCeilingPct.toFixed(2)}%`} />
        <Metric label="Trades Today" value={`${risk.tradesToday} / ${risk.maxTradesPerDay}`} />
        <Metric label="Consecutive Losses" value={`${risk.consecutiveLosses} / ${risk.maxConsecutiveLosses}`} tone={risk.consecutiveLossHalted ? "bear" : "ink"} />
        <Metric label="Peak Guard" value={risk.peakDrawdownHalted ? "HALTED" : "ACTIVE"} tone={risk.peakDrawdownHalted ? "bear" : "bull"} />
      </div>
      {risk.peakDrawdownHalted && (
        <button
          type="button"
          className="mt-4 rounded border border-bear/50 px-2 py-1 text-[10px] uppercase tracking-wider text-bear hover:bg-bear/10"
          onClick={onResetPeakGuard}
        >
          Manually reset peak guard
        </button>
      )}
      {risk.consecutiveLossHalted && (
        <button
          type="button"
          className="mt-4 ml-2 rounded border border-bear/50 px-2 py-1 text-[10px] uppercase tracking-wider text-bear hover:bg-bear/10"
          onClick={onResetConsecutiveLosses}
        >
          Reset loss streak after review
        </button>
      )}
    </Panel>
  );
}

export function PerformanceCard({ performance }) {
  return (
    <Panel title="Truth Metric · Performance">
      <div className="grid grid-cols-3 gap-2">
        <TripleStat label="Win Rate" value={`${performance.winRatePct.toFixed(1)}%`} tone="bull" />
        <TripleStat label="Profit Factor" value={performance.profitFactor.toFixed(2)} tone="accent" />
        <TripleStat label="Total Trades" value={performance.totalTrades} tone="ink" />
      </div>
      <div className="mt-4 grid grid-cols-2 gap-y-3 text-[12px]">
        <Metric label="Avg Win" value={`+${money(performance.avgWin)}`} tone="bull" />
        <Metric label="Avg Loss" value={money(performance.avgLoss)} tone="bear" />
      </div>
    </Panel>
  );
}

function Metric({ label, value, tone }) {
  const toneClass = tone === "bull" ? "text-bull" : tone === "bear" ? "text-bear" : "text-ink";
  return (
    <div>
      <div className="text-[10px] uppercase tracking-wider text-ink-faint">{label}</div>
      <div className={`mt-0.5 font-mono text-[13px] ${toneClass}`}>{value}</div>
    </div>
  );
}

function TripleStat({ label, value, tone }) {
  const toneClass = { bull: "text-bull", accent: "text-accent", ink: "text-ink" }[tone];
  return (
    <div className="rounded-md border border-border bg-surface-alt px-2 py-2 text-center">
      <div className={`font-mono text-lg font-semibold ${toneClass}`}>{value}</div>
      <div className="mt-0.5 text-[9px] uppercase tracking-wider text-ink-faint">{label}</div>
    </div>
  );
}
