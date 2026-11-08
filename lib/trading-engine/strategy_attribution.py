"""Durable idempotent strategy-to-position attribution for realized P&L."""

from __future__ import annotations

import json
import os
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_PATH = Path(os.getenv("STRATEGY_ATTRIBUTION_FILE", "strategy_attribution.json"))
_lock = threading.RLock()


def _empty() -> dict[str, Any]:
    return {"schema_version": 1, "open_positions": {}, "processed_position_ids": [], "closed_trades": []}


def _load() -> dict[str, Any]:
    if not _PATH.exists():
        return _empty()
    try:
        state = json.loads(_PATH.read_text(encoding="utf-8"))
        if state.get("schema_version") != 1 or not isinstance(state.get("open_positions"), dict) or not isinstance(state.get("closed_trades"), list):
            raise ValueError("invalid strategy attribution schema")
        return state
    except Exception as exc:
        raise RuntimeError(f"Strategy attribution ledger {_PATH} is corrupt") from exc


def _save(state: dict[str, Any]) -> None:
    _PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = _PATH.with_suffix(_PATH.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(state, handle, sort_keys=True, separators=(",", ":"), allow_nan=False)
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(temporary, 0o600)
    temporary.replace(_PATH)


def record_open_position(position_id: int, metadata: dict[str, Any]) -> None:
    with _lock:
        state = _load()
        key = str(int(position_id))
        existing = state["open_positions"].get(key)
        clean = {**metadata, "position_id": int(position_id)}
        if existing and existing != clean:
            raise RuntimeError(f"Position {position_id} already has conflicting strategy attribution")
        state["open_positions"][key] = clean
        _save(state)


def record_closed_position(position_id: int, net_pnl: float, closed_at_msc: int) -> bool:
    """Append one final P&L outcome, returning false on an idempotent replay."""
    with _lock:
        state = _load()
        key = str(int(position_id))
        if key in state["processed_position_ids"]:
            return False
        metadata = state["open_positions"].pop(key, {})
        try:
            closed_at = datetime.fromtimestamp(int(closed_at_msc) / 1000.0, UTC).isoformat()
        except (ValueError, OSError, OverflowError):
            closed_at = datetime.now(UTC).isoformat()
        trade = {
            **metadata,
            "position_id": int(position_id),
            "strategy": str(metadata.get("strategy") or "unattributed"),
            "net_pnl": float(net_pnl),
            "closed_at": closed_at,
        }
        state["closed_trades"].append(trade)
        state["processed_position_ids"].append(key)
        _save(state)
        return True


def report() -> dict[str, Any]:
    with _lock:
        state = _load()
        groups: dict[str, list[dict[str, Any]]] = {}
        for trade in state["closed_trades"]:
            groups.setdefault(str(trade.get("strategy") or "unattributed"), []).append(trade)
        attribution: dict[str, dict[str, Any]] = {}
        for strategy, trades in groups.items():
            pnls = [float(row["net_pnl"]) for row in trades]
            wins = [value for value in pnls if value > 0]
            losses = [value for value in pnls if value < 0]
            gross_loss = abs(sum(losses))
            attribution[strategy] = {
                "closed_trades": len(trades),
                "net_pnl": sum(pnls),
                "gross_profit": sum(wins),
                "gross_loss": gross_loss,
                "win_rate_pct": len(wins) / len(trades) * 100.0,
                "profit_factor": sum(wins) / gross_loss if gross_loss else None,
                "average_trade_pnl": sum(pnls) / len(pnls) if pnls else 0.0,
            }
        return {
            "strategy_attribution": attribution,
            "unattributed_open_position_ids": list(state["open_positions"]),
            "closed_trade_count": len(state["closed_trades"]),
            "closed_trades": state["closed_trades"][-500:],
        }
