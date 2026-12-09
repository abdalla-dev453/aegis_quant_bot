"""
execution.py
------------
Everything that touches order placement and open-position management.
Position sizing math is broker-aware (uses symbol_info for tick value /
tick size / volume step rather than hardcoded pip values), because a fixed
"$10 per pip per lot" assumption breaks silently on JPY pairs, metals, and
indices.
"""

from __future__ import annotations

import datetime
import json
import logging
import logging.handlers
import math
import os
import threading
import time
from collections import namedtuple
from pathlib import Path
from queue import Empty, Queue
from typing import Any, cast

# MetaTrader5 is imported lazily inside operations to avoid import-time
# hangs on hosts without the terminal installed.
mt5 = None

from config import CREDENTIALS, EXECUTION, RISK, SYMBOL_CORRELATIONS
from audit_log import append_audit_event
from data_provider import (
    ensure_connected,
    get_account_equity,
    get_open_positions,
    mt5_operation_lock,
    mt5_serialized,
    validate_live_account_profile,
)
from metrics import ORDER_EXECUTION_LATENCY, ORDERS_PLACED, PILOT_FILLED_ORDERS
from runtime_state import add_log, control_state, set_control
from strategy_attribution import record_closed_position, record_open_position
from strategy import TradeDirection

logger = logging.getLogger("trading_bot.execution")


def require_mt5_runtime() -> None:
    if mt5 is None:
        raise OrderError(
            "MetaTrader5 is not available in this runtime. This bot must run inside a "
            "Windows MT5 terminal with a live broker login."
        )


def close_bot_positions(magic: int | None = RISK.magic_number) -> dict[str, list[dict[str, str]] | list[str]]:
    """Close matching positions; magic=None explicitly targets the whole account."""
    require_mt5_runtime()
    ensure_connected()
    if EXECUTION.live_orders_enabled:
        validate_live_account_profile()
    closed: list[str] = []
    failed: list[dict[str, str]] = []

    with mt5_operation_lock():
        positions = mt5.positions_get()
        if positions is None:
            error = f"positions_get failed: {mt5.last_error()}"
            append_audit_event("account_flatten_blocked", {"error": error, "scope": "account" if magic is None else "bot"})
            return {"closed": closed, "failed": [{"ticket": "unknown", "error": error}]}
        positions = list(positions)
        if magic is not None:
            positions = [position for position in positions if getattr(position, "magic", None) == magic]
        for position in positions:
            ticket = str(position.ticket)
            tick = mt5.symbol_info_tick(position.symbol)
            if tick is None:
                error = f"No price available for {position.symbol}"
                append_audit_event("position_close_blocked", {"ticket": ticket, "symbol": position.symbol, "error": error})
                failed.append({"ticket": ticket, "error": error})
                continue

            is_buy = position.type == mt5.POSITION_TYPE_BUY
            request = {
                "action": mt5.TRADE_ACTION_DEAL,
                "symbol": position.symbol,
                "position": position.ticket,
                "volume": position.volume,
                "type": mt5.ORDER_TYPE_SELL if is_buy else mt5.ORDER_TYPE_BUY,
                "price": tick.bid if is_buy else tick.ask,
                "deviation": max(int(RISK.deviation_points), 20),
                "magic": RISK.magic_number,
                "comment": "Aegis account flatten" if magic is None else "Aegis operator close-all",
                "type_time": mt5.ORDER_TIME_GTC,
                "type_filling": _resolve_filling_mode(position.symbol),
            }
            audit_problem: str | None = None
            try:
                append_audit_event("close_order_request", request)
            except OSError as exc:
                audit_problem = f"Close request audit failed; close was still attempted: {exc}"
                try:
                    set_control("PAUSED", reason=audit_problem, source="AUDIT_FAILURE")
                except OSError:
                    logger.critical("Could not persist pause after close audit failure", exc_info=True)
            try:
                result = mt5.order_send(request)
            except Exception as exc:
                reason = f"Close outcome is ambiguous for position {ticket}; reconcile broker history: {exc}"
                try:
                    append_audit_event("close_order_response", {"ticket": ticket, "outcome": "exception", "error": str(exc)[:500]})
                except OSError:
                    logger.critical("Could not journal ambiguous close exception", exc_info=True)
                set_control("PAUSED", reason=reason, source="CLOSE_RECONCILIATION")
                failed.append({"ticket": ticket, "error": reason})
                continue
            try:
                append_audit_event("close_order_response", {
                    "ticket": ticket,
                    "retcode": getattr(result, "retcode", None),
                    "order": getattr(result, "order", None),
                    "deal": getattr(result, "deal", None),
                    "volume": getattr(result, "volume", None),
                    "price": getattr(result, "price", None),
                    "comment": getattr(result, "comment", None),
                    "last_error": None if result is not None else str(mt5.last_error()),
                })
            except OSError as exc:
                reason = f"Close response could not be journaled for position {ticket}; reconcile broker history: {exc}"
                audit_problem = "; ".join(filter(None, (audit_problem, reason)))
                try:
                    set_control("PAUSED", reason=reason, source="AUDIT_FAILURE")
                except OSError:
                    logger.critical("Could not persist pause after close response audit failure", exc_info=True)
            if result is not None and result.retcode == mt5.TRADE_RETCODE_DONE:
                closed.append(ticket)
                if audit_problem:
                    failed.append({"ticket": ticket, "error": f"Closed, but audit evidence is incomplete: {audit_problem}"})
            else:
                detail = result.comment if result is not None else str(mt5.last_error())
                if result is not None and result.retcode == mt5.TRADE_RETCODE_DONE_PARTIAL:
                    detail = detail or "Broker only partially closed position"
                    reason = (
                        f"Partial close for position {ticket} ({position.symbol}); "
                        "broker reconciliation required before new entries"
                    )
                    set_control("PAUSED", reason=reason, source="PARTIAL_CLOSE_RECOVERY")
                    add_log("ERROR", reason)
                    detail = f"{detail}; {reason}"
                failed.append({"ticket": ticket, "error": "; ".join(filter(None, (detail, audit_problem))) or "Broker rejected close request"})

    return {"closed": closed, "failed": failed}


def cancel_account_pending_orders() -> dict[str, list[str] | list[dict[str, str]]]:
    """Cancel all pending account orders as part of an explicit account flatten."""
    require_mt5_runtime()
    ensure_connected()
    if EXECUTION.live_orders_enabled:
        validate_live_account_profile()
    cancelled: list[str] = []
    failed: list[dict[str, str]] = []
    with mt5_operation_lock():
        orders = mt5.orders_get()
        if orders is None:
            return {"cancelled": cancelled, "failed": [{"ticket": "unknown", "error": str(mt5.last_error())}]}
        for order in orders:
            ticket = str(order.ticket)
            request = {"action": mt5.TRADE_ACTION_REMOVE, "order": order.ticket, "comment": "Aegis account flatten"}
            audit_problem: str | None = None
            try:
                append_audit_event("pending_cancel_request", request)
            except OSError as exc:
                audit_problem = f"Cancellation request audit failed: {exc}"
                logger.critical("Pending cancellation audit failed; cancellation will still be attempted")
            try:
                result = mt5.order_send(request)
            except Exception as exc:
                failed.append({"ticket": ticket, "error": f"Ambiguous cancellation outcome: {exc}"})
                continue
            try:
                append_audit_event("pending_cancel_response", {
                    "ticket": ticket,
                    "retcode": getattr(result, "retcode", None),
                    "comment": getattr(result, "comment", None),
                })
            except OSError as exc:
                audit_problem = "; ".join(filter(None, (audit_problem, f"Cancellation response audit failed: {exc}")))
                logger.critical("Pending cancellation response audit failed for ticket %s", ticket)
            if result is not None and result.retcode == mt5.TRADE_RETCODE_DONE:
                cancelled.append(ticket)
                if audit_problem:
                    failed.append({"ticket": ticket, "error": f"Cancelled, but audit evidence is incomplete: {audit_problem}"})
            else:
                failed.append({"ticket": ticket, "error": "; ".join(filter(None, (getattr(result, "comment", "") or str(mt5.last_error()), audit_problem)))})
    return {"cancelled": cancelled, "failed": failed}


def flatten_account_exposure() -> dict[str, Any]:
    """Cancel account pending orders, then close every open account position."""
    pending = cancel_account_pending_orders()
    positions = close_bot_positions(magic=None)
    return {
        "cancelled_orders": pending["cancelled"],
        "pending_failures": pending["failed"],
        **positions,
    }


# ---------------------------------------------------------------------------
# Non-blocking async logger (QueueHandler + background worker thread)
# Decouples disk I/O from the hot trading loop — enqueue cost is ~µs.
# ---------------------------------------------------------------------------
_logger_queue: Queue = Queue(maxsize=2000)


