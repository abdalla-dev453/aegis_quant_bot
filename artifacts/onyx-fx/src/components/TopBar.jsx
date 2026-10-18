import { useEffect, useRef, useState } from "react";
import { useTheme } from "../lib/theme.js";

export default function TopBar({ title, subtitle, control, recovery, setControl, onAcknowledgeRecovery, onCloseAll, closeAllDisabled = false, onFlattenAccount, flattenDisabled = false }) {
  const [confirmHalt, setConfirmHalt] = useState(false);
  const [confirmResume, setConfirmResume] = useState(false);
  const [haltError, setHaltError] = useState("");
  const [resumeError, setResumeError] = useState("");
  const [confirmCloseAll, setConfirmCloseAll] = useState(false);
  const [closeAllError, setCloseAllError] = useState("");
  const [closingAll, setClosingAll] = useState(false);
  const [confirmFlatten, setConfirmFlatten] = useState(false);
  const [flattenPhrase, setFlattenPhrase] = useState("");
  const [flattenError, setFlattenError] = useState("");
  const [flattening, setFlattening] = useState(false);
  const [recoveryBusy, setRecoveryBusy] = useState(false);
  const [recoveryError, setRecoveryError] = useState("");
  const [themeMenuOpen, setThemeMenuOpen] = useState(false);
  const themeMenuRef = useRef(null);
  const { themeMode, setThemeMode } = useTheme();

  const status = control?.status ?? "RUNNING";
  const isRunning = status === "RUNNING";
  const isHalted = status === "HALTED";

  useEffect(() => {
    const closeMenu = (event) => {
      if (!themeMenuRef.current?.contains(event.target))
        setThemeMenuOpen(false);
    };
    document.addEventListener("pointerdown", closeMenu);
    return () => document.removeEventListener("pointerdown", closeMenu);
  }, []);

  const toggleLive = async () => {
    if (isHalted) {
      setResumeError("");
      setConfirmResume(true);
      return;
    }
    try {
      await setControl(isRunning ? "PAUSED" : "RUNNING", isRunning ? "Operator paused" : "Operator resumed");
    } catch (error) {
      console.error("Unable to update trading control", error);
    }
  };

  const resume = async () => {
    setResumeError("");
    try {
      await setControl("RUNNING", "Operator resumed after emergency halt");
      setConfirmResume(false);
    } catch (error) {
      setResumeError(error.message ?? "Unable to re-arm trading.");
    }
  };

  const halt = async () => {
    setHaltError("");
    try {
      await setControl("HALTED", "Emergency halt requested from dashboard");
      setConfirmHalt(false);
    } catch (error) {
      setHaltError(error.message ?? "Unable to halt trading.");
    }
  };

  const closeAll = async () => {
    setClosingAll(true);
    setCloseAllError("");
    try {
      const result = await onCloseAll();
      if (result.failed?.length) {
        throw new Error(`${result.closed.length} closed; ${result.failed.length} failed. Check the execution log.`);
      }
      setConfirmCloseAll(false);
    } catch (error) {
      setCloseAllError(error.message ?? "Unable to close bot-managed positions.");
    } finally {
      setClosingAll(false);
    }
  };

  const flattenAccount = async () => {
    setFlattenError("");
    setFlattening(true);
    try {
      const result = await onFlattenAccount();
      const failures = (result.failed?.length ?? 0) + (result.pending_failures?.length ?? 0);
      if (failures) throw new Error(`Flatten attempted: ${result.closed.length} positions closed, ${result.cancelled_orders.length} pending orders cancelled, ${failures} failures. Keep entries paused and reconcile broker state.`);
      setConfirmFlatten(false);
      setFlattenPhrase("");
    } catch (error) {
      setFlattenError(error.message ?? "Account flatten failed. Keep entries paused and check broker state.");
    } finally {
      setFlattening(false);
    }
  };

  const acknowledgeRecovery = async () => {
    setRecoveryBusy(true);
    setRecoveryError("");
    try {
      await onAcknowledgeRecovery();
    } catch (error) {
      setRecoveryError(error.message ?? "Broker recovery acknowledgement failed.");
    } finally {
      setRecoveryBusy(false);
    }
  };

  return (
    <header className="relative z-50 flex flex-col gap-4 border-b border-border px-4 py-4 sm:px-6 sm:py-5 lg:flex-row lg:items-center lg:justify-between lg:px-8">
      <div className="min-w-0">
        <h1 className="text-lg font-semibold text-ink">{title}</h1>
        <p className="mt-0.5 truncate text-[12px] text-ink-faint">{subtitle}</p>
      </div>

      <div className="flex w-full flex-wrap items-center justify-end gap-2 sm:gap-3 lg:w-auto">
        {recovery?.mode === "SAFE_MODE" && (
          <div className="flex flex-wrap items-center gap-2 rounded-md border border-warn/30 bg-warn/10 px-3 py-2 text-[11px] text-warn" role="status">
            <span>Recovery SAFE MODE: {recovery.reason ?? "checks pending"}</span>
            {onAcknowledgeRecovery && recovery?.checks && (
              <button onClick={acknowledgeRecovery} disabled={recoveryBusy} className="font-semibold underline disabled:opacity-50">
                {recoveryBusy ? "Checking…" : "Review broker state"}
              </button>
            )}
            {recoveryError && <span role="alert">{recoveryError}</span>}
          </div>
        )}
        <div ref={themeMenuRef} className="relative shrink-0">
          <button
            onClick={() => setThemeMenuOpen((open) => !open)}
            aria-expanded={themeMenuOpen}
            aria-haspopup="menu"
            aria-label="Choose theme"
            title="Choose theme"
            className="theme-control flex min-h-10 items-center gap-2 rounded-md border border-border bg-surface-alt px-3 py-2 text-[11px] font-medium uppercase tracking-wide text-ink-dim transition-all duration-200 hover:-translate-y-0.5 hover:border-accent/40 hover:text-ink"
          >
            <span className="text-sm leading-none" aria-hidden="true">
              {themeMode === "light" ? "☼" : themeMode === "dark" ? "◐" : "◌"}
            </span>
            <span className="hidden sm:inline">{themeMode}</span>
          </button>

          {themeMenuOpen && (
            <div
              className="theme-menu absolute right-0 top-full z-60 mt-2 w-36 max-w-[calc(100vw-2rem)] rounded-lg border border-border bg-surface p-1.5 shadow-panel"
              role="menu"
            >
              {["light", "dark", "system"].map((mode) => (
                <button
                  key={mode}
                  onClick={() => {
                    setThemeMode(mode);
                    setThemeMenuOpen(false);
                  }}
                  role="menuitemradio"
                  aria-checked={themeMode === mode}
                  className={`flex w-full items-center justify-between rounded-md px-2.5 py-2 text-left text-[11px] capitalize transition-colors ${themeMode === mode ? "bg-accent/10 text-accent" : "text-ink-dim hover:bg-surface-alt hover:text-ink"}`}
                >
                  {mode}
                  {themeMode === mode && <span aria-hidden="true">✓</span>}
                </button>
              ))}
            </div>
          )}
        </div>

        <button
          onClick={toggleLive}
          className={`flex min-h-10 shrink-0 items-center gap-1.5 rounded-md border px-3 py-2 text-[11px] font-medium uppercase tracking-wide transition-all duration-200 hover:-translate-y-0.5 disabled:cursor-not-allowed disabled:opacity-50 ${
            isRunning
              ? "border-bull/30 bg-bull-dim text-bull"
              : "border-border bg-surface-alt text-ink-faint"
          }`}
        >
          <span
            className={`h-1.5 w-1.5 rounded-full ${isRunning ? "bg-bull" : "bg-ink-faint"}`}
          />
          <span className="hidden sm:inline">
            {isRunning ? "Entries Enabled" : status === "PAUSED" ? "Paused" : "Re-arm Trading"}
          </span>
          <span className="sm:hidden">{isRunning ? "RUNNING" : status}</span>
        </button>

        <button
          onClick={() => { setHaltError(""); setConfirmHalt(true); }}
          disabled={isHalted}
          className="min-h-10 shrink-0 rounded-md border border-bear/30 bg-bear-dim px-3 py-2 text-[11px] font-medium uppercase tracking-wide text-bear transition-all duration-200 hover:-translate-y-0.5 hover:bg-bear/20 disabled:cursor-not-allowed disabled:opacity-50"
        >
          <span className="hidden sm:inline">Emergency Halt</span>
          <span className="sm:hidden">Halt</span>
        </button>
        {onCloseAll && (
          <button
            onClick={() => { setCloseAllError(""); setConfirmCloseAll(true); }}
            disabled={closeAllDisabled || closingAll}
            className="min-h-10 shrink-0 rounded-md border border-bear/30 bg-bear-dim px-3 py-2 text-[11px] font-medium uppercase tracking-wide text-bear transition-colors hover:bg-bear/20 disabled:cursor-not-allowed disabled:opacity-50"
          >
            Close bot positions
          </button>
        )}
        {onFlattenAccount && (
          <button
            onClick={() => { setFlattenError(""); setFlattenPhrase(""); setConfirmFlatten(true); }}
            disabled={flattenDisabled || flattening}
            className="min-h-10 shrink-0 rounded-md border border-bear bg-bear px-3 py-2 text-[11px] font-semibold uppercase tracking-wide text-white transition-colors hover:bg-bear/90 disabled:cursor-not-allowed disabled:opacity-50"
          >
            Flatten account
          </button>
        )}
      </div>

      {confirmHalt && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60">
          <div className="w-80 rounded-lg border border-border bg-surface p-5">
            <div className="text-sm font-semibold text-ink">
              Confirm emergency halt
            </div>
            <p className="mt-2 text-[12px] leading-relaxed text-ink-dim">
              This stops new entries and automated position management. Open positions stay open; use Close bot positions to request market closes.
            </p>
            {haltError && <p role="alert" className="mt-3 text-[12px] text-bear">{haltError}</p>}
            <div className="mt-4 flex justify-end gap-2">
              <button
                onClick={() => setConfirmHalt(false)}
                className="rounded-md px-3 py-1.5 text-[12px] text-ink-dim hover:text-ink"
              >
                Cancel
              </button>
              <button
                onClick={halt}
                className="rounded-md bg-bear px-3 py-1.5 text-[12px] font-medium text-white hover:bg-bear/90"
              >
                Halt trading
              </button>
            </div>
          </div>
        </div>
      )}

      {confirmResume && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4">
          <div className="w-full max-w-sm rounded-lg border border-border bg-surface p-5">
            <div className="text-sm font-semibold text-ink">Re-arm trading?</div>
            <p className="mt-2 text-[12px] leading-relaxed text-ink-dim">
              This restores automated position management. New entries can be sent only when the server execution mode is LIVE.
            </p>
            {resumeError && <p role="alert" className="mt-3 text-[12px] text-bear">{resumeError}</p>}
            <div className="mt-4 flex justify-end gap-2">
              <button
                onClick={() => setConfirmResume(false)}
                className="rounded-md px-3 py-1.5 text-[12px] text-ink-dim hover:text-ink"
              >
                Cancel
              </button>
              <button
                onClick={resume}
                className="rounded-md bg-bull px-3 py-1.5 text-[12px] font-medium text-white hover:bg-bull/90"
              >
                Re-arm
              </button>
            </div>
          </div>
        </div>
      )}

      {confirmCloseAll && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4">
          <div className="w-full max-w-sm rounded-lg border border-border bg-surface p-5">
            <div className="text-sm font-semibold text-ink">Close bot-managed positions?</div>
            <p className="mt-2 text-[12px] leading-relaxed text-ink-dim">
              This sends market close orders for all positions managed by Aegis Quant. Other account positions are untouched.
            </p>
            {closeAllError && <p role="alert" className="mt-3 text-[12px] text-bear">{closeAllError}</p>}
            <div className="mt-4 flex justify-end gap-2">
              <button
                onClick={() => setConfirmCloseAll(false)}
                disabled={closingAll}
                className="rounded-md px-3 py-1.5 text-[12px] text-ink-dim hover:text-ink disabled:opacity-50"
              >
                Cancel
              </button>
              <button
                onClick={closeAll}
                disabled={closingAll}
                className="rounded-md bg-bear px-3 py-1.5 text-[12px] font-medium text-white hover:bg-bear/90 disabled:opacity-50"
              >
                {closingAll ? "Closing..." : "Close positions"}
              </button>
            </div>
          </div>
        </div>
      )}

      {confirmFlatten && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4">
          <div className="w-full max-w-md rounded-lg border border-bear/50 bg-surface p-5">
            <div className="text-sm font-semibold text-bear">Emergency: flatten entire account</div>
            <p className="mt-2 text-[12px] leading-relaxed text-ink-dim">
              This pauses new entries, cancels all pending orders, and submits market closes for every open position on the connected MT5 account, including manual trades and other strategies. Verify the account before proceeding.
            </p>
            <label className="mt-4 block text-[11px] font-medium text-ink-dim" htmlFor="flatten-confirmation">
              Type <span className="font-mono font-bold text-bear">CLOSE ENTIRE ACCOUNT</span> to confirm.
            </label>
            <input
              id="flatten-confirmation"
              value={flattenPhrase}
              onChange={(event) => setFlattenPhrase(event.target.value)}
              autoComplete="off"
              className="mt-2 w-full rounded-md border border-border bg-surface-alt px-3 py-2 text-sm text-ink outline-none focus:border-bear"
            />
            {flattenError && <p role="alert" className="mt-3 text-[12px] text-bear">{flattenError}</p>}
            <div className="mt-4 flex justify-end gap-2">
              <button
                onClick={() => setConfirmFlatten(false)}
                disabled={flattening}
                className="rounded-md px-3 py-1.5 text-[12px] text-ink-dim hover:text-ink disabled:opacity-50"
              >Cancel</button>
              <button
                onClick={flattenAccount}
                disabled={flattenPhrase !== "CLOSE ENTIRE ACCOUNT" || flattening}
                className="rounded-md bg-bear px-3 py-1.5 text-[12px] font-semibold text-white hover:bg-bear/90 disabled:cursor-not-allowed disabled:opacity-50"
              >{flattening ? "Flattening..." : "Pause, cancel and close"}</button>
            </div>
          </div>
        </div>
      )}
    </header>
  );
}
