"""Read-only FastAPI bridge for the React monitoring dashboard."""

from __future__ import annotations

import hmac
import json
import logging
import os
import time
import time as time_mod
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Lock
from typing import Any, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, Field

from adaptive_optimization import adaptive_optimizer
from audit_log import append_audit_event, read_audit_events
from config import (
    ADVANCED_ANALYSIS,
    AI,
    DEPLOYMENT,
    EXECUTION,
    INDICATORS,
    PREDICTION,
    RISK,
    TRADING_SYMBOLS,
)
from data_provider import (
    MT5ConnectionError,
    configure_runtime_credentials,
    ensure_connected,
    get_open_positions,
    get_rates,
    initialize_connection,
    mt5,
    mt5_operation_lock,
    resolve_and_validate_symbols,
    resolved_symbol,
    shutdown_connection,
)
from execution import (
    close_bot_positions,
    flatten_account_exposure,
    execution_intents,
    reconcile_execution_intent,
    reset_max_drawdown_guard,
    risk_guard_status,
    reset_consecutive_loss_guard,
)
from metrics import (
    API_LATENCY,
    API_REQUESTS,
    DRAWDOWN,
    EQUITY,
    MT5_CONNECTED,
    MT5_LAST_CANDLE_AGE,
    POSITIONS_OPEN,
)
from news_provider import get_latest_high_impact_news
from portfolio_risk_manager import portfolio_risk_manager
from paper_trading import paper_trader
from strategy_attribution import report as strategy_attribution_report
from recovery import disk_space_status, reconcile_after_restart
from runtime_state import (
    add_log,
    control_state,
    read,
    set_control,
    update,
)
from self_healing import self_healing_manager
from strategy import compute_indicators

app = FastAPI(title="Aegis Quant API", version="1.0.0")

@app.exception_handler(MT5ConnectionError)
def mt5_connection_error_handler(request: Request, exc: MT5ConnectionError) -> JSONResponse:
    return JSONResponse(
        status_code=503,
        content={"detail": f"MT5 terminal unavailable: {exc}"},
    )

logger = logging.getLogger("trading_bot.api")
API_TOKEN = os.getenv("API_TOKEN", "")
if not API_TOKEN.strip():
    raise RuntimeError("API_TOKEN is required in all modes because protected API routes require it")
API_TOKEN = API_TOKEN.strip()
_rate_lock = Lock()
_rate_windows: dict[tuple[str, str], deque[float]] = defaultdict(deque)
_MAX_RATE_KEYS = 10000


def require_api_token(request: Request, x_api_key: str | None = Header(default=None)) -> None:
    if not API_TOKEN or not x_api_key or not hmac.compare_digest(x_api_key, API_TOKEN):
        raise HTTPException(status_code=401, detail="Unauthorized")


def rate_limit(request: Request, bucket: str, limit: int, window_seconds: int = 60) -> None:
    now = time.monotonic()
    client = request.client.host if request.client else "unknown"
    key = (client, bucket)
    with _rate_lock:
        if len(_rate_windows) >= _MAX_RATE_KEYS and key not in _rate_windows:
            _rate_windows.clear()
        timestamps = _rate_windows[key]
        while timestamps and now - timestamps[0] >= window_seconds:
            timestamps.popleft()
        if len(timestamps) >= limit:
            raise HTTPException(status_code=429, detail="Rate limit exceeded")
        timestamps.append(now)


def read_limit(request: Request) -> None:
    rate_limit(request, "read", 120)


def credentials_limit(request: Request) -> None:
    rate_limit(request, "credentials", 3)


def protected(request: Request, _: None = Depends(require_api_token)) -> None:
    read_limit(request)


def protected_credentials(request: Request, _: None = Depends(require_api_token)) -> None:
    credentials_limit(request)


app.add_middleware(
    CORSMiddleware,
    allow_origins=list(DEPLOYMENT.cors_origins),
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Accept", "Content-Type", "X-API-Key"],
)

_calendar_cache: tuple[float, dict[str, Any]] | None = None


class CredentialsPayload(BaseModel):
    login: int = Field(gt=0)
    password: str = Field(min_length=1)
    server: str = Field(min_length=1)
    terminal_path: str | None = None


class ControlPayload(BaseModel):
    status: str = Field(..., pattern="^(RUNNING|PAUSED|HALTED)$")
    reason: str | None = None
    source: str = "OPERATOR"


class IntentReconciliationPayload(BaseModel):
    broker_state: str = Field(..., pattern="^(filled|not_filled)$")
    evidence: str = Field(..., min_length=8, max_length=500)


class GuardResetPayload(BaseModel):
    evidence: str = Field(..., min_length=8, max_length=500)