class _QueueHandler(logging.Handler):
    """Drop-on-floor handler: if the queue is full, the log record is lost
    rather than blocking the trading thread."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            _logger_queue.put_nowait(record)
        except Exception:  # noqa: BLE001,S110 - never block the hot path
            pass


def _log_worker() -> None:
    """Background daemon that drains the queue and writes to handlers."""
    file_handler = logging.handlers.RotatingFileHandler(
        "execution.log", maxBytes=5_000_000, backupCount=3
    )
    file_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-8s %(message)s"))
    while True:
        try:
            record = _logger_queue.get(timeout=1)
            file_handler.emit(record)
        except Empty:
            continue


_log_thread = threading.Thread(target=_log_worker, daemon=True)
_log_thread.start()
logger.addHandler(_QueueHandler())
logger.setLevel(logging.INFO)


# ---------------------------------------------------------------------------
# Symbol-info cache (thread-safe, bounded LRU)
# Avoids repeated mt5.symbol_info() IPC calls for the same symbol on every
# tick — one call per symbol per cache lifetime instead.
# ---------------------------------------------------------------------------
_SymbolData = namedtuple(
    "_SymbolData",
    "info tick_size tick_value step step_decimals min_stop_points",
)

_symbol_cache: dict[str, tuple[_SymbolData, float]] = {}
_cache_lock = threading.Lock()
_MAX_CACHE_SIZE = 128
_SYMBOL_CACHE_TTL_SECONDS = 300


def _get_symbol(symbol: str) -> _SymbolData:
    """Return short-lived cached metadata; refresh broker specs every five minutes."""
    require_mt5_runtime()
    now = time.monotonic()
    with _cache_lock:
        cached = _symbol_cache.get(symbol)
        if cached is not None:
            data, cached_at = cached
            if now - cached_at < _SYMBOL_CACHE_TTL_SECONDS:
                return data
            _symbol_cache.pop(symbol, None)

    ensure_connected()
    info = mt5.symbol_info(symbol)
    if info is None:
        raise OrderError(f"symbol_info returned None for {symbol}")

    tick_size = info.trade_tick_size or info.point
    tick_value = getattr(info, "trade_tick_value_loss", 0.0) or info.trade_tick_value
    step = info.volume_step or 0.01
    step_decimals = max(0, -math.floor(math.log10(step)))
    min_stop_points = max(info.trade_stops_level, 1) * info.point

    sym = _SymbolData(
        info=info,
        tick_size=tick_size,
        tick_value=tick_value,
        step=step,
        step_decimals=step_decimals,
        min_stop_points=min_stop_points,
    )
    with _cache_lock:
        if len(_symbol_cache) >= _MAX_CACHE_SIZE:
            _symbol_cache.pop(next(iter(_symbol_cache)))  # simple FIFO eviction
        _symbol_cache[symbol] = (sym, now)
    return sym


def invalidate_symbol_cache(symbol: str | None = None) -> None:
    """Call after broker reconnect or symbol config change."""
    with _cache_lock:
        if symbol:
            _symbol_cache.pop(symbol, None)
        else:
            _symbol_cache.clear()


class OrderError(RuntimeError):
    pass


def _resolve_filling_mode(symbol: str, info: Any | None = None) -> int:
    """Resolve broker-supported filling mode dynamically (FOK -> IOC -> RETURN)."""
    default_ioc = getattr(mt5, "ORDER_FILLING_IOC", 1) if mt5 else 1
    if info is None and mt5 is not None:
        try:
            info = mt5.symbol_info(symbol)
        except Exception:
            info = None

    if info is None:
        return default_ioc

    filling_mode = getattr(info, "filling_mode", None)
    if filling_mode is None:
        return default_ioc

    # Bitmask flags in MetaTrader 5
    fok_flag = getattr(mt5, "SYMBOL_FILLING_FOK", 1)
    ioc_flag = getattr(mt5, "SYMBOL_FILLING_IOC", 2)
    order_fok = getattr(mt5, "ORDER_FILLING_FOK", 0)
    order_ioc = getattr(mt5, "ORDER_FILLING_IOC", 1)
    order_return = getattr(mt5, "ORDER_FILLING_RETURN", 2)

    try:
        flags = int(filling_mode)
    except (TypeError, ValueError):
        return default_ioc

    if flags & fok_flag:
        return order_fok
    if flags & ioc_flag:
        return order_ioc
    return order_return


# Absolute guardrails — hard ceilings that override any config value.
MAX_SINGLE_ORDER_LOTS = 50.0  # never send an order larger than this
MAX_MARGIN_UTILIZATION_PCT = 80.0  # refuse trades that would push margin use past this

_POSITION_STATE_FILE = Path("position_state.json")
_position_state_lock = threading.Lock()
_original_risk_by_position: dict[int, float] = {}


def _load_position_state() -> None:
    global _original_risk_by_position
    if _POSITION_STATE_FILE.exists():
        try:
            with open(_POSITION_STATE_FILE, "r") as state_file:
                _original_risk_by_position = {
                    int(ticket): float(risk) for ticket, risk in json.load(state_file).items()
                }
        except Exception as exc:
            logger.critical("Position state is corrupt; refusing startup: %s", exc)
            raise RuntimeError("position_state.json is corrupt; restore a verified state file before trading") from exc



def _save_position_state() -> None:
    with _position_state_lock:
        temporary_file = _POSITION_STATE_FILE.with_suffix(_POSITION_STATE_FILE.suffix + ".tmp")
        temporary_file.parent.mkdir(parents=True, exist_ok=True)
        with temporary_file.open("w", encoding="utf-8") as state_file:
            json.dump(_original_risk_by_position, state_file)
            state_file.flush()
            os.fsync(state_file.fileno())
        os.chmod(temporary_file, 0o600)
        temporary_file.replace(_POSITION_STATE_FILE)


def _record_original_risk(position_id: int, risk_distance: float) -> None:
    with _position_state_lock:
        _original_risk_by_position[position_id] = risk_distance
    _save_position_state()


def _get_original_risk(position_id: int, fallback: float) -> float:
    with _position_state_lock:
        return _original_risk_by_position.get(position_id, fallback)


def _position_identifier_from_result(result: Any, symbol: str) -> int | None:
    """Resolve the stable MT5 position identifier through the fill deal."""
    deal_ticket = int(getattr(result, "deal", 0) or 0)
    if not deal_ticket:
        return None
    try:
        deals = mt5.history_deals_get(ticket=deal_ticket)
    except (AttributeError, TypeError):
        return None
    if not deals:
        return None
    for deal in deals:
        position_id = int(getattr(deal, "position_id", 0) or 0)
        if position_id and getattr(deal, "symbol", symbol) == symbol:
            return position_id
    return None


def _record_fill_risk_or_halt(
    result: Any, symbol: str, risk_distance: float,
    audit_context: dict[str, Any] | None = None,
) -> bool:
    """Persist risk by stable position ID, halting entries if mapping fails."""
    position_id = _position_identifier_from_result(result, symbol)
    if position_id is None:
        reason = (
            f"Filled {symbol} order {getattr(result, 'order', 0)} could not be mapped "
            "to a stable position identifier; broker reconciliation required"
        )
        logger.critical(reason)
        add_log("ERROR", reason)
        set_control("PAUSED", reason=reason, source="POSITION_RECONCILIATION")
        return False
    try:
        _record_original_risk(position_id, risk_distance)
        context = audit_context or {}
        decision = context.get("strategy_decision") or {}
        record_open_position(position_id, {
            "signal_id": str(context.get("signal_id", "")),
            "strategy": str(decision.get("selected_strategy", "unattributed")),
            "symbol": symbol,
            "direction": str(context.get("direction", "unknown")),
            "entry_price": float(getattr(result, "price", 0.0) or 0.0),
            "volume": float(getattr(result, "volume", 0.0) or 0.0),
            "opened_at": datetime.datetime.now(datetime.UTC).isoformat(),
            "regime": str(decision.get("regime", "unknown")),
            "reason": str(decision.get("reason", ""))[:1000],
        })
    except Exception as exc:
        reason = f"Filled {symbol} position {position_id} risk/attribution state could not be persisted: {exc}"
        logger.critical(reason)
        add_log("ERROR", reason)
        set_control("PAUSED", reason=reason, source="POSITION_RECONCILIATION")
        return False
    return True


_daily_guard_lock = threading.RLock()
_day_start_equity: float | None = None
_day_start_date: datetime.date | None = None
_trading_halted_today = False
_trades_today = 0
_trades_today_date: datetime.date | None = None
_peak_equity: float | None = None
_peak_equity_halted = False
_week_start_equity: float | None = None
_week_start_date: datetime.date | None = None
_weekly_halted = False
_consecutive_losses = 0
_consecutive_loss_halted = False
_pilot_fills_count = 0
_pilot_review_halted = False
_processed_closed_positions: set[int] = set()
_deal_history_cursor: datetime.datetime | None = None
_deal_sync_lock = threading.Lock()
_last_deal_sync_monotonic = 0.0
_last_deal_cursor_persist_monotonic = 0.0
_RISK_STATE_FILE = Path(os.getenv("RISK_STATE_FILE", "risk_guard_state.json"))
_KILL_SWITCH_FILE = Path(os.getenv("KILL_SWITCH_FILE", "emergency.kill"))
_INTENT_STATE_FILE = Path(os.getenv("EXECUTION_INTENT_FILE", "execution_intents.json"))
_intent_lock = threading.RLock()
_execution_intents: dict[str, dict[str, Any]] = {}


def _persist_execution_intents() -> None:
    """Atomically store signal-to-order intent before contacting the broker."""
    temporary = _INTENT_STATE_FILE.with_suffix(_INTENT_STATE_FILE.suffix + ".tmp")
    temporary.parent.mkdir(parents=True, exist_ok=True)
    with temporary.open("w", encoding="utf-8") as intent_file:
        json.dump(_execution_intents, intent_file, sort_keys=True)
        intent_file.flush()
        os.fsync(intent_file.fileno())
    os.chmod(temporary, 0o600)
    temporary.replace(_INTENT_STATE_FILE)


def _restore_execution_intents() -> None:
    global _execution_intents
    if not _INTENT_STATE_FILE.exists():
        return
    try:
        payload = json.loads(_INTENT_STATE_FILE.read_text(encoding="utf-8"))
        if not isinstance(payload, dict) or any(
            not isinstance(key, str) or not isinstance(value, dict)
            or value.get("status") not in {"SUBMITTING", "UNKNOWN", "PARTIAL", "FILLED", "REJECTED"}
            for key, value in payload.items()
        ):
            raise ValueError("invalid execution intent ledger")
        _execution_intents = payload
    except Exception as exc:
        logger.critical("Execution intent ledger is corrupt; refusing startup: %s", exc)
        raise RuntimeError("execution_intents.json is corrupt; reconcile broker history before recovery") from exc


def execution_intents() -> dict[str, dict[str, Any]]:
    """Return a copy for operator visibility; unresolved entries require reconciliation."""
    with _intent_lock:
        return json.loads(json.dumps(_execution_intents))


def _has_unresolved_execution_intent() -> bool:
    with _intent_lock:
        return any(
            row.get("status") in {"SUBMITTING", "UNKNOWN", "PARTIAL"}
            for row in _execution_intents.values()
        )


def reconcile_execution_intent(signal_id: str, broker_state: str, evidence: str) -> dict[str, Any]:
    """Record an operator's broker-history reconciliation for an ambiguous send."""
    if broker_state not in {"filled", "not_filled"} or not evidence.strip():
        raise ValueError("broker_state must be filled/not_filled and evidence must be provided")
    with _intent_lock:
        row = _execution_intents.get(signal_id)
        if row is None or row.get("status") not in {"SUBMITTING", "UNKNOWN", "PARTIAL"}:
            raise ValueError("signal does not have an unresolved execution intent")
        row.update(
            status="FILLED" if broker_state == "filled" else "REJECTED",
            reconciled_at=datetime.datetime.now(datetime.UTC).isoformat(),
            reconciliation_evidence=evidence.strip()[:500],
        )
        _persist_execution_intents()
        return dict(row)


