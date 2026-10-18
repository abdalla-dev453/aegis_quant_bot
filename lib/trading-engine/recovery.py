"""Fail-closed broker reconciliation and restart readiness checks."""

from __future__ import annotations

import json
import logging
import os
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from config import DEPLOYMENT, EXECUTION, LOGGING, RISK, TRADING_SYMBOLS
from data_provider import (
    mt5,
    mt5_operation_lock,
    resolve_and_validate_symbols,
    resolved_symbol,
    validate_live_account_profile,
)
from runtime_state import control_state, update

logger = logging.getLogger("trading_bot.recovery")
_STATE_FILE = Path(os.getenv("BROKER_SNAPSHOT_FILE", "broker_snapshot.json"))


def disk_space_status() -> dict[str, Any]:
    """Check free space for the engine and each configured durable state path."""
    candidates = [
        Path(__file__).resolve().parent,
        Path(LOGGING.log_file),
        *(Path(os.getenv(key, default)) for key, default in (
            ("RISK_STATE_FILE", "risk_guard_state.json"),
            ("CONTROL_STATE_FILE", "control_state.json"),
            ("AUDIT_LOG_FILE", "audit.jsonl"),
            ("EXECUTION_INTENT_FILE", "execution_intents.json"),
            ("BROKER_SNAPSHOT_FILE", "broker_snapshot.json"),
        )),
    ]
    locations: list[dict[str, Any]] = []
    seen_volumes: set[str] = set()
    for candidate in candidates:
        path = candidate.expanduser().resolve()
        usage_path = path if path.exists() and path.is_dir() else path.parent
        while not usage_path.exists() and usage_path != usage_path.parent:
            usage_path = usage_path.parent
        volume = str(usage_path.stat().st_dev)
        if volume in seen_volumes:
            continue
        seen_volumes.add(volume)
        usage = shutil.disk_usage(usage_path)
        locations.append({
            "path": str(usage_path),
            "free_gb": round(usage.free / (1024 ** 3), 2),
            "total_gb": round(usage.total / (1024 ** 3), 2),
        })
    free_gb = min((row["free_gb"] for row in locations), default=0.0)
    return {
        "ok": free_gb >= DEPLOYMENT.min_free_disk_gb,
        "free_gb": round(free_gb, 2),
        "locations": locations,
        "minimum_free_gb": DEPLOYMENT.min_free_disk_gb,
    }


def _save_broker_snapshot(positions: list[dict[str, Any]], orders: list[dict[str, Any]]) -> None:
    temporary = _STATE_FILE.with_suffix(_STATE_FILE.suffix + ".tmp")
    temporary.parent.mkdir(parents=True, exist_ok=True)
    with temporary.open("w", encoding="utf-8") as state_file:
        json.dump({"positions": positions, "orders": orders}, state_file, sort_keys=True)
        state_file.flush()
        os.fsync(state_file.fileno())
    os.chmod(temporary, 0o600)
    temporary.replace(_STATE_FILE)