class RecoveryAcknowledgementPayload(BaseModel):
    evidence: str = Field(..., min_length=8, max_length=500)


class FlattenAccountPayload(BaseModel):
    confirmation: Literal["CLOSE ENTIRE ACCOUNT"]


def _account() -> Any:
    with mt5_operation_lock():
        ensure_connected()
        return mt5.account_info()


def _position_rows() -> list[dict[str, Any]]:
    with mt5_operation_lock():
        rows = []
        for pos in get_open_positions(magic=RISK.magic_number):
            rows.append(
                {
                    "ticket": str(pos.ticket),
                    "symbol": pos.symbol,
                    "type": "BUY" if pos.type == mt5.POSITION_TYPE_BUY else "SELL",
                    "lot": float(pos.volume),
                    "entry": float(pos.price_open),
                    "sl": float(pos.sl),
                    "tp": float(pos.tp),
                    "trailing": False,
                    "current": float(pos.price_current),
                    "pnl": float(pos.profit),
                    "digits": int(getattr(mt5.symbol_info(pos.symbol), "digits", 5)),
                }
            )
        return rows


def _history_deals(days: int = 90) -> list[Any]:
    with mt5_operation_lock():
        ensure_connected()
        now = datetime.now(timezone.utc)
        start = now - timedelta(days=days)
        deals = mt5.history_deals_get(start, now)
        if deals is None:
            return []
        return [
            deal
            for deal in deals
            if getattr(deal, "magic", None) == RISK.magic_number
            and getattr(deal, "entry", None) in (mt5.DEAL_ENTRY_OUT, mt5.DEAL_ENTRY_OUT_BY)
        ]


def _deal_net(deal: Any) -> float:
    return (
        float(getattr(deal, "profit", 0.0) or 0.0)
        + float(getattr(deal, "commission", 0.0) or 0.0)
        + float(getattr(deal, "swap", 0.0) or 0.0)
    )


def _closed_position_results(days: int = 90) -> list[dict[str, Any]]:
    """Aggregate partial deal rows into one realized result per closed position."""
    with mt5_operation_lock():
        ensure_connected()
        now = datetime.now(timezone.utc)
        deals = mt5.history_deals_get(now - timedelta(days=days), now)
        if deals is None:
            return []
        open_positions = mt5.positions_get()
        if open_positions is None:
            raise HTTPException(status_code=503, detail="Could not reconcile open positions with broker history")
        open_ids = {int(getattr(position, "identifier", position.ticket)) for position in open_positions}
        closing = {
            getattr(mt5, "DEAL_ENTRY_OUT", 1),
            getattr(mt5, "DEAL_ENTRY_OUT_BY", 3),
            getattr(mt5, "DEAL_ENTRY_INOUT", 2),
        }
        grouped: dict[int, list[Any]] = {}
        for deal in deals:
            if getattr(deal, "magic", None) != RISK.magic_number or getattr(deal, "entry", None) not in closing:
                continue
            position_id = int(getattr(deal, "position_id", 0) or 0)
            if position_id and position_id not in open_ids:
                grouped.setdefault(position_id, []).append(deal)
        results = []
        for position_id in grouped:
            position_deals = mt5.history_deals_get(position=position_id)
            if position_deals is None:
                continue
            results.append({
                "position_id": position_id,
                "net_pnl": sum(_deal_net(deal) + float(getattr(deal, "fee", 0.0) or 0.0) for deal in position_deals),
                "closed_at": max(int(getattr(deal, "time", 0) or 0) for deal in grouped[position_id]),
            })
        return sorted(results, key=lambda row: row["closed_at"])