def _reserve_execution_intent(signal_id: str, details: dict[str, Any]) -> bool:
    """Reserve a stable candle signal before order_send; never send twice."""
    with _intent_lock:
        if signal_id in _execution_intents:
            return False
        _execution_intents[signal_id] = {**details, "status": "SUBMITTING", "updated_at": datetime.datetime.now(datetime.UTC).isoformat()}
        _persist_execution_intents()
        return True


def _update_execution_intent(signal_id: str, status: str, **details: Any) -> None:
    with _intent_lock:
        row = _execution_intents[signal_id]
        row.update(details, status=status, updated_at=datetime.datetime.now(datetime.UTC).isoformat())
        try:
            _persist_execution_intents()
        except OSError as exc:
            reason = f"Execution intent state could not be persisted after broker response: {exc}"
            logger.critical(reason)
            set_control("PAUSED", reason=reason, source="INTENT_PERSISTENCE")
            raise


_restore_execution_intents()


def _persist_risk_state() -> None:
    """Atomically persist loss latches and counters so a restart cannot re-arm."""
    with _daily_guard_lock:
        payload = {
            "day_start_date": _day_start_date.isoformat() if _day_start_date else None,
            "day_start_equity": _day_start_equity,
            "trading_halted_today": _trading_halted_today,
            "trades_today_date": _trades_today_date.isoformat() if _trades_today_date else None,
            "trades_today": _trades_today,
            "peak_equity": _peak_equity,
            "peak_equity_halted": _peak_equity_halted,
            "week_start_date": _week_start_date.isoformat() if _week_start_date else None,
            "week_start_equity": _week_start_equity,
            "weekly_halted": _weekly_halted,
            "consecutive_losses": _consecutive_losses,
            "consecutive_loss_halted": _consecutive_loss_halted,
            "pilot_fills_count": _pilot_fills_count,
            "pilot_review_halted": _pilot_review_halted,
            "processed_closed_positions": sorted(_processed_closed_positions),
            "deal_history_cursor": _deal_history_cursor.isoformat() if _deal_history_cursor else None,
        }
        temporary_file = _RISK_STATE_FILE.with_suffix(_RISK_STATE_FILE.suffix + ".tmp")
        temporary_file.parent.mkdir(parents=True, exist_ok=True)
        with temporary_file.open("w", encoding="utf-8") as state_file:
            json.dump(payload, state_file)
            state_file.flush()
            os.fsync(state_file.fileno())
        os.chmod(temporary_file, 0o600)
        temporary_file.replace(_RISK_STATE_FILE)


def _restore_risk_state() -> None:
    global _day_start_date, _day_start_equity, _trading_halted_today
    global _trades_today_date, _trades_today, _peak_equity, _peak_equity_halted
    global _week_start_date, _week_start_equity, _weekly_halted
    global _consecutive_losses, _consecutive_loss_halted
    global _pilot_fills_count, _pilot_review_halted
    global _processed_closed_positions, _deal_history_cursor
    if not _RISK_STATE_FILE.exists():
        return
    try:
        with _RISK_STATE_FILE.open(encoding="utf-8") as state_file:
            state = json.load(state_file)
        _day_start_date = datetime.date.fromisoformat(state["day_start_date"]) if state.get("day_start_date") else None
        _day_start_equity = float(state["day_start_equity"]) if state.get("day_start_equity") is not None else None
        _trading_halted_today = bool(state.get("trading_halted_today", False))
        _trades_today_date = datetime.date.fromisoformat(state["trades_today_date"]) if state.get("trades_today_date") else None
        _trades_today = int(state.get("trades_today", 0))
        _peak_equity = float(state["peak_equity"]) if state.get("peak_equity") is not None else None
        _peak_equity_halted = bool(state.get("peak_equity_halted", False))
        _week_start_date = datetime.date.fromisoformat(state["week_start_date"]) if state.get("week_start_date") else None
        _week_start_equity = float(state["week_start_equity"]) if state.get("week_start_equity") is not None else None
        _weekly_halted = bool(state.get("weekly_halted", False))
        _consecutive_losses = int(state.get("consecutive_losses", 0))
        _consecutive_loss_halted = bool(state.get("consecutive_loss_halted", False))
        _pilot_fills_count = int(state.get("pilot_fills_count", 0))
        _pilot_review_halted = bool(state.get("pilot_review_halted", False))
        _processed_closed_positions = {
            int(position_id) for position_id in state.get("processed_closed_positions", [])
        }
        cursor = state.get("deal_history_cursor")
        _deal_history_cursor = datetime.datetime.fromisoformat(cursor) if cursor else None
        if _trades_today < 0 or (_day_start_equity is not None and _day_start_equity <= 0):
            raise ValueError("invalid persisted risk values")
    except Exception as exc:
        logger.critical("Risk guard state is corrupt; refusing startup: %s", exc)
        raise RuntimeError("risk_guard_state.json is corrupt; restore a verified state before trading") from exc


_restore_risk_state()


def _refresh_daily_guard() -> None:
    global _day_start_equity, _day_start_date, _trading_halted_today, _trades_today, _trades_today_date
    today = datetime.datetime.now(datetime.UTC).date()
    with _daily_guard_lock:
        if _day_start_date != today:
            _day_start_date = today
            _day_start_equity = get_account_equity()
            _trading_halted_today = False
            _trades_today_date, _trades_today = today, 0
            logger.info("Daily risk guard reset. Baseline equity=%.2f", _day_start_equity)
            _persist_risk_state()


def check_daily_loss_guard() -> bool:
    global _trading_halted_today
    _refresh_daily_guard()
    if _trading_halted_today:
        return True
    current_equity = get_account_equity()
    if _day_start_equity and _day_start_equity > 0:
        drawdown_pct = (_day_start_equity - current_equity) / _day_start_equity * 100.0
        if drawdown_pct >= RISK.max_daily_loss_pct:
            with _daily_guard_lock:
                _trading_halted_today = True
                _persist_risk_state()
            logger.error(
                "Daily loss limit hit: %.2f%% (limit %.2f%%). Entries halted for today.",
                drawdown_pct,
                RISK.max_daily_loss_pct,
            )
            add_log("WARN", "Daily loss limit reached; trading blocked")
            return True
    return False


def check_max_drawdown_guard() -> bool:
    """Latch trading after the configured peak-to-equity drawdown is hit."""
    global _peak_equity, _peak_equity_halted
    equity = get_account_equity()
    with _daily_guard_lock:
        if _peak_equity is None or equity > _peak_equity:
            _peak_equity = equity
            _persist_risk_state()
        if _peak_equity_halted:
            return True
        drawdown_pct = (
            (_peak_equity - equity) / _peak_equity * 100.0 if _peak_equity else 0.0
        )
        if drawdown_pct >= RISK.max_drawdown_from_peak_pct:
            _peak_equity_halted = True
            _persist_risk_state()
            logger.error(
                "Peak drawdown limit hit: %.2f%% (limit %.2f%%). Manual reset required.",
                drawdown_pct,
                RISK.max_drawdown_from_peak_pct,
            )
            return True
    return False


def check_weekly_loss_guard() -> bool:
    """Latch entries after UTC Monday-to-now equity loss reaches its cap."""
    global _week_start_date, _week_start_equity, _weekly_halted
    today = datetime.datetime.now(datetime.UTC).date()
    monday = today - datetime.timedelta(days=today.weekday())
    with _daily_guard_lock:
        if _week_start_date != monday or _week_start_equity is None:
            _week_start_date = monday
            _week_start_equity = get_account_equity()
            _weekly_halted = False
            _persist_risk_state()
        if _weekly_halted:
            return True
        equity = get_account_equity()
        loss_pct = (
            (_week_start_equity - equity) / _week_start_equity * 100.0
            if _week_start_equity and _week_start_equity > 0
            else 0.0
        )
        if loss_pct >= RISK.max_weekly_loss_pct:
            _weekly_halted = True
            _persist_risk_state()
            logger.error(
                "Weekly loss limit hit: %.2f%% (limit %.2f%%); entries halted until next UTC week.",
                loss_pct,
                RISK.max_weekly_loss_pct,
            )
            add_log("WARN", "Weekly loss limit reached; trading blocked")
            return True
    return False


def activate_emergency_kill(reason: str = "Independent host kill switch") -> None:
    """Create a host-local kill marker independent of the dashboard/API."""
    temporary = _KILL_SWITCH_FILE.with_suffix(_KILL_SWITCH_FILE.suffix + ".tmp")
    temporary.parent.mkdir(parents=True, exist_ok=True)
    with temporary.open("w", encoding="utf-8") as kill_file:
        kill_file.write(reason[:500])
        kill_file.flush()
        os.fsync(kill_file.fileno())
    os.chmod(temporary, 0o600)
    temporary.replace(_KILL_SWITCH_FILE)


def _apply_host_kill_switch() -> bool:
    if not _KILL_SWITCH_FILE.exists():
        return False
    reason = "Host emergency kill marker is present; remove it only after position reconciliation"
    # Stop fresh entries while leaving normal position management available.
    set_control("PAUSED", reason=reason, source="HOST_KILL_SWITCH")
    add_log("ERROR", reason)
    return True


def reset_max_drawdown_guard() -> None:
    """Manually re-enable entries, establishing the current equity as the new peak."""
    global _peak_equity, _peak_equity_halted
    equity = get_account_equity()
    with _daily_guard_lock:
        _peak_equity = equity
        _peak_equity_halted = False
        _persist_risk_state()
    logger.warning("Peak drawdown guard manually reset. New peak equity=%.2f", equity)