def reconcile_after_restart(acknowledge_broker_changes: bool = False) -> dict[str, Any]:
    """Check broker truth and persist a snapshot; never recreate broker exposure."""
    checks: dict[str, Any] = {}
    mismatches: list[str] = []
    try:
        symbols = resolve_and_validate_symbols()
        checks["symbols_resolved"] = symbols
        if EXECUTION.live_orders_enabled:
            account = validate_live_account_profile()
            checks["account"] = {
                "login": int(account.login), "server": str(account.server),
                "currency": str(account.currency), "leverage": int(account.leverage),
            }

        with mt5_operation_lock():
            positions = mt5.positions_get()
            orders = mt5.orders_get()
            terminal = mt5.terminal_info()
        if positions is None or orders is None:
            raise RuntimeError(f"Broker positions/orders unavailable: {mt5.last_error()}")
        if terminal is None or not bool(getattr(terminal, "connected", False)):
            raise RuntimeError("MT5 terminal is not connected to the trade server")

        broker_positions = sorted(
            [{"ticket": int(p.ticket), "identifier": int(getattr(p, "identifier", p.ticket)),
              "symbol": str(p.symbol), "volume": float(p.volume), "type": int(p.type)} for p in positions],
            key=lambda p: p["ticket"],
        )
        broker_orders = sorted(
            [{"ticket": int(o.ticket), "symbol": str(o.symbol), "volume": float(o.volume_current),
              "type": int(o.type)} for o in orders],
            key=lambda o: o["ticket"],
        )

        previous: dict[str, Any] | None = None
        if _STATE_FILE.exists():
            previous = json.loads(_STATE_FILE.read_text(encoding="utf-8"))
            old_positions = {int(row["ticket"]) for row in previous.get("positions", [])}
            old_orders = {int(row["ticket"]) for row in previous.get("orders", [])}
            new_positions = {row["ticket"] for row in broker_positions}
            new_orders = {row["ticket"] for row in broker_orders}
            if old_positions != new_positions:
                mismatches.append(
                    f"position tickets changed: removed={sorted(old_positions-new_positions)}, "
                    f"added={sorted(new_positions-old_positions)}"
                )
            if old_orders != new_orders:
                mismatches.append(
                    f"pending order tickets changed: removed={sorted(old_orders-new_orders)}, "
                    f"added={sorted(new_orders-old_orders)}"
                )

        fresh: dict[str, Any] = {}
        now = datetime.now(UTC).timestamp()
        for config in TRADING_SYMBOLS:
            symbol = resolved_symbol(config.name)
            with mt5_operation_lock():
                info = mt5.symbol_info(symbol)
            if info is None or not bool(getattr(info, "visible", False)):
                raise RuntimeError(f"Required symbol {symbol} is unavailable or not visible")
            trade_mode = int(getattr(info, "trade_mode", 0) or 0)
            if trade_mode in {
                getattr(mt5, "SYMBOL_TRADE_MODE_DISABLED", 0),
                getattr(mt5, "SYMBOL_TRADE_MODE_CLOSEONLY", 3),
            }:
                raise RuntimeError(f"Required symbol {symbol} is disabled or close-only")
            if float(getattr(info, "point", 0) or 0) <= 0:
                raise RuntimeError(f"Invalid broker point size for {symbol}")
            with mt5_operation_lock():
                rates = mt5.copy_rates_from_pos(symbol, mt5.TIMEFRAME_H1, 1, 1)
                tick = mt5.symbol_info_tick(symbol)
            if rates is None or len(rates) == 0 or tick is None:
                raise RuntimeError(f"No recent H1 candle/tick available for {symbol}")
            age = now - float(rates[0]["time"])
            tick_age = now - float(getattr(tick, "time", 0) or 0)
            spread = (float(tick.ask) - float(tick.bid)) / float(info.point)
            fresh[symbol] = {"candle_age_seconds": age, "tick_age_seconds": tick_age, "spread_points": spread}
            if age < 0 or age > DEPLOYMENT.max_candle_age_seconds:
                raise RuntimeError(f"Stale H1 candle for {symbol}: age={age:.0f}s")
            if tick_age < 0 or tick_age > DEPLOYMENT.max_tick_age_seconds:
                raise RuntimeError(f"Stale tick for {symbol}: age={tick_age:.0f}s")
            if spread < 0 or spread > RISK.max_spread_points:
                raise RuntimeError(f"Spread outside configured limit for {symbol}: {spread:.1f} points")

        disk = disk_space_status()
        checks["disk_space"] = disk
        if not disk["ok"]:
            raise RuntimeError(
                f"Low disk space: {disk['free_gb']:.2f} GB free; "
                f"minimum is {disk['minimum_free_gb']:.2f} GB"
            )

        if not mismatches or acknowledge_broker_changes:
            _save_broker_snapshot(broker_positions, broker_orders)
        if mismatches:
            logger.warning("Broker state differs from saved restart snapshot: %s", "; ".join(mismatches))
        checks.update({
            "positions": broker_positions, "pending_orders": broker_orders,
            "market_data": fresh, "mismatches": mismatches,
        })
        result = {
            "ready": not mismatches or acknowledge_broker_changes,
            "mode": "READY" if not mismatches or acknowledge_broker_changes else "SAFE_MODE",
            "checked_at": datetime.now(UTC).isoformat(),
            "checks": checks,
            "reason": (
                "Broker state differences acknowledged by operator" if mismatches and acknowledge_broker_changes
                else "; ".join(mismatches) if mismatches else None
            ),
        }
    except Exception as exc:
        result = {
            "ready": False, "mode": "SAFE_MODE", "checked_at": datetime.now(UTC).isoformat(),
            "checks": checks, "reason": "Internal recovery check failure",
        }
        logger.exception("Restart recovery checks failed; keeping entries paused")
    update(recovery=result)
    return result


def save_current_broker_snapshot() -> None:
    """Refresh the reference snapshot during normal operation for next restart."""
    if mt5 is None or control_state().get("status") != "RUNNING":
        return
    with mt5_operation_lock():
        positions = mt5.positions_get()
        orders = mt5.orders_get()
    if positions is None or orders is None:
        raise RuntimeError(f"Could not refresh broker snapshot: {mt5.last_error()}")
    _save_broker_snapshot(
        [{"ticket": int(p.ticket), "identifier": int(getattr(p, "identifier", p.ticket)),
          "symbol": str(p.symbol), "volume": float(p.volume), "type": int(p.type)} for p in positions],
        [{"ticket": int(o.ticket), "symbol": str(o.symbol), "volume": float(o.volume_current),
          "type": int(o.type)} for o in orders],
    )