@app.get("/api/health", dependencies=[Depends(protected)])
def health() -> JSONResponse:
    state = read()
    connected = bool(state["connected"])
    mt5_healthy = False
    data_fresh = False
    tick_fresh = False
    disk_status: dict[str, Any] = {"ok": False, "error": "not checked"}
    trade_permissions_ok = EXECUTION.mode != "live"
    last_candle_age_seconds = None
    last_tick_age_seconds = None
    terminal_info_str = None
    market_checks: dict[str, dict[str, Any]] = {}
    spread_ok = False

    try:
        with mt5_operation_lock():
            info = mt5.terminal_info()
            if info and info.connected:
                mt5_healthy = True
                terminal_info_str = f"{info.name} build {info.build}"
                account_info = mt5.account_info()
                if account_info is not None:
                    trade_permissions_ok = (
                        EXECUTION.mode != "live"
                        or (
                            bool(getattr(info, "trade_allowed", False))
                            and bool(getattr(account_info, "trade_allowed", False))
                            and bool(getattr(account_info, "trade_expert", False))
                        )
                    )
                all_candles_fresh = True
                all_ticks_fresh = True
                all_spreads_ok = True
                for configured_symbol in TRADING_SYMBOLS:
                    symbol = resolved_symbol(configured_symbol.name)
                    symbol_info = mt5.symbol_info(symbol)
                    rates = mt5.copy_rates_from_pos(symbol, mt5.TIMEFRAME_H1, 1, 1)
                    tick = mt5.symbol_info_tick(symbol)
                    candle_age = (
                        time_mod.time() - rates[0]["time"]
                        if rates is not None and len(rates) > 0 else None
                    )
                    tick_age = (
                        time_mod.time() - tick.time
                        if tick is not None and getattr(tick, "time", 0) else None
                    )
                    spread_points = None
                    if symbol_info is not None and tick is not None and float(getattr(symbol_info, "point", 0) or 0) > 0:
                        spread_points = (float(tick.ask) - float(tick.bid)) / float(symbol_info.point)
                    candle_ok = candle_age is not None and 0 <= candle_age <= DEPLOYMENT.max_candle_age_seconds
                    tick_ok = tick_age is not None and 0 <= tick_age <= DEPLOYMENT.max_tick_age_seconds
                    symbol_spread_ok = spread_points is not None and 0 <= spread_points <= RISK.max_spread_points
                    market_checks[symbol] = {
                        "candle_age_seconds": candle_age,
                        "tick_age_seconds": tick_age,
                        "spread_points": spread_points,
                        "candle_fresh": candle_ok,
                        "tick_fresh": tick_ok,
                        "spread_ok": symbol_spread_ok,
                    }
                    all_candles_fresh = all_candles_fresh and candle_ok
                    all_ticks_fresh = all_ticks_fresh and tick_ok
                    all_spreads_ok = all_spreads_ok and symbol_spread_ok
                    if symbol == resolved_symbol(TRADING_SYMBOLS[0].name):
                        last_candle_age_seconds = candle_age
                        last_tick_age_seconds = tick_age
                data_fresh = all_candles_fresh
                tick_fresh = all_ticks_fresh
                spread_ok = all_spreads_ok
    except Exception:
        logger.debug("Health check could not inspect MT5", exc_info=True)

    try:
        disk_status = disk_space_status()
    except Exception as exc:
        disk_status = {"ok": False, "error": str(exc)}

    healthy = connected and mt5_healthy and data_fresh and tick_fresh and spread_ok and trade_permissions_ok and disk_status["ok"]
    MT5_CONNECTED.set(1.0 if mt5_healthy else 0.0)
    if last_candle_age_seconds is not None:
        MT5_LAST_CANDLE_AGE.set(last_candle_age_seconds)
    payload = {
        "ok": healthy,
        "connected": connected,
        "mt5_healthy": mt5_healthy,
        "data_fresh": data_fresh,
        "tick_fresh": tick_fresh,
        "spread_ok": spread_ok,
        "max_spread_points": RISK.max_spread_points,
        "market_checks": market_checks,
        "trade_permissions_ok": trade_permissions_ok,
        "terminal": terminal_info_str,
        "last_candle_age_seconds": last_candle_age_seconds,
        "last_tick_age_seconds": last_tick_age_seconds,
        "max_candle_age_seconds": DEPLOYMENT.max_candle_age_seconds,
        "max_tick_age_seconds": DEPLOYMENT.max_tick_age_seconds,
        "disk": disk_status,
        "service": "aegis-quant",
        "tradingMode": EXECUTION.mode,
    }
    return JSONResponse(status_code=200 if healthy else 503, content=payload)


@app.get("/healthz", include_in_schema=False)
def healthz() -> dict[str, Any]:
    return {
        "status": "ok",
        "service": "aegis-quant",
        "version": app.version,
    }


@app.get("/api/broker-preflight")
def broker_preflight(symbol: str = "EURUSD") -> dict[str, Any]:
    """Exhaustive broker and account qualification preflight check for live readiness."""
    from execution import validate_broker_preflight
    return validate_broker_preflight(symbol=symbol)