def risk_guard_status() -> dict[str, float | bool | int]:
    """Return the live circuit-breaker state for the monitoring API."""
    try:
        equity = get_account_equity()
    except Exception:
        equity = 0.0
    with _daily_guard_lock:
        peak = _peak_equity if _peak_equity is not None else equity
        peak_drawdown = (peak - equity) / peak * 100.0 if peak > 0 else 0.0
        return {
            "dailyLossHalted": _trading_halted_today,
            "weeklyLossHalted": _weekly_halted,
            "peakDrawdownHalted": _peak_equity_halted,
            "peakDrawdownPct": max(0.0, peak_drawdown),
            "tradesToday": _trades_today,
            "weekStartEquity": _week_start_equity or 0.0,
            "consecutiveLosses": _consecutive_losses,
            "consecutiveLossHalted": _consecutive_loss_halted,
            "pilotModeEnabled": getattr(RISK, "pilot_mode_enabled", False),
            "pilotFillsCount": _pilot_fills_count,
            "pilotReviewHalted": _pilot_review_halted,
        }


def check_consecutive_loss_guard() -> bool:
    """Latch trading if consecutive losses reach the configured threshold."""
    max_losses = getattr(RISK, "max_consecutive_losses", 5)
    with _daily_guard_lock:
        return _consecutive_loss_halted or _consecutive_losses >= max_losses


def _apply_trade_outcome_locked(pnl: float) -> None:
    global _consecutive_losses, _consecutive_loss_halted
    max_losses = getattr(RISK, "max_consecutive_losses", 5)
    if pnl < 0:
        _consecutive_losses += 1
        if _consecutive_losses >= max_losses:
            _consecutive_loss_halted = True
            logger.error(
                "Consecutive loss limit reached (%d). Entry halted pending operator review.",
                _consecutive_losses,
            )
            add_log("WARN", f"Consecutive loss limit ({_consecutive_losses}) hit; entries halted")
    elif pnl > 0:
        _consecutive_losses = 0
        # Once tripped, require the evidence-backed operator reset endpoint.


def record_trade_outcome(pnl: float) -> None:
    """Update and persist the consecutive-loss counter for a completed trade."""
    with _daily_guard_lock:
        _apply_trade_outcome_locked(pnl)
        _persist_risk_state()


def sync_closed_trade_outcomes() -> int:
    """Reconcile completed managed positions from MT5 history exactly once.

    Partial close deals are accumulated from position history and only counted
    after the position identifier is absent from the account's open positions.
    The position id and resulting counter are persisted together for restart
    idempotency.
    """
    global _deal_history_cursor, _last_deal_sync_monotonic, _last_deal_cursor_persist_monotonic
    require_mt5_runtime()
    ensure_connected()
    monotonic_now = time.monotonic()
    if monotonic_now - _last_deal_sync_monotonic < 15.0:
        return 0
    if not _deal_sync_lock.acquire(blocking=False):
        return 0
    try:
        now = datetime.datetime.now(datetime.UTC)
        with mt5_operation_lock():
            start = _deal_history_cursor or (now - datetime.timedelta(days=90))
            # Re-read a short overlap to handle delayed broker history updates.
            start = max(datetime.datetime(1970, 1, 1, tzinfo=datetime.UTC), start - datetime.timedelta(days=2))
            deals = mt5.history_deals_get(start, now)
            if deals is None:
                raise OrderError(f"MT5 deal history unavailable: {mt5.last_error()}")
            all_positions = get_open_positions()
            open_identifiers = {
                int(getattr(position, "identifier", position.ticket)) for position in all_positions
            }

            close_by_position: dict[int, list[Any]] = {}
            close_entries = {
                getattr(mt5, "DEAL_ENTRY_OUT", 1),
                getattr(mt5, "DEAL_ENTRY_OUT_BY", 3),
                getattr(mt5, "DEAL_ENTRY_INOUT", 2),
            }
            for deal in deals:
                if getattr(deal, "magic", None) != RISK.magic_number:
                    continue
                if getattr(deal, "entry", None) not in close_entries:
                    continue
                position_id = int(getattr(deal, "position_id", 0) or 0)
                if position_id:
                    close_by_position.setdefault(position_id, []).append(deal)

            completed: list[tuple[int, float, int]] = []
            for position_id, close_deals in close_by_position.items():
                if position_id in open_identifiers or position_id in _processed_closed_positions:
                    continue
                position_deals = mt5.history_deals_get(position=position_id)
                if position_deals is None:
                    raise OrderError(f"MT5 position history unavailable for position {position_id}")
                net_pnl = sum(
                    float(getattr(deal, "profit", 0.0) or 0.0)
                    + float(getattr(deal, "commission", 0.0) or 0.0)
                    + float(getattr(deal, "swap", 0.0) or 0.0)
                    + float(getattr(deal, "fee", 0.0) or 0.0)
                    for deal in position_deals
                )
                final_time = max(int(getattr(deal, "time_msc", 0) or 0) for deal in close_deals)
                completed.append((position_id, net_pnl, final_time))

        processed = 0
        for position_id, pnl, closed_at_msc in sorted(completed, key=lambda row: row[2]):
            with _daily_guard_lock:
                if position_id in _processed_closed_positions:
                    continue
                record_closed_position(position_id, pnl, closed_at_msc)
                append_audit_event("position_closed", {
                    "position_id": position_id,
                    "net_pnl": pnl,
                    "closed_at_msc": closed_at_msc,
                })
                _processed_closed_positions.add(position_id)
                _apply_trade_outcome_locked(pnl)
                _persist_risk_state()
                processed += 1

        with _daily_guard_lock:
            _deal_history_cursor = now
            _last_deal_sync_monotonic = monotonic_now
            if processed or monotonic_now - _last_deal_cursor_persist_monotonic >= 60.0:
                _persist_risk_state()
                _last_deal_cursor_persist_monotonic = monotonic_now
        return processed
    finally:
        _deal_sync_lock.release()


def reset_consecutive_loss_guard(evidence: str = "manual operator review") -> None:
    """Reset the loss circuit breaker and retain the operator's evidence reference."""
    global _consecutive_losses, _consecutive_loss_halted
    with _daily_guard_lock:
        append_audit_event("consecutive_loss_guard_reset", {"evidence": evidence[:500]})
        _consecutive_losses = 0
        _consecutive_loss_halted = False
        _persist_risk_state()
    logger.info("Consecutive loss guard manually reset.")


def check_pilot_guard(symbol: str) -> tuple[bool, str]:
    """Verify live pilot constraints: symbol cap, 50-fill review latch."""
    if not getattr(RISK, "pilot_mode_enabled", False):
        return True, ""
    global _pilot_fills_count, _pilot_review_halted
    with _daily_guard_lock:
        if _pilot_review_halted or _pilot_fills_count >= RISK.pilot_max_supervised_fills:
            _pilot_review_halted = True
            _persist_risk_state()
            return (
                False,
                f"Live pilot {RISK.pilot_max_supervised_fills}-fill review latch reached "
                f"({_pilot_fills_count}/{RISK.pilot_max_supervised_fills} fills); manual review required before continuing",
            )
    open_positions = get_open_positions()
    active_symbols = {p.symbol for p in open_positions}
    if symbol not in active_symbols and len(active_symbols) >= RISK.pilot_max_symbols:
        return (
            False,
            f"Live pilot symbol limit reached: active {active_symbols} >= max {RISK.pilot_max_symbols}",
        )
    return True, ""


def reset_pilot_review_latch(evidence: str = "manual pilot audit") -> None:
    """Reset the pilot observation latch after an authorized audit."""
    global _pilot_review_halted
    with _daily_guard_lock:
        append_audit_event("pilot_review_latch_reset", {"evidence": evidence[:500]})
        _pilot_review_halted = False
        _persist_risk_state()
    logger.info("Live pilot review latch manually reset.")


def check_max_trades_guard() -> bool:
    _refresh_daily_guard()
    with _daily_guard_lock:
        return _trades_today >= RISK.max_trades_per_day


def _record_filled_trade() -> None:
    global _trades_today
    _refresh_daily_guard()
    with _daily_guard_lock:
        _trades_today += 1
        _persist_risk_state()


def _canonical_symbol(symbol: str) -> str:
    """Map common broker suffixes to the configured base symbol."""
    for candidate in {part for pair in SYMBOL_CORRELATIONS for part in pair}:
        if symbol.upper().startswith(candidate):
            return candidate
    return symbol.upper()


def is_correlated_exposure_blocked(
    symbol: str, direction: TradeDirection, open_positions: list[Any]
) -> bool:
    """Block same-direction entries with a configured, highly correlated exposure."""
    candidate = _canonical_symbol(symbol)
    requested_is_buy = direction == TradeDirection.BUY
    for position in open_positions:
        position_symbol = _canonical_symbol(str(position.symbol))
        pair = tuple(sorted((candidate, position_symbol)))
        correlation = SYMBOL_CORRELATIONS.get(pair, 0.0)
        position_is_buy = position.type == mt5.POSITION_TYPE_BUY
        if (
            candidate != position_symbol
            and correlation >= RISK.correlation_threshold
            and requested_is_buy == position_is_buy
        ):
            logger.warning(
                "Skipping %s %s: correlated %s exposure already open (rho=%.2f).",
                symbol, direction.value, position.symbol, correlation,
            )
            return True
    return False


_load_position_state()