@app.get("/api/settings", dependencies=[Depends(protected)])
def settings() -> dict[str, Any]:
    state = read()
    return {
        "credentialsConfigured": bool(state.get("connected")),
        "aiConfigured": bool(AI.api_key),
        "tradingMode": EXECUTION.mode,
        "symbols": [resolved_symbol(symbol.name) for symbol in TRADING_SYMBOLS],
        "timeframeTrigger": "H1",
        "timeframeBias": "H4",
        "riskPerTradePct": RISK.risk_per_trade_pct,
        "atrStopMultiplier": RISK.atr_sl_multiplier,
        "atrTakeProfitMultiplier": RISK.atr_tp_multiplier,
        "maxConcurrentPositions": RISK.max_concurrent_positions,
        "maxPositionsPerSymbol": RISK.max_positions_per_symbol,
        "maxSymbolRiskPct": RISK.max_symbol_risk_pct,
        "maxDailyLossPct": RISK.max_daily_loss_pct,
        "maxDrawdownFromPeakPct": RISK.max_drawdown_from_peak_pct,
        "maxTradesPerDay": RISK.max_trades_per_day,
        "magicNumber": RISK.magic_number,
        "maxTickAgeSeconds": DEPLOYMENT.max_tick_age_seconds,
        "minFreeDiskGb": DEPLOYMENT.min_free_disk_gb,
    }


@app.post("/api/settings/credentials", dependencies=[Depends(protected_credentials)])
def save_credentials(payload: CredentialsPayload) -> dict[str, Any]:
    try:
        if payload.terminal_path:
            terminal = Path(payload.terminal_path).expanduser().resolve()
            if terminal.name.lower() != "terminal64.exe" or not terminal.is_file():
                raise ValueError("Invalid MT5 terminal path")
        with mt5_operation_lock():
            configure_runtime_credentials(
                payload.login, payload.password, payload.server, payload.terminal_path
            )
            shutdown_connection()
            initialize_connection()
            resolve_and_validate_symbols()
        update(connected=True)
        return {
            "ok": True,
            "connected": True,
            "message": "MT5 connection established.",
        }
    except Exception as exc:
        logger.exception("MT5 connection attempt failed")
        update(connected=False)
        raise HTTPException(
            status_code=400,
            detail=f"MT5 connection failed: {exc}",
        ) from exc


@app.get("/api/account", dependencies=[Depends(protected)])
def account() -> dict[str, Any]:
    try:
        info = _account()
        EQUITY.set(float(info.equity))
        DRAWDOWN.set(max(0.0, (info.equity - (info.balance or info.equity)) / info.equity * 100 if info.equity else 0.0))
        now = datetime.now(timezone.utc)
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        with mt5_operation_lock():
            deals = mt5.history_deals_get(day_start, now) or []
        realized_today = sum(
            _deal_net(deal) for deal in deals if getattr(deal, "magic", None) == RISK.magic_number
        )
        floating_today = sum(row["pnl"] for row in _position_rows())
        return {
            "netEquity": float(info.equity),
            "balance": float(info.balance),
            "todaysPnl": realized_today + floating_today,
            "freeMargin": float(info.margin_free),
            "marginLevel": float(info.margin_level or 0.0),
            "login": int(info.login),
            "server": str(info.server),
            "currency": str(info.currency),
            "leverage": int(info.leverage),
            "tradeMode": int(info.trade_mode),
            "marginMode": int(info.margin_mode),
            "tradeAllowed": bool(getattr(info, "trade_allowed", False)),
            "expertAllowed": bool(getattr(info, "trade_expert", False)),
        }
    except MT5ConnectionError:
        return {
            "netEquity": 0.0,
            "balance": 0.0,
            "todaysPnl": 0.0,
            "freeMargin": 0.0,
            "marginLevel": 0.0,
            "login": 0,
            "server": "DISCONNECTED",
            "currency": "USD",
            "leverage": 0,
            "tradeMode": 0,
            "marginMode": 0,
            "tradeAllowed": False,
            "expertAllowed": False,
        }


@app.get("/api/positions", dependencies=[Depends(protected)])
def positions() -> list[dict[str, Any]]:
    try:
        rows = _position_rows()
    except MT5ConnectionError:
        rows = []
    POSITIONS_OPEN.set(len(rows))
    return rows


@app.post("/api/positions/close-all", dependencies=[Depends(protected_credentials)])
def close_all_positions() -> dict[str, Any]:
    # Persist the entry pause before submitting any close requests so a
    # concurrent signal cannot reopen exposure during the flatten operation.
    try:
        set_control("PAUSED", "Operator requested close of bot-managed positions", "EMERGENCY_CLOSE")
    except OSError:
        logger.critical("Could not durably record close pause; proceeding with bot-position close", exc_info=True)
    result = close_bot_positions()
    closed = result["closed"]
    failed = result["failed"]
    add_log(
        "WARN" if failed else "INFO",
        f"Operator close-all: closed {len(closed)} of {len(closed) + len(failed)} bot-managed positions; entries remain paused",
    )
    return {"ok": not failed, **result}