# ---------------------------------------------------------------------------
# Position sizing
# ---------------------------------------------------------------------------
def calculate_lot_size(
    symbol: str, sl_distance_price: float, direction: TradeDirection = TradeDirection.BUY
) -> float:
    """
    Position size such that a full stop-out costs exactly
    RISK.risk_per_trade_pct of current account equity.

    lot_size = (equity * risk_pct) / (sl_distance_in_ticks * tick_value)

    Uses the thread-safe symbol cache to avoid repeated IPC calls.
    """
    require_mt5_runtime()
    ensure_connected()
    sym = _get_symbol(symbol)

    if sl_distance_price <= 0:
        raise OrderError(f"Invalid SL distance for {symbol}: {sl_distance_price}")

    if not sym.tick_size or not sym.tick_value:
        raise OrderError(f"Broker did not supply tick size/value for {symbol}")

    equity = get_account_equity()
    risk_amount = equity * (RISK.risk_per_trade_pct / 100.0)

    sl_distance_ticks = sl_distance_price / sym.tick_size
    stop_loss_value_per_lot = sl_distance_ticks * sym.tick_value
    entry_slippage_value_per_lot = RISK.deviation_points * sym.info.point / sym.tick_size * sym.tick_value
    value_per_lot = stop_loss_value_per_lot + 2 * float(getattr(RISK, "commission_per_lot_per_side", 0.0)) + entry_slippage_value_per_lot

    if value_per_lot <= 0:
        raise OrderError(f"Computed non-positive value_per_lot for {symbol}")

    raw_lots = risk_amount / value_per_lot

    # Snap down to the broker's volume step. Never raise a risk-sized order to
    # the broker minimum, because that would exceed the requested risk budget.
    lots = math.floor(raw_lots / sym.step) * sym.step
    if lots < sym.info.volume_min:
        raise OrderError(
            f"Risk-sized volume {lots:.{sym.step_decimals}f} is below broker minimum "
            f"{sym.info.volume_min} for {symbol}; order blocked to preserve risk limit"
        )
    lots = min(sym.info.volume_max, lots)
    if getattr(RISK, "pilot_mode_enabled", False):
        lots = min(lots, getattr(RISK, "pilot_max_volume", 0.01))
    lots = round(lots, sym.step_decimals)

    # --- Absolute guardrails ---
    if lots > MAX_SINGLE_ORDER_LOTS:
        raise OrderError(
            f"Computed lot size {lots} exceeds hard ceiling {MAX_SINGLE_ORDER_LOTS} for {symbol}"
        )

    # --- Negative margin protection: use the broker's own calculation ---
    account = mt5.account_info()
    tick = mt5.symbol_info_tick(symbol)
    order_type = mt5.ORDER_TYPE_BUY if direction == TradeDirection.BUY else mt5.ORDER_TYPE_SELL
    price = tick.ask if direction == TradeDirection.BUY else tick.bid
    margin_needed = mt5.order_calc_margin(order_type, symbol, lots, price) if tick else None
    if margin_needed is not None and account is not None and account.equity > 0:
        projected = ((account.margin or 0.0) + margin_needed) / account.equity * 100.0
        if projected > MAX_MARGIN_UTILIZATION_PCT:
            raise OrderError(
                f"Margin utilization would reach {projected:.1f}% "
                f"(ceiling {MAX_MARGIN_UTILIZATION_PCT:.0f}%) for {symbol} — order blocked"
            )

    logger.info(
        "Lot sizing %s: equity=%.2f risk_amt=%.2f sl_dist=%.5f -> raw=%.4f lots=%.2f",
        symbol,
        equity,
        risk_amount,
        sl_distance_price,
        raw_lots,
        lots,
    )
    return lots


def calculate_sl_tp(
    symbol: str, direction: TradeDirection, entry_price: float, atr: float
) -> tuple[float, float]:
    """Derive SL/TP purely from ATR, respecting the broker's minimum stop distance."""
    sym = _get_symbol(symbol)

    sl_dist = max(atr * RISK.atr_sl_multiplier, sym.min_stop_points)
    tp_dist = max(atr * RISK.atr_tp_multiplier, sym.min_stop_points)

    if direction == TradeDirection.BUY:
        sl = _snap_price(entry_price - sl_dist, sym.tick_size, "down", sym.info.digits)
        tp = _snap_price(entry_price + tp_dist, sym.tick_size, "up", sym.info.digits)
    elif direction == TradeDirection.SELL:
        sl = _snap_price(entry_price + sl_dist, sym.tick_size, "up", sym.info.digits)
        tp = _snap_price(entry_price - tp_dist, sym.tick_size, "down", sym.info.digits)
    else:
        raise OrderError("calculate_sl_tp called with TradeDirection.NONE")

    return sl, tp


def _snap_price(price: float, tick_size: float, mode: str, digits: int) -> float:
    """Align a price to the broker tick grid, rounding protective levels outward."""
    if tick_size <= 0 or not math.isfinite(price):
        raise OrderError("Invalid price or broker tick size")
    units = price / tick_size
    snapped = math.floor(units + 1e-10) if mode == "down" else math.ceil(units - 1e-10)
    return round(snapped * tick_size, digits)


def _managed_open_risk(positions: list[Any], pending_orders: list[Any]) -> float:
    """Estimate account-currency loss to SL; unknown exposure fails closed."""
    risk = 0.0
    for exposure in [*positions, *pending_orders]:
        stop = float(getattr(exposure, "sl", 0.0) or 0.0)
        volume = float(
            getattr(exposure, "volume", None)
            or getattr(exposure, "volume_current", None)
            or getattr(exposure, "volume_initial", 0.0)
        )
        if stop <= 0 or volume <= 0:
            raise OrderError("Managed open exposure has no valid stop/volume; aggregate risk is unknown")
        symbol = str(exposure.symbol)
        info = _get_symbol(symbol)
        entry = float(getattr(exposure, "price_open", None) or getattr(exposure, "price_current", None) or getattr(exposure, "price_open", 0.0))
        if entry <= 0:
            raise OrderError(f"Managed open exposure for {symbol} has no valid price")
        risk += abs(entry - stop) / info.tick_size * info.tick_value * volume
        risk += float(getattr(RISK, "commission_per_lot_per_side", 0.0)) * volume
    return risk


def _retcode_to_text(code: int) -> str:
    """Map common MT5 retcodes to a readable server error label."""
    mapping = {
        mt5.TRADE_RETCODE_DONE: "DONE",
        mt5.TRADE_RETCODE_DONE_PARTIAL: "DONE_PARTIAL",
        mt5.TRADE_RETCODE_ERROR: "ERROR",
        mt5.TRADE_RETCODE_TIMEOUT: "TIMEOUT",
        mt5.TRADE_RETCODE_INVALID: "INVALID",
        mt5.TRADE_RETCODE_INVALID_VOLUME: "INVALID_VOLUME",
        mt5.TRADE_RETCODE_INVALID_PRICE: "INVALID_PRICE",
        mt5.TRADE_RETCODE_INVALID_STOPS: "INVALID_STOPS",
        mt5.TRADE_RETCODE_TRADE_DISABLED: "TRADE_DISABLED",
        mt5.TRADE_RETCODE_MARKET_CLOSED: "MARKET_CLOSED",
        mt5.TRADE_RETCODE_NO_MONEY: "NO_MONEY",
        mt5.TRADE_RETCODE_PRICE_CHANGED: "PRICE_CHANGED",
        mt5.TRADE_RETCODE_OFF_QUOTES: "OFF_QUOTES",
        mt5.TRADE_RETCODE_REQUOTE: "REQUOTE",
        mt5.TRADE_RETCODE_REJECTED: "REJECTED",
        mt5.TRADE_RETCODE_CANCELLED: "CANCELLED",
        mt5.TRADE_RETCODE_CONNECTION: "CONNECTION",
        mt5.TRADE_RETCODE_BUSY: "BUSY",
    }
    return mapping.get(code, f"UNKNOWN_{code}")


def classify_execution_result(result: dict[str, Any] | None) -> str:
    """Return an operator-facing status without treating partial fills as complete."""
    if result is None:
        return "blocked_or_rejected"
    if result.get("paper"):
        return "paper_preflight_passed"
    if result.get("partial_fill"):
        return "partial_fill_reconciliation_required"
    if result.get("order"):
        return "order_filled"
    return "blocked_or_rejected"