@app.post("/api/account/flatten", dependencies=[Depends(protected_credentials)])
def flatten_account(payload: FlattenAccountPayload) -> dict[str, Any]:
    """Emergency action: pause entries, cancel every pending order, close every position."""
    try:
        set_control("PAUSED", "Operator requested full account flatten", "ACCOUNT_FLATTEN")
    except OSError:
        # set_control fails closed in memory when durable state cannot be
        # written. Continue with this risk-reducing action despite audit I/O.
        logger.critical("Could not durably record flatten pause; proceeding with emergency flatten", exc_info=True)
    result = flatten_account_exposure()
    failed = result["failed"] or result["pending_failures"]
    add_log(
        "ERROR" if failed else "WARN",
        f"Full account flatten: closed {len(result['closed'])} positions, cancelled {len(result['cancelled_orders'])} pending orders; entries remain paused",
    )
    return {"ok": not failed, **result, "entries_paused": True}


@app.get("/api/risk", dependencies=[Depends(protected)])
def risk() -> dict[str, Any]:
    try:
        info = _account()
        margin = float(info.margin or 0.0)
        equity = float(info.equity or 0.0)
        open_pos_count = len(_position_rows())
    except MT5ConnectionError:
        margin = 0.0
        equity = 0.0
        open_pos_count = 0
    guard = risk_guard_status()
    return {
        "drawdownPct": guard["peakDrawdownPct"],
        "maxDrawdownCeilingPct": RISK.max_drawdown_from_peak_pct,
        "dailyLossCeilingPct": RISK.max_daily_loss_pct,
        "marginUtilizedPct": margin / equity * 100.0 if equity else 0.0,
        "openPositions": open_pos_count,
        "maxPositionsPerSymbol": RISK.max_positions_per_symbol,
        "maxSymbolRiskPct": RISK.max_symbol_risk_pct,
        "tradesToday": guard["tradesToday"],
        "maxTradesPerDay": RISK.max_trades_per_day,
        "consecutiveLosses": guard["consecutiveLosses"],
        "maxConsecutiveLosses": RISK.max_consecutive_losses,
        "consecutiveLossHalted": guard["consecutiveLossHalted"],
        "peakDrawdownHalted": guard["peakDrawdownHalted"],
        "dailyLossHalted": guard["dailyLossHalted"],
        "weeklyLossHalted": guard["weeklyLossHalted"],
        "riskPerTradePct": RISK.risk_per_trade_pct,
    }


@app.post("/api/risk/reset-peak-drawdown", dependencies=[Depends(protected_credentials)])
def reset_peak_drawdown() -> dict[str, Any]:
    """Explicit operator action; never reset the peak-drawdown latch automatically."""
    reset_max_drawdown_guard()
    return {"ok": True, "message": "Peak drawdown guard reset."}


@app.post("/api/risk/reset-consecutive-losses", dependencies=[Depends(protected_credentials)])
def reset_consecutive_losses(payload: GuardResetPayload) -> dict[str, Any]:
    reset_consecutive_loss_guard(payload.evidence)
    add_log("WARN", "Consecutive-loss guard reset after operator evidence was recorded")
    return {"ok": True, "message": "Consecutive-loss guard reset; entries remain subject to other controls."}


@app.get("/api/control", dependencies=[Depends(protected)])
def get_control() -> dict[str, Any]:
    return control_state()


@app.post("/api/control", dependencies=[Depends(protected_credentials)])
def set_control_endpoint(payload: ControlPayload) -> dict[str, Any]:
    if payload.status == "RUNNING":
        unresolved = {
            key: row for key, row in execution_intents().items()
            if row.get("status") in {"SUBMITTING", "UNKNOWN", "PARTIAL"}
        }
        if unresolved:
            raise HTTPException(
                status_code=409,
                detail={"error": "execution_intents_need_reconciliation", "signal_ids": sorted(unresolved)},
            )
        if EXECUTION.live_orders_enabled:
            readiness = reconcile_after_restart()
            if not readiness.get("ready"):
                raise HTTPException(
                    status_code=409,
                    detail={"error": "recovery_checks_failed", "recovery": readiness},
                )
            guards = risk_guard_status()
            if guards.get("dailyLossHalted") or guards.get("weeklyLossHalted") or guards.get("peakDrawdownHalted") or guards.get("consecutiveLossHalted"):
                raise HTTPException(status_code=409, detail={"error": "risk_guard_latched", "risk": guards})
    return set_control(payload.status, payload.reason, payload.source)


@app.get("/api/recovery", dependencies=[Depends(protected)])
def get_recovery_state() -> dict[str, Any]:
    return read().get("recovery", {"ready": False, "mode": "SAFE_MODE"})