# ------------------------------------------------------------------
# Order placement
# ----------------------------------------------------------------
@mt5_serialized
def place_order(
    symbol: str,
    direction: TradeDirection,
    atr: float,
    signal_reason: str = "",
    audit_context: dict[str, Any] | None = None,
    requested_volume: float | None = None,
    requested_stop_loss: float | None = None,
    requested_take_profit: float | None = None,
) -> dict | None:
    """
    Sizes, prices, and sends a market order with SL/TP attached. Returns the
    MT5 order result as a dict on success, None on failure (never raises for
    a rejected order — trading loops should keep running after one bad fill).
    """
    require_mt5_runtime()
    ensure_connected()

    control = control_state()
    if control["status"] != "RUNNING" or not control["entriesAllowed"]:
        logger.info(
            "Skipping %s %s: runtime control=%s entriesAllowed=%s",
            symbol,
            direction.value,
            control["status"],
            control["entriesAllowed"],
        )
        return None

    if _apply_host_kill_switch():
        return None

    if _has_unresolved_execution_intent():
        reason = "Unresolved broker execution intent exists; reconcile before any further entry"
        set_control("PAUSED", reason=reason, source="INTENT_RECONCILIATION")
        logger.critical(reason)
        return None

    if check_daily_loss_guard():
        logger.info("Skipping %s %s: daily loss guard active.", symbol, direction.value)
        return None
    if check_max_drawdown_guard():
        logger.info("Skipping %s %s: peak drawdown guard active.", symbol, direction.value)
        return None
    if check_weekly_loss_guard():
        logger.info("Skipping %s %s: weekly loss guard active.", symbol, direction.value)
        return None
    if check_consecutive_loss_guard():
        logger.info("Skipping %s %s: consecutive loss guard active.", symbol, direction.value)
        return None
    if check_max_trades_guard():
        logger.info("Skipping %s %s: daily trade limit reached (%d).", symbol, direction.value, RISK.max_trades_per_day)
        return None

    # Keep the cap global across this bot's symbols, matching the configured risk limit.
    position_rows = mt5.positions_get()
    if position_rows is None:
        logger.error("positions_get failed; blocking entry because current exposure is unknown: %s", mt5.last_error())
        return None
    account_positions = list(position_rows)
    open_positions = [position for position in account_positions if getattr(position, "magic", None) == RISK.magic_number]
    pending_rows = mt5.orders_get()
    if pending_rows is None:
        logger.error("orders_get failed; blocking entry because pending exposure is unknown: %s", mt5.last_error())
        return None
    pending_orders = list(pending_rows)
    managed_pending = [order for order in pending_orders if getattr(order, "magic", RISK.magic_number) == RISK.magic_number]
    exposure_count = len(open_positions) + len(managed_pending)
    if exposure_count >= RISK.max_concurrent_positions:
        logger.info(
            "Skipping %s %s: max concurrent exposure reached (%d/%d; positions=%d pending=%d)",
            symbol, direction.value, exposure_count, RISK.max_concurrent_positions,
            len(open_positions), len(managed_pending),
        )
        return None
    symbol_positions = [position for position in account_positions if str(position.symbol) == symbol]
    symbol_pending = [order for order in pending_orders if str(getattr(order, "symbol", "")) == symbol]
    symbol_exposure_count = len(symbol_positions) + len(symbol_pending)
    max_positions_per_symbol = getattr(RISK, "max_positions_per_symbol", 1)
    if symbol_exposure_count >= max_positions_per_symbol:
        logger.info(
            "Skipping %s %s: symbol exposure count reached (%d/%d)",
            symbol, direction.value, symbol_exposure_count, max_positions_per_symbol,
        )
        return None
    if is_correlated_exposure_blocked(symbol, direction, open_positions):
        return None

    tick = mt5.symbol_info_tick(symbol)
    if tick is None:
        logger.error("symbol_info_tick returned None for %s — cannot price order.", symbol)
        return None

    entry_price = tick.ask if direction == TradeDirection.BUY else tick.bid
    if entry_price <= 0:
        logger.error("Invalid tick price %.5f for %s — skipping.", entry_price, symbol)
        return None
    sym = _get_symbol(symbol)
    spread_points = (float(tick.ask) - float(tick.bid)) / float(sym.info.point)
    if spread_points > RISK.max_spread_points:
        logger.warning(
            "Skipping %s %s: spread %.1f points exceeds configured cap %.1f",
            symbol, direction.value, spread_points, RISK.max_spread_points,
        )
        return None

    try:
        if not math.isfinite(atr) or atr <= 0:
            raise OrderError("ATR must be finite and positive for bounded stop calculation")
        if requested_stop_loss is None or requested_take_profit is None:
            sl, tp = calculate_sl_tp(symbol, direction, entry_price, atr)
        else:
            sl, tp = float(requested_stop_loss), float(requested_take_profit)
            if direction == TradeDirection.BUY and not (sl < entry_price < tp):
                raise OrderError("BUY proposal must have stop_loss < entry < take_profit")
            if direction == TradeDirection.SELL and not (tp < entry_price < sl):
                raise OrderError("SELL proposal must have take_profit < entry < stop_loss")
            sl_mode, tp_mode = ("down", "up") if direction == TradeDirection.BUY else ("up", "down")
            sl = _snap_price(sl, sym.tick_size, sl_mode, sym.info.digits)
            tp = _snap_price(tp, sym.tick_size, tp_mode, sym.info.digits)
        sl_distance = abs(entry_price - sl)
        tp_distance = abs(tp - entry_price)
        maximum_stop_distance = max(atr * RISK.max_stop_atr_multiplier, sym.min_stop_points)
        reward_risk = tp_distance / sl_distance if sl_distance > 0 else 0.0
        # Estimate round-trip spread and configured adverse execution slippage
        # before accepting the trade. Commission is already included in cash
        # risk sizing; this check focuses on the price-distance reward budget.
        estimated_price_cost = (float(tick.ask) - float(tick.bid)) + 2.0 * RISK.deviation_points * float(sym.info.point)
        net_reward_distance = tp_distance - estimated_price_cost
        cost_adjusted_reward_risk = net_reward_distance / (sl_distance + estimated_price_cost) if net_reward_distance > 0 else 0.0
        if sl_distance <= 0 or sl_distance > maximum_stop_distance:
            raise OrderError(
                f"Stop distance {sl_distance:.8f} exceeds bounded maximum {maximum_stop_distance:.8f}"
            )
        if not RISK.min_reward_risk_ratio <= reward_risk <= RISK.max_reward_risk_ratio:
            raise OrderError(
                f"Reward/risk ratio {reward_risk:.2f} is outside configured bounds "
                f"[{RISK.min_reward_risk_ratio:.2f}, {RISK.max_reward_risk_ratio:.2f}]"
            )
        if cost_adjusted_reward_risk < RISK.min_reward_risk_ratio:
            raise OrderError(
                f"Estimated spread/slippage leaves cost-adjusted reward/risk "
                f"{cost_adjusted_reward_risk:.2f}, below minimum {RISK.min_reward_risk_ratio:.2f}"
            )
        max_risk_lots = calculate_lot_size(symbol, sl_distance, direction)
        lots = requested_volume if requested_volume is not None else max_risk_lots
        if requested_volume is not None and requested_volume > max_risk_lots:
            raise OrderError(
                f"AI volume {requested_volume} exceeds risk-capped volume {max_risk_lots}"
            )
        if lots < sym.info.volume_min or lots > sym.info.volume_max:
            raise OrderError(f"AI volume {lots} is outside broker bounds for {symbol}")
        # Always round down: an AI-proposed volume must never be rounded into
        # a larger-than-approved risk exposure.
        lots = math.floor(lots / sym.step) * sym.step
        lots = round(lots, sym.step_decimals)
    except OrderError as e:
        logger.error("Pre-trade calculation failed for %s: %s", symbol, e)
        return None

    if lots <= 0:
        logger.warning(
            "Computed lot size is 0 for %s — skipping trade (risk too small vs. min lot).", symbol
        )
        return None

    try:
        total_open_risk = _managed_open_risk(account_positions, pending_orders)
    except OrderError as exc:
        logger.error("Aggregate-risk check blocked %s: %s", symbol, exc)
        return None
    account_equity = get_account_equity()
    proposed_risk = (
        abs(entry_price - sl) / sym.tick_size * sym.tick_value * lots
        + 2 * float(getattr(RISK, "commission_per_lot_per_side", 0.0)) * lots
        + RISK.deviation_points / sym.tick_size * sym.info.point * sym.tick_value * lots
    )
    aggregate_limit = account_equity * RISK.max_aggregate_risk_pct / 100.0
    if total_open_risk + proposed_risk > aggregate_limit:
        logger.warning(
            "Skipping %s %s: aggregate stop risk %.2f + proposed %.2f exceeds cap %.2f",
            symbol, direction.value, total_open_risk, proposed_risk, aggregate_limit,
        )
        return None
    try:
        symbol_open_risk = _managed_open_risk(symbol_positions, symbol_pending)
    except OrderError as exc:
        logger.error("Per-symbol risk check blocked %s: %s", symbol, exc)
        return None
    symbol_risk_cap_pct = getattr(RISK, "max_symbol_risk_pct", None)
    if symbol_risk_cap_pct is None:
        symbol_risk_cap_pct = getattr(RISK, "max_aggregate_risk_pct", None)
    if symbol_risk_cap_pct is None:
        symbol_risk_cap_pct = getattr(RISK, "risk_per_trade_pct", 1.0)
    symbol_limit = account_equity * symbol_risk_cap_pct / 100.0
    if symbol_open_risk + proposed_risk > symbol_limit:
        logger.warning(
            "Skipping %s %s: symbol stop risk %.2f + proposed %.2f exceeds cap %.2f",
            symbol, direction.value, symbol_open_risk, proposed_risk, symbol_limit,
        )
        return None

    try:
        from data_provider import validate_symbol_trade_constraints

        validate_symbol_trade_constraints(symbol, entry_price, sl, tp, direction.value)
    except Exception as exc:  # noqa: BLE001 - pragma: no cover - live MT5 broker guard
        logger.warning("Broker validation blocked %s %s: %s", symbol, direction.value, exc)
        return None

    order_type = mt5.ORDER_TYPE_BUY if direction == TradeDirection.BUY else mt5.ORDER_TYPE_SELL

    request = {
        "action": mt5.TRADE_ACTION_DEAL,
        "symbol": symbol,
        "volume": lots,
        "type": order_type,
        "price": entry_price,
        "sl": sl,
        "tp": tp,
        # MT5 deviation is an upper slippage tolerance in points.  Preserve
        # the operator's configured cap exactly; silently increasing it can
        # authorize a worse fill than the approved risk profile allows.
        "deviation": int(RISK.deviation_points),
        "magic": RISK.magic_number,
        "comment": "ai-proposal-bot",
        "type_time": mt5.ORDER_TIME_GTC,
        "type_filling": _resolve_filling_mode(symbol, sym.info),
    }

    # Broker-side preflight catches account/symbol constraints which can only
    # be known by the trade server at this instant. A successful check still
    # does not replace the retcode validation after order_send.
    check = mt5.order_check(request)
    try:
        append_audit_event("broker_order_check", {
            "symbol": symbol,
            "direction": direction.value,
            "request": request,
            "retcode": getattr(check, "retcode", None),
            "comment": getattr(check, "comment", None),
            "last_error": None if check is not None else str(mt5.last_error()),
        })
    except OSError as exc:
        set_control("PAUSED", reason=f"Order check audit failed; live order blocked: {exc}", source="AUDIT_FAILURE")
        logger.critical("Order blocked because broker preflight result could not be journaled", exc_info=True)
        return None
    acceptable_check_codes = {0, getattr(mt5, "TRADE_RETCODE_DONE", 0)}
    if check is None or getattr(check, "retcode", None) not in acceptable_check_codes:
        reason = getattr(check, "comment", "") or str(mt5.last_error())
        logger.error(
            "Broker order_check rejected %s %s: %s",
            symbol, direction.value, reason,
        )
        add_log("ERROR", f"Order rejected: {reason}")
        return None

    signal_id = str((audit_context or {}).get("signal_id", ""))
    # Gate test/demo signals: they must never trigger any order execution.
    if (audit_context or {}).get("is_test_signal", False):
        logger.error("Order blocked: test/demo signal_id %s cannot execute orders", signal_id)
        return None

    if not EXECUTION.live_orders_enabled:
        logger.warning(
            "PAPER MODE: order_send suppressed for %s %s. Request details omitted from ledger.",
            symbol, direction.value,
        )
        return {"paper": True, "request": request}

    pilot_ok, pilot_reason = check_pilot_guard(symbol)
    if not pilot_ok:
        logger.warning("Order blocked by pilot guard: %s", pilot_reason)
        add_log("WARN", f"Order blocked by pilot guard: {pilot_reason}")
        return None

    if len(signal_id) != 16 or any(char not in "0123456789abcdef" for char in signal_id):
        logger.error("Live order blocked: stable 16-character signal_id is required")
        return None
    # Preserve the id in broker history so ambiguous sends can be reconciled
    # to the exact intent without relying on symbol/time heuristics.
    request["comment"] = f"AQ-{signal_id}"
    try:
        reserved = _reserve_execution_intent(signal_id, {
            "symbol": symbol,
            "direction": direction.value,
            "volume": lots,
            "stop_loss": sl,
            "take_profit": tp,
            "magic": RISK.magic_number,
        })
    except OSError as exc:
        logger.critical("Live order blocked: could not durably reserve execution intent: %s", exc)
        set_control("PAUSED", reason="Execution intent persistence failed", source="INTENT_PERSISTENCE")
        return None
    if not reserved:
        prior = execution_intents().get(signal_id, {})
        status = prior.get("status", "UNKNOWN")
        logger.error("Duplicate signal blocked id=%s previous_status=%s", signal_id, status)
        if status in {"SUBMITTING", "UNKNOWN", "PARTIAL"}:
            set_control("PAUSED", reason=f"Signal {signal_id} needs broker reconciliation", source="INTENT_RECONCILIATION")
        return None

    try:
        append_audit_event("market_order_request", {
            "signal_id": signal_id,
            "request": request,
            "expected_entry": entry_price,
            "expected_risk_cash": proposed_risk,
            "spread_points": spread_points,
        })
    except OSError as exc:
        _update_execution_intent(signal_id, "REJECTED", reason="audit journal unavailable")
        set_control("PAUSED", reason=f"Audit journal unavailable; order was not sent: {exc}", source="AUDIT_FAILURE")
        logger.critical("Live order blocked because request audit could not be persisted", exc_info=True)
        return None

    t_order_start = time.perf_counter()
    try:
        result = mt5.order_send(request)
    except Exception as exc:  # an exception leaves broker acceptance ambiguous
        ORDER_EXECUTION_LATENCY.labels(symbol=symbol, action=direction.value).observe(time.perf_counter() - t_order_start)
        try:
            append_audit_event("market_order_response", {
                "signal_id": signal_id,
                "outcome": "exception",
                "error": str(exc)[:500],
            })
        except OSError:
            logger.critical("Could not journal ambiguous order exception", exc_info=True)
        _update_execution_intent(signal_id, "UNKNOWN", broker_error=str(exc)[:500])
        reason = f"Order outcome for signal {signal_id} is unknown after MT5 exception; reconcile broker history"
        set_control("PAUSED", reason=reason, source="INTENT_RECONCILIATION")
        logger.exception(reason)
        return None

    ORDER_EXECUTION_LATENCY.labels(symbol=symbol, action=direction.value).observe(time.perf_counter() - t_order_start)
    if result is None:
        logger.error("order_send returned None for %s: %s", symbol, mt5.last_error())
        try:
            append_audit_event("market_order_response", {
                "signal_id": signal_id,
                "outcome": "no_result",
                "last_error": str(mt5.last_error()),
            })
        except OSError:
            logger.critical("Could not journal missing order result", exc_info=True)
        _update_execution_intent(signal_id, "UNKNOWN", broker_error=str(mt5.last_error()))
        set_control("PAUSED", reason=f"Order outcome for signal {signal_id} is unknown; reconcile broker history", source="INTENT_RECONCILIATION")
        return None

    try:
        result_dict = result._asdict() if hasattr(result, "_asdict") else {
            key: getattr(result, key, None)
            for key in ("retcode", "order", "deal", "volume", "price", "bid", "ask", "comment", "request_id")
        }
        append_audit_event("market_order_response", {"signal_id": signal_id, "response": result_dict})
    except OSError as exc:
        _update_execution_intent(
            signal_id,
            "UNKNOWN",
            order=int(getattr(result, "order", 0) or 0),
            deal=int(getattr(result, "deal", 0) or 0),
            audit_error=str(exc)[:500],
        )
        set_control("PAUSED", reason=f"Broker response audit failed for {signal_id}; reconcile broker history", source="AUDIT_FAILURE")
        logger.critical("Broker response could not be durably journaled; order needs reconciliation", exc_info=True)
        return None

    if result.retcode == getattr(mt5, "TRADE_RETCODE_DONE_PARTIAL", -1):
        reason = (
            f"Partial fill for {symbol} {direction.value}; broker reconciliation required "
            f"(order={result.order}, filled={result.volume})"
        )
        logger.critical(reason)
        add_log("ERROR", reason)
        set_control("PAUSED", reason=reason, source="PARTIAL_FILL_RECOVERY")
        _record_fill_risk_or_halt(result, symbol, sl_distance, audit_context)
        _record_filled_trade()
        _update_execution_intent(signal_id, "PARTIAL", order=int(result.order or 0), deal=int(result.deal or 0), filled_volume=float(result.volume or 0.0))
        partial_result = result._asdict()
        partial_result["partial_fill"] = True
        return partial_result

    if result.retcode != mt5.TRADE_RETCODE_DONE:
        code_name = _retcode_to_text(result.retcode)
        logger.error(
            "Order rejected for %s %s: retcode=%s (%s) comment=%s",
            symbol,
            direction.value,
            result.retcode,
            code_name,
            result.comment,
        )
        add_log("ERROR", f"Order rejected: {result.comment or code_name}")
        ORDERS_PLACED.labels(
            symbol=symbol, direction=direction.value, result="rejected"
        ).inc()
        if result.retcode in {
            mt5.TRADE_RETCODE_REQUOTE,
            mt5.TRADE_RETCODE_PRICE_CHANGED,
            mt5.TRADE_RETCODE_OFF_QUOTES,
            mt5.TRADE_RETCODE_TIMEOUT,
            mt5.TRADE_RETCODE_CONNECTION,
            mt5.TRADE_RETCODE_BUSY,
        }:
            logger.warning(
                "Broker returned a transient execution error for %s; order skipped.", symbol
            )
        ambiguous = result.retcode in {
            mt5.TRADE_RETCODE_TIMEOUT,
            mt5.TRADE_RETCODE_CONNECTION,
            getattr(mt5, "TRADE_RETCODE_PLACED", -2),
        }
        _update_execution_intent(
            signal_id,
            "UNKNOWN" if ambiguous else "REJECTED",
            broker_retcode=int(result.retcode),
            broker_comment=str(result.comment or ""),
        )
        if ambiguous:
            set_control("PAUSED", reason=f"Order outcome for signal {signal_id} is unknown; reconcile broker history", source="INTENT_RECONCILIATION")
        return None

    # --- Post-fill slippage verification ---
    fill_price = float(result.price or entry_price)
    slippage = abs(fill_price - entry_price)
    max_slippage = RISK.deviation_points * _get_symbol(symbol).info.point
    if slippage > max_slippage:
        logger.warning(
            "Slippage %.5f exceeds tolerance %.5f on %s (fill=%.5f expected=%.5f)",
            slippage,
            max_slippage,
            symbol,
            fill_price,
            entry_price,
        )
        reason = f"Fill slippage {slippage:.8f} exceeded tolerance {max_slippage:.8f} on {symbol}"
        add_log("ERROR", reason)
        set_control("PAUSED", reason=reason, source="SLIPPAGE_GUARD")

    logger.info(
        "Order filled: %s %s %.2f lots @ %.5f | SL=%.5f TP=%.5f | ticket=%s | slippage=%.5f",
        symbol,
        direction.value,
        lots,
        fill_price,
        sl,
        tp,
        result.order,
        slippage,
    )
    risk_state_saved = _record_fill_risk_or_halt(result, symbol, sl_distance, audit_context)
    _record_filled_trade()
    if getattr(RISK, "pilot_mode_enabled", False):
        global _pilot_fills_count, _pilot_review_halted
        with _daily_guard_lock:
            _pilot_fills_count += 1
            PILOT_FILLED_ORDERS.labels(symbol=symbol).inc()
            if _pilot_fills_count >= getattr(RISK, "pilot_max_supervised_fills", 50):
                _pilot_review_halted = True
                reason = f"Live pilot {RISK.pilot_max_supervised_fills}-fill observation completed; human review required before resuming"
                set_control("PAUSED", reason=reason, source="PILOT_LATCH")
                logger.warning(reason)
            _persist_risk_state()
    _update_execution_intent(
        signal_id,
        "FILLED" if risk_state_saved else "UNKNOWN",
        order=int(result.order or 0),
        deal=int(result.deal or 0),
        fill_price=fill_price,
        filled_volume=float(getattr(result, "volume", lots) or lots),
    )
    audit_record = {
        "ticket": int(result.order or 0),
        "symbol": symbol,
        "direction": direction.value,
        "fill_price": fill_price,
        "volume": lots,
        "sl": sl,
        "tp": tp,
        "atr": atr,
        "reason": signal_reason or "not supplied",
        **(audit_context or {}),
    }
    logger.info("TRADE_AUDIT %s", json.dumps(audit_record, sort_keys=True, default=str))
    ORDERS_PLACED.labels(
        symbol=symbol, direction=direction.value, result="filled"
    ).inc()
    return result._asdict()


# ---------------------------------------------------------------------------
# Trailing stop management
# ---------------------------------------------------------------------------
@mt5_serialized
def manage_trailing_stops(symbol: str | None = None) -> None:
    """
    For every open position opened by this bot (matched by magic number):
    once floating profit reaches RISK.trailing_trigger_rr multiples of the
    original SL distance, move the stop to lock in profit and trail it by
    RISK.trailing_atr_multiplier * ATR behind price from then on.

    Call this once per loop iteration from main.py.
    """
    if not EXECUTION.live_orders_enabled:
        logger.debug("Skipping trailing-stop updates in paper mode")
        return
    control = control_state()
    if not control.get("managementAllowed", False):
        logger.info("Skipping trailing-stop updates: runtime control=%s", control.get("status", "HALTED"))
        return

    require_mt5_runtime()
    ensure_connected()
    positions = get_open_positions(symbol=symbol, magic=RISK.magic_number)
    if symbol is None:
        open_identifiers = {int(getattr(p, "identifier", p.ticket)) for p in positions}
        stale = set(_original_risk_by_position) - open_identifiers
        for position_id in stale:
            with _position_state_lock:
                _original_risk_by_position.pop(position_id, None)
        if stale:
            _save_position_state()
    if not positions:
        return  # fast-path: nothing to manage

    # Pre-fetch cached symbol info once per distinct symbol (not per position)
    sym_map: dict[str, _SymbolData] = {}
    for pos in positions:
        if pos.symbol not in sym_map:
            try:
                sym_map[pos.symbol] = _get_symbol(pos.symbol)
            except OrderError:
                logger.warning("Skipping trailing for %s: symbol info unavailable.", pos.symbol)

    for pos in positions:
        sym = sym_map.get(pos.symbol)
        if sym is None:
            continue

        tick = mt5.symbol_info_tick(pos.symbol)
        if tick is None:
            logger.warning("Skipping trailing check for %s: missing tick info.", pos.symbol)
            continue

        is_buy = pos.type == mt5.POSITION_TYPE_BUY
        current_price = tick.bid if is_buy else tick.ask

        fallback = abs(pos.price_open - pos.sl) if pos.sl else 0.0
        original_risk = _get_original_risk(int(getattr(pos, "identifier", pos.ticket)), fallback)
        if not original_risk or original_risk <= 0:
            continue

        current_profit_distance = (
            (current_price - pos.price_open) if is_buy else (pos.price_open - current_price)
        )
        rr_multiple = current_profit_distance / original_risk

        if rr_multiple < RISK.trailing_trigger_rr:
            continue  # not yet at 1:1, leave SL alone

        atr_estimate = original_risk / RISK.atr_sl_multiplier
        trail_distance = atr_estimate * RISK.trailing_atr_multiplier

        if is_buy:
            new_sl = _snap_price(current_price - trail_distance, sym.tick_size, "down", sym.info.digits)
            should_update = new_sl > pos.sl
        else:
            new_sl = _snap_price(current_price + trail_distance, sym.tick_size, "up", sym.info.digits)
            should_update = new_sl < pos.sl

        if not should_update:
            continue

        request = {
            "action": mt5.TRADE_ACTION_SLTP,
            "symbol": pos.symbol,
            "position": pos.ticket,
            "sl": new_sl,
            "tp": pos.tp,
        }
        try:
            append_audit_event("position_modify_request", {
                "position": int(pos.ticket), "symbol": pos.symbol, "request": request,
            })
        except OSError as exc:
            reason = f"Stop modification not sent because audit persistence failed: {exc}"
            set_control("PAUSED", reason=reason, source="AUDIT_FAILURE")
            logger.critical(reason)
            return
        try:
            result = mt5.order_send(request)
        except Exception as exc:
            reason = f"Stop modification outcome is ambiguous for position {pos.ticket}; broker review required: {exc}"
            set_control("PAUSED", reason=reason, source="MODIFICATION_RECONCILIATION")
            logger.exception(reason)
            return
        try:
            append_audit_event("position_modify_response", {
                "position": int(pos.ticket),
                "symbol": pos.symbol,
                "retcode": getattr(result, "retcode", None),
                "comment": getattr(result, "comment", None),
                "last_error": None if result is not None else str(mt5.last_error()),
            })
        except OSError as exc:
            set_control("PAUSED", reason=f"Stop modification response audit failed: {exc}", source="AUDIT_FAILURE")
            logger.critical("Stop modification result could not be journaled", exc_info=True)
            return
        if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
            logger.error(
                "Trailing SL update failed for ticket %s: %s",
                pos.ticket,
                result.comment if result else mt5.last_error(),
            )
        else:
            logger.info(
                "Trailed SL for ticket %s (%s): %.5f -> %.5f (RR=%.2f)",
                pos.ticket,
                pos.symbol,
                pos.sl,
                new_sl,
                rr_multiple,
            )