@app.post("/api/recovery/acknowledge", dependencies=[Depends(protected_credentials)])
def acknowledge_broker_recovery(payload: RecoveryAcknowledgementPayload) -> dict[str, Any]:
    unresolved = [
        key for key, row in execution_intents().items()
        if row.get("status") in {"SUBMITTING", "UNKNOWN", "PARTIAL"}
    ]
    if unresolved:
        raise HTTPException(status_code=409, detail={"error": "execution_intents_need_reconciliation", "signal_ids": unresolved})
    try:
        append_audit_event("broker_recovery_acknowledgement_requested", {
            "evidence": payload.evidence.strip()[:500],
        })
        result = reconcile_after_restart(acknowledge_broker_changes=True)
        append_audit_event("broker_recovery_acknowledged", {
            "evidence": payload.evidence.strip()[:500], "recovery": result,
        })
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Recovery acknowledgement could not be persisted: {exc}") from exc
    if not result.get("ready"):
        raise HTTPException(status_code=409, detail={"error": "recovery_checks_failed", "recovery": result})
    add_log("WARN", "Operator acknowledged reconciled broker state; entries remain paused until explicitly re-armed")
    return result


@app.get("/api/execution/intents", dependencies=[Depends(protected)])
def get_execution_intents() -> dict[str, dict[str, Any]]:
    return execution_intents()


@app.get("/api/audit", dependencies=[Depends(protected)])
def audit(limit: int = Query(default=500, ge=1, le=5000)) -> list[dict[str, Any]]:
    return read_audit_events(limit)


@app.post(
    "/api/execution/intents/{signal_id}/reconcile",
    dependencies=[Depends(protected_credentials)],
)
def reconcile_execution_intent_endpoint(
    signal_id: str, payload: IntentReconciliationPayload
) -> dict[str, Any]:
    try:
        result = reconcile_execution_intent(signal_id, payload.broker_state, payload.evidence)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    add_log(
        "WARN",
        f"Operator reconciled execution intent {signal_id} as {payload.broker_state}; evidence reference recorded",
    )
    return result


@app.get("/api/proposals", dependencies=[Depends(protected)])
def proposals() -> list[dict[str, Any]]:
    return read().get("proposals", [])


@app.get("/api/orders", dependencies=[Depends(protected)])
def orders() -> list[dict[str, Any]]:
    return read().get("orders", [])


@app.get("/api/trade-analysis", dependencies=[Depends(protected)])
def trade_analysis() -> dict[str, Any]:
    if not EXECUTION.live_orders_enabled:
        paper = paper_trader.report()
        return {
            "summary": {
                "totalTrades": paper["closed_trade_count"],
                "netPnl": paper["net_realized_pnl"],
                "strategyAttribution": paper["strategy_attribution"],
            },
            "recentTrades": paper["closed_trades"][-50:],
        }
    analysis = read().get("trade_analysis", {"summary": {"totalTrades": 0, "netPnl": 0.0}, "recentTrades": []})
    analysis.setdefault("summary", {})["strategyAttribution"] = strategy_attribution_report()["strategy_attribution"]
    return analysis


@app.get("/api/paper/performance", dependencies=[Depends(protected)])
def paper_performance() -> dict[str, Any]:
    return paper_trader.report()


@app.get("/api/strategy-attribution", dependencies=[Depends(protected)])
def strategy_attribution() -> dict[str, Any]:
    if not EXECUTION.live_orders_enabled:
        return paper_trader.report()["strategy_attribution"]
    return strategy_attribution_report()


@app.get("/api/confluence", dependencies=[Depends(protected)])
def confluence() -> dict[str, Any]:
    signal = read().get("last_signal", {})
    return {
        "composite": float(signal.get("composite", 0.0)),
        "label": str(signal.get("label", "NEUTRAL")),
        "technical": float(signal.get("technical", 0.0)),
        "sentiment": float(signal.get("sentiment", 0.0)),
        "momentum": float(signal.get("momentum", 0.0)),
    }


@app.get("/api/calendar", dependencies=[Depends(protected)])
def calendar() -> dict[str, Any]:
    global _calendar_cache
    now = time.monotonic()
    if _calendar_cache is None or now - _calendar_cache[0] >= 30.0:
        news = get_latest_high_impact_news(limit=10, hours=24)
        first = news.items[0] if news.items else None
        payload = {
            "autoHaltActive": False,
            "autoHaltEtaSeconds": 0,
            "nextEvent": ({
                "name": first["title"], "currency": first["currency_affected"],
                "impact": first["impact_level"], "timeUtc": first["timestamp"], "minutesAway": 0.0,
            } if first else None),
            "warning": news.warning,
        }
        _calendar_cache = (now, payload)
    return _calendar_cache[1]