def validate_broker_preflight(symbol: str = "EURUSD") -> dict[str, Any]:
    """Run an exhaustive preflight check against the broker environment for live readiness.

    Validates:
      1. Terminal connectivity and runtime availability
      2. Account identity pins (login, server, trade mode, margin mode, currency, leverage)
      3. Algorithmic trading permissions (terminal and account level)
      4. Symbol specifications (trade mode, spread, tick size, tick value, digits)
      5. Filling mode support (FOK, IOC, RETURN)
      6. Stop level vs ATR risk constraints
    """
    if mt5 is None:
        return {
            "status": "unavailable",
            "ready_for_execution": False,
            "issues": ["MetaTrader5 runtime not available (non-Windows host without MT5 Linux bridge)"],
            "checks": {
                "terminal_runtime": False,
                "account_pins": None,
                "trade_permissions": None,
                "symbol_specifications": None,
                "filling_mode": None,
            },
        }

    issues: list[str] = []
    checks: dict[str, Any] = {}

    try:
        ensure_connected()
    except Exception as exc:
        return {
            "status": "disconnected",
            "ready_for_execution": False,
            "issues": [f"Cannot connect to MT5 terminal: {exc}"],
            "checks": {"terminal_connected": False},
        }

    account = mt5.account_info()
    terminal = mt5.terminal_info()

    if account is None or terminal is None:
        return {
            "status": "error",
            "ready_for_execution": False,
            "issues": ["Account or terminal info returned None from MT5"],
            "checks": {"account_info": False},
        }

    # 1. Pinned identity checks
    pins_ok = True
    account_issues = []
    actual_login = int(getattr(account, "login", 0) or 0)
    actual_server = str(getattr(account, "server", "") or "")
    actual_currency = str(getattr(account, "currency", "") or "")
    actual_leverage = int(getattr(account, "leverage", 0) or 0)

    if CREDENTIALS.expected_login is None or actual_login != CREDENTIALS.expected_login:
        pins_ok = False
        account_issues.append(f"Login mismatch or unset: actual {actual_login} != expected {CREDENTIALS.expected_login}")
    if CREDENTIALS.expected_server is None or actual_server != CREDENTIALS.expected_server:
        pins_ok = False
        account_issues.append(f"Server mismatch or unset: actual '{actual_server}' != expected '{CREDENTIALS.expected_server}'")
    if CREDENTIALS.expected_currency is None or actual_currency != CREDENTIALS.expected_currency:
        pins_ok = False
        account_issues.append(f"Currency mismatch or unset: actual '{actual_currency}' != expected '{CREDENTIALS.expected_currency}'")
    if CREDENTIALS.expected_leverage is None or actual_leverage != CREDENTIALS.expected_leverage:
        pins_ok = False
        account_issues.append(f"Leverage mismatch or unset: actual 1:{actual_leverage} != expected 1:{CREDENTIALS.expected_leverage}")

    checks["account_pins"] = {
        "passed": pins_ok,
        "login": account.login,
        "server": account.server,
        "currency": account.currency,
        "leverage": account.leverage,
        "balance": account.balance,
        "equity": account.equity,
        "issues": account_issues,
    }
    issues.extend(account_issues)

    # 2. Permissions
    term_trade_allowed = bool(getattr(terminal, "trade_allowed", False))
    acct_trade_allowed = bool(getattr(account, "trade_allowed", False))
    acct_expert_allowed = bool(getattr(account, "trade_expert", False))
    perms_ok = term_trade_allowed and acct_trade_allowed and acct_expert_allowed
    if not term_trade_allowed:
        issues.append("Terminal Algo Trading is disabled in MT5 toolbar")
    if not acct_trade_allowed:
        issues.append("Trading is disabled on this broker account")
    if not acct_expert_allowed:
        issues.append("EA/Automated trading is disabled for this account")

    checks["trade_permissions"] = {
        "passed": perms_ok,
        "terminal_algo_trading": term_trade_allowed,
        "account_trade_allowed": acct_trade_allowed,
        "account_trade_expert": acct_expert_allowed,
    }

    # 3. Symbol checks
    info = mt5.symbol_info(symbol)
    if info is None:
        issues.append(f"Symbol {symbol} not found on broker server")
        checks["symbol_specifications"] = {"passed": False, "symbol": symbol}
    else:
        bid = float(getattr(info, "bid", 0.0) or 0.0)
        ask = float(getattr(info, "ask", 0.0) or 0.0)
        point = float(getattr(info, "point", 0.0) or 0.0)
        spread_points = (ask - bid) / point if point > 0.0 else 0.0
        stops_level = int(getattr(info, "trade_stops_level", 0) or 0)
        tick_size = float(getattr(info, "trade_tick_size", 0.0) or 0.0)
        tick_value = float(getattr(info, "trade_tick_value_loss", 0.0) or getattr(info, "trade_tick_value", 0.0) or 0.0)

        filling_mode = _resolve_filling_mode(info)
        spread_ok = spread_points <= RISK.max_spread_points
        if not spread_ok:
            issues.append(f"Spread {spread_points:.1f} pts exceeds cap {RISK.max_spread_points:.1f} pts")

        checks["symbol_specifications"] = {
            "passed": spread_ok and point > 0.0 and tick_size > 0.0 and tick_value > 0.0,
            "symbol": symbol,
            "bid": bid,
            "ask": ask,
            "point": point,
            "digits": int(getattr(info, "digits", 0) or 0),
            "spread_points": round(spread_points, 1),
            "max_spread_points": RISK.max_spread_points,
            "stops_level_points": stops_level,
            "tick_size": tick_size,
            "tick_value": tick_value,
            "trade_mode": int(getattr(info, "trade_mode", 0) or 0),
            "resolved_filling_mode": filling_mode,
        }

    ready = len(issues) == 0
    return {
        "status": "ready" if ready else "blocked",
        "ready_for_execution": ready,
        "issues": issues,
        "checks": checks,
    }