@app.get("/api/performance", dependencies=[Depends(protected)])
def performance() -> dict[str, Any]:
    if not EXECUTION.live_orders_enabled:
        paper = paper_trader.report()
        paper_trades = paper["closed_trades"]
        wins = [float(row["net_pnl"]) for row in paper_trades if float(row["net_pnl"]) > 0]
        losses = [float(row["net_pnl"]) for row in paper_trades if float(row["net_pnl"]) < 0]
        return {
            "winRatePct": paper["win_rate_pct"],
            "profitFactor": paper["profit_factor"] or 0.0,
            "totalTrades": paper["closed_trade_count"],
            "avgWin": sum(wins) / len(wins) if wins else 0.0,
            "avgLoss": sum(losses) / len(losses) if losses else 0.0,
            "mode": "paper_simulation",
        }
    try:
        results = [float(row["net_pnl"]) for row in _closed_position_results()]
    except MT5ConnectionError:
        results = []
    wins = [value for value in results if value > 0]
    losses = [value for value in results if value < 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    return {
        "winRatePct": len(wins) / len(results) * 100.0 if results else 0.0,
        "profitFactor": gross_profit / gross_loss if gross_loss else 0.0,
        "totalTrades": len(results),
        "avgWin": sum(wins) / len(wins) if wins else 0.0,
        "avgLoss": sum(losses) / len(losses) if losses else 0.0,
    }


@app.get("/api/equity-curve", dependencies=[Depends(protected)])
def equity_curve() -> list[dict[str, Any]]:
    if not EXECUTION.live_orders_enabled:
        return paper_trader.report()["equity_curve"]
    try:
        info = _account()
        deals = _closed_position_results(days=30)
        current_equity = float(info.equity)
    except MT5ConnectionError:
        return [{"date": datetime.now(timezone.utc).date().isoformat(), "equity": 0.0}]
    daily: dict[str, float] = {}
    for deal in deals:
        date = datetime.fromtimestamp(deal["closed_at"], timezone.utc).date().isoformat()
        daily[date] = daily.get(date, 0.0) + float(deal["net_pnl"])
    points = []
    running = current_equity - sum(daily.values())
    for date, pnl in sorted(daily.items()):
        running += pnl
        points.append({"date": date, "equity": running})
    points.append({
        "date": datetime.now(timezone.utc).date().isoformat(),
        "equity": current_equity,
    })
    return points


@app.get("/api/price-series", dependencies=[Depends(protected)])
def price_series() -> dict[str, Any]:
    symbol = TRADING_SYMBOLS[0].name
    try:
        frame = compute_indicators(get_rates(symbol, "H1", 120)).tail(100)
        points = [
            {
                "time": timestamp.isoformat(),
                "price": float(row.close),
                "ema50": float(row[f"ema_{INDICATORS.ema_fast}"]),
                "ema200": float(row[f"ema_{INDICATORS.ema_slow}"]),
            }
            for timestamp, row in frame.iterrows()
        ]
        return {
            "symbol": symbol,
            "points": points,
        }
    except MT5ConnectionError:
        return {"symbol": symbol, "points": []}


# --- Prometheus Metrics (imported from metrics.py) ---


@app.middleware("http")
async def metrics_middleware(request: Request, call_next):
    start = time_mod.time()
    response = await call_next(request)
    duration = time_mod.time() - start
    API_REQUESTS.labels(method=request.method, endpoint=request.url.path, status=response.status_code).inc()
    API_LATENCY.labels(method=request.method, endpoint=request.url.path).observe(duration)
    return response


@app.get("/metrics")
def metrics() -> Response:
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/api/logs", dependencies=[Depends(protected)])
def logs() -> list[dict[str, Any]]:
    items = list(read().get("logs", []))
    for event in read_audit_events(200):
        timestamp = str(event.get("timestamp_utc", ""))
        items.append({
            "id": f"audit-{timestamp}-{event.get('event', 'event')}",
            "time": timestamp,
            "level": "WARN" if "halt" in str(event.get("event", "")).lower() or "close" in str(event.get("event", "")).lower() else "INFO",
            "message": f"AUDIT {event.get('event', 'event')}: {json.dumps(event.get('payload', {}), sort_keys=True, default=str)}",
            "timestamp_utc": timestamp,
        })
    return sorted(items, key=lambda row: str(row.get("timestamp_utc", row.get("id", ""))))[-300:]


@app.get("/api/trades")
def trades(
    symbol: str | None = None,
    status: str | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    return {"items": [], "total": 0, "page": page, "page_size": page_size, "total_pages": 0}


@app.get("/api/trades/{ticket}")
def trade_by_ticket(ticket: int) -> dict[str, Any]:
    raise HTTPException(status_code=404, detail="Trade not found")


@app.get("/api/trades/summary")
def trades_summary() -> dict[str, Any]:
    return {
        "total_trades": 0,
        "open_trades": 0,
        "closed_trades": 0,
        "winning_trades": 0,
        "losing_trades": 0,
        "win_rate": 0.0,
        "net_profit": 0.0,
        "gross_profit": 0.0,
        "gross_loss": 0.0,
        "profit_factor": 0.0,
        "average_win": 0.0,
        "average_loss": 0.0,
        "largest_win": 0.0,
        "largest_loss": 0.0,
        "max_drawdown": 0.0,
        "current_balance": 0.0,
        "current_equity": 0.0,
        "last_updated_at": datetime.now(timezone.utc).isoformat(),
    }


# ---------------------------------------------------------------------------
# Advanced Features API Endpoints
# ---------------------------------------------------------------------------

@app.get("/api/advanced-analysis", dependencies=[Depends(protected)])
def advanced_analysis_status() -> dict[str, Any]:
    """Get status of advanced technical analysis features"""
    return {
        "enabled": {
            "adx": ADVANCED_ANALYSIS.use_adx,
            "macd": ADVANCED_ANALYSIS.use_macd,
            "volume_confirmation": ADVANCED_ANALYSIS.use_volume_confirmation,
            "regime_detection": ADVANCED_ANALYSIS.enable_regime_detection,
            "level_detection": ADVANCED_ANALYSIS.enable_level_detection
        },
        "config": {
            "adx_period": ADVANCED_ANALYSIS.adx_period,
            "adx_threshold": ADVANCED_ANALYSIS.adx_trend_threshold,
            "volume_threshold": ADVANCED_ANALYSIS.volume_surge_threshold,
            "pivot_lookback": ADVANCED_ANALYSIS.pivot_lookback_period
        }
    }


@app.get("/api/self-healing", dependencies=[Depends(protected)])
def self_healing_status() -> dict[str, Any]:
    """Get self-healing system status"""
    return self_healing_manager.get_recovery_status()


@app.get("/api/adaptive-optimization", dependencies=[Depends(protected)])
def adaptive_optimization_status() -> dict[str, Any]:
    """Get adaptive optimization status"""
    return adaptive_optimizer.get_optimization_status()


@app.post("/api/adaptive-optimization/run", dependencies=[Depends(protected_credentials)])
def run_optimization() -> dict[str, Any]:
    """Manually trigger an optimization cycle"""
    result = adaptive_optimizer.run_optimization_cycle()
    return result


@app.get("/api/portfolio-risk", dependencies=[Depends(protected)])
def portfolio_risk_status() -> dict[str, Any]:
    """Get portfolio risk analysis status"""
    return portfolio_risk_manager.get_risk_summary()


@app.get("/api/system-health", dependencies=[Depends(protected)])
def system_health() -> dict[str, Any]:
    """Comprehensive system health check"""
    try:
        # Basic health checks
        state = read()
        connected = bool(state.get("connected"))
        
        # Advanced system status
        self_healing = self_healing_manager.get_recovery_status()
        portfolio_risk = portfolio_risk_manager.get_risk_summary()
        adaptive_opt = adaptive_optimizer.get_optimization_status()
        
        return {
            "connected": connected,
            "self_healing": self_healing,
            "portfolio_risk": portfolio_risk,
            "adaptive_optimization": adaptive_opt,
            "advanced_analysis": {
                "enabled": ADVANCED_ANALYSIS.use_adx or ADVANCED_ANALYSIS.use_macd,
                "features": {
                    "adx": ADVANCED_ANALYSIS.use_adx,
                    "macd": ADVANCED_ANALYSIS.use_macd,
                    "regime_detection": ADVANCED_ANALYSIS.enable_regime_detection
                }
            },
            "prediction": {
                "enabled": PREDICTION.enable_price_prediction or PREDICTION.enable_pattern_detection,
                "features": {
                    "price_prediction": PREDICTION.enable_price_prediction,
                    "pattern_detection": PREDICTION.enable_pattern_detection,
                    "volatility_forecasting": PREDICTION.enable_volatility_forecasting
                }
            },
            "timestamp": datetime.now(timezone.utc).isoformat()
        }
    except Exception as e:
        logger.exception("Error in system health check")
        return {
            "error": str(e),
            "status": "error",
            "connected": False,
            "timestamp": datetime.now(timezone.utc).isoformat()
        }
