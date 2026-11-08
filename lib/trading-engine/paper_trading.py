"""Durable candle-based paper broker for the MT5 trading engine.

This simulator never calls MT5 order_send. It processes each closed H1 candle
once, uses conservative stop-first fills when a candle crosses both exits, and
persists positions, trades, marks, and signal IDs atomically.
"""

from __future__ import annotations

import json
import math
import os
import threading
from datetime import UTC, datetime, date, timedelta
from pathlib import Path
from typing import Any

from config import EXECUTION, RISK, SYMBOL_CORRELATIONS


_LEDGER_PATH = Path(os.getenv("PAPER_LEDGER_FILE", "paper_trades.json"))
_INITIAL_BALANCE = float(os.getenv("PAPER_INITIAL_BALANCE", "10000"))
_BENCHMARK_SYMBOL = os.getenv("PAPER_BENCHMARK_SYMBOL", "EURUSD").upper()
_MIN_QUALIFICATION_TRADES = int(os.getenv("PAPER_MIN_QUALIFICATION_TRADES", "30"))
_MIN_QUALIFICATION_DAYS = int(os.getenv("PAPER_MIN_QUALIFICATION_DAYS", "90"))
_MIN_PROFIT_FACTOR = float(os.getenv("PAPER_MIN_PROFIT_FACTOR", "1.2"))
_lock = threading.RLock()


def _empty_state() -> dict[str, Any]:
    return {
        "schema_version": 2,
        "created_at": datetime.now(UTC).isoformat(),
        "initial_balance": _INITIAL_BALANCE,
        "cash": _INITIAL_BALANCE,
        "open_positions": {},
        "closed_trades": [],
        "seen_signal_ids": [],
        "last_candle_by_symbol": {},
        "equity_marks": [],
        "benchmark_marks": [],
        "benchmark_start_price": None,
        "benchmark_latest_price": None,
    }


def _load_state() -> dict[str, Any]:
    if not _LEDGER_PATH.exists():
        return _empty_state()
    try:
        state = json.loads(_LEDGER_PATH.read_text(encoding="utf-8"))
        required = {"schema_version", "initial_balance", "cash", "open_positions", "closed_trades", "seen_signal_ids", "last_candle_by_symbol", "equity_marks", "benchmark_marks"}
        if not isinstance(state, dict) or not required.issubset(state) or state["schema_version"] != 2:
            raise ValueError("paper ledger schema is invalid")
        if not isinstance(state["open_positions"], dict) or not isinstance(state["closed_trades"], list):
            raise ValueError("paper ledger collections are invalid")
        return state
    except Exception as exc:
        raise RuntimeError(f"Paper ledger {_LEDGER_PATH} is corrupt; restore a verified copy") from exc


def _save(state: dict[str, Any]) -> None:
    _LEDGER_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = _LEDGER_PATH.with_suffix(_LEDGER_PATH.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(state, handle, sort_keys=True, separators=(",", ":"), allow_nan=False)
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(temporary, 0o600)
    temporary.replace(_LEDGER_PATH)


class PaperTradingEngine:
    def __init__(self) -> None:
        if not math.isfinite(_INITIAL_BALANCE) or _INITIAL_BALANCE <= 0:
            raise ValueError("PAPER_INITIAL_BALANCE must be finite and positive")
        if _MIN_QUALIFICATION_DAYS < 90 or _MIN_QUALIFICATION_TRADES < 1 or _MIN_PROFIT_FACTOR <= 0:
            raise ValueError("Paper qualification requires at least 90 days, positive trade count and profit factor")
        if not math.isfinite(_MIN_PROFIT_FACTOR) or not _BENCHMARK_SYMBOL:
            raise ValueError("Paper qualification benchmark and profit-factor threshold must be valid")
        self._state = _load_state() if not EXECUTION.live_orders_enabled else _empty_state()

    def process_closed_candle(
        self, symbol: str, candle_time: str, bar: dict[str, float], spread_price: float,
        atr: float | None = None,
    ) -> list[dict[str, Any]]:
        """Mark open positions and simulate exits exactly once per closed candle."""
        if EXECUTION.live_orders_enabled:
            return []
        normalized = symbol.upper()
        timestamp = datetime.fromisoformat(candle_time.replace("Z", "+00:00"))
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=UTC)
        if not all(math.isfinite(float(bar[key])) for key in ("open", "high", "low", "close")):
            raise ValueError("Paper candle contains non-finite OHLC")
        if spread_price < 0 or not math.isfinite(spread_price):
            raise ValueError("Paper spread must be finite and non-negative")
        with _lock:
            state = self._state
            if state["last_candle_by_symbol"].get(normalized) == timestamp.isoformat():
                return []
            closed: list[dict[str, Any]] = []
            for signal_id, position in list(state["open_positions"].items()):
                if position["symbol"] != normalized or timestamp.isoformat() <= position["opened_at"]:
                    continue
                outcome = self._exit_for_bar(position, bar, spread_price, timestamp.isoformat())
                if outcome is None:
                    position["last_mark"] = float(bar["close"])
                    self._update_trailing_stop(position, float(bar["close"]), atr)
                    continue
                trade = {**position, **outcome}
                del state["open_positions"][signal_id]
                state["cash"] += trade["net_pnl"]
                state["closed_trades"].append(trade)
                closed.append(trade)
            state["last_candle_by_symbol"][normalized] = timestamp.isoformat()
            self._mark_equity(timestamp, normalized, float(bar["close"]))
            _save(state)
            return closed

    @staticmethod
    def _exit_for_bar(position: dict[str, Any], bar: dict[str, float], spread: float, closed_at: str) -> dict[str, Any] | None:
        is_buy = position["direction"] == "buy"
        open_price, high, low = (float(bar[key]) for key in ("open", "high", "low"))
        stop, target = float(position["stop_loss"]), float(position["take_profit"])
        if is_buy:
            stop_hit, target_hit = low <= stop, high >= target
            if stop_hit:
                exit_price, reason = min(open_price, stop), "stop_loss"
            elif target_hit:
                exit_price, reason = max(open_price, target), "take_profit"
            else:
                return None
            exit_price -= position["slippage_price"]
            sign = 1.0
        else:
            ask_open, ask_high, ask_low = open_price + spread, high + spread, low + spread
            stop_hit, target_hit = ask_high >= stop, ask_low <= target
            if stop_hit:
                exit_price, reason = max(ask_open, stop), "stop_loss"
            elif target_hit:
                exit_price, reason = min(ask_open, target), "take_profit"
            else:
                return None
            exit_price += position["slippage_price"]
            sign = -1.0
        gross = sign * (exit_price - position["entry_price"]) * position["volume"] * position["cash_per_price_unit_per_lot"]
        commission = 2.0 * position["commission_per_lot_per_side"] * position["volume"]
        return {
            "closed_at": closed_at,
            "exit_price": exit_price,
            "exit_reason": reason,
            "gross_pnl": gross,
            "commission": commission,
            "net_pnl": gross - commission,
        }

    @staticmethod
    def _update_trailing_stop(position: dict[str, Any], close: float, atr: float | None) -> None:
        original_risk = float(position["initial_risk_distance"])
        if original_risk <= 0 or RISK.trailing_atr_multiplier <= 0:
            return
        sign = 1.0 if position["direction"] == "buy" else -1.0
        if sign * (close - float(position["entry_price"])) / original_risk < RISK.trailing_trigger_rr:
            return
        atr_value = float(atr) if atr is not None and math.isfinite(float(atr)) and float(atr) > 0 else original_risk / RISK.atr_sl_multiplier
        distance = atr_value * RISK.trailing_atr_multiplier
        candidate = close - distance if sign > 0 else close + distance
        current = float(position["stop_loss"])
        if (sign > 0 and candidate > current) or (sign < 0 and candidate < current):
            position["stop_loss"] = candidate
            position["trailing"] = True

    def open_position(
        self, *, signal_id: str, symbol: str, direction: str, volume: float,
        entry_price: float, stop_loss: float, take_profit: float, atr: float,
        cash_per_price_unit_per_lot: float, point: float, strategy: str,
        candle_time: str, reasoning: str, commission_per_lot_per_side: float | None = None,
    ) -> dict[str, Any]:
        """Persist a simulated fill; duplicate signal IDs are idempotent."""
        if EXECUTION.live_orders_enabled:
            raise RuntimeError("Paper fills are disabled while live execution is configured")
        if len(signal_id) != 16 or any(c not in "0123456789abcdef" for c in signal_id):
            raise ValueError("Paper signal_id must be a stable 16-character lowercase hex ID")
        direction = direction.lower()
        if direction not in {"buy", "sell"}:
            raise ValueError("Paper direction must be buy or sell")
        values = (volume, entry_price, stop_loss, take_profit, atr, cash_per_price_unit_per_lot, point)
        if any(not math.isfinite(float(value)) for value in values) or volume <= 0 or entry_price <= 0 or atr <= 0 or cash_per_price_unit_per_lot <= 0 or point <= 0:
            raise ValueError("Paper fill contains invalid price, size, ATR, tick value, or point")
        if direction == "buy" and not stop_loss < entry_price < take_profit:
            raise ValueError("Paper BUY requires stop < entry < target")
        if direction == "sell" and not take_profit < entry_price < stop_loss:
            raise ValueError("Paper SELL requires target < entry < stop")
        signal_time = datetime.fromisoformat(candle_time.replace("Z", "+00:00"))
        if signal_time.tzinfo is None:
            signal_time = signal_time.replace(tzinfo=UTC)
        with _lock:
            state = self._state
            if signal_id in state["seen_signal_ids"]:
                return {"status": "duplicate", "signal_id": signal_id}
            guard = self._entry_guard(state, signal_time.date())
            if guard:
                return {"status": "blocked", "reason": guard}
            if any(pos["symbol"] == symbol for pos in state["open_positions"].values()):
                return {"status": "blocked", "reason": "paper position already open for symbol"}
            if len(state["open_positions"]) >= RISK.max_concurrent_positions:
                return {"status": "blocked", "reason": "paper maximum concurrent positions reached"}
            candidate = self._canonical_symbol(symbol)
            for position in state["open_positions"].values():
                pair = tuple(sorted((candidate, self._canonical_symbol(position["symbol"]))))
                correlation = SYMBOL_CORRELATIONS.get(pair, 0.0)
                if correlation >= RISK.correlation_threshold and position["direction"] == direction:
                    return {"status": "blocked", "reason": f"paper correlated exposure guard active ({correlation:.2f})"}
            per_side_commission = RISK.commission_per_lot_per_side if commission_per_lot_per_side is None else commission_per_lot_per_side
            slippage_points = float(os.getenv("PAPER_SLIPPAGE_POINTS", "1.0"))
            if not math.isfinite(slippage_points) or slippage_points < 0:
                raise ValueError("PAPER_SLIPPAGE_POINTS must be finite and non-negative")
            if not math.isfinite(per_side_commission) or per_side_commission < 0:
                raise ValueError("Paper commission must be finite and non-negative")
            slippage = slippage_points * point
            adjusted_entry = entry_price + slippage if direction == "buy" else entry_price - slippage
            if direction == "buy" and not stop_loss < adjusted_entry < take_profit or direction == "sell" and not take_profit < adjusted_entry < stop_loss:
                return {"status": "blocked", "reason": "simulated slippage invalidates reward/risk"}
            position = {
                "signal_id": signal_id, "symbol": symbol, "direction": direction,
                "volume": float(volume), "entry_price": adjusted_entry,
                "requested_entry_price": float(entry_price), "stop_loss": float(stop_loss),
                "take_profit": float(take_profit), "atr": float(atr),
                "initial_risk_distance": abs(adjusted_entry - stop_loss),
                "trailing": False,
                "cash_per_price_unit_per_lot": float(cash_per_price_unit_per_lot),
                "point": float(point), "slippage_price": slippage,
                "commission_per_lot_per_side": float(per_side_commission),
                "strategy": strategy or "unattributed", "opened_at": signal_time.isoformat(),
                "reasoning": reasoning[:1000], "last_mark": float(entry_price),
            }
            risk_cash = abs(adjusted_entry - stop_loss) * volume * cash_per_price_unit_per_lot + 2.0 * per_side_commission * volume
            equity = self._current_equity(state)
            if equity <= 0 or risk_cash > equity * RISK.risk_per_trade_pct / 100.0 + 1e-9:
                return {"status": "blocked", "reason": "paper per-trade stop risk exceeds configured equity budget"}
            existing_risk = sum(
                abs(float(row["entry_price"]) - float(row["stop_loss"])) * float(row["volume"]) * float(row["cash_per_price_unit_per_lot"])
                + 2.0 * float(row["commission_per_lot_per_side"]) * float(row["volume"])
                for row in state["open_positions"].values()
            )
            if existing_risk + risk_cash > equity * RISK.max_aggregate_risk_pct / 100.0 + 1e-9:
                return {"status": "blocked", "reason": "paper aggregate stop risk exceeds configured equity cap"}
            state["seen_signal_ids"].append(signal_id)
            state["open_positions"][signal_id] = position
            _save(state)
            return {"status": "opened", **position}

    @staticmethod
    def _canonical_symbol(symbol: str) -> str:
        for candidate in {part for pair in SYMBOL_CORRELATIONS for part in pair}:
            if symbol.upper().startswith(candidate):
                return candidate
        return symbol.upper()

    @staticmethod
    def _current_equity(state: dict[str, Any]) -> float:
        equity = float(state["cash"])
        for position in state["open_positions"].values():
            mark = float(position.get("last_mark", position["entry_price"]))
            sign = 1.0 if position["direction"] == "buy" else -1.0
            equity += sign * (mark - float(position["entry_price"])) * float(position["volume"]) * float(position["cash_per_price_unit_per_lot"])
        return equity

    @staticmethod
    def _entry_guard(state: dict[str, Any], today: date) -> str | None:
        marks = state["equity_marks"]
        equity = PaperTradingEngine._current_equity(state)
        peak = max([float(state["initial_balance"]), *(float(mark["equity"]) for mark in marks)])
        if peak > 0 and (peak - equity) / peak * 100.0 >= RISK.max_drawdown_from_peak_pct:
            return "paper peak drawdown guard active"
        today_marks = [mark for mark in marks if mark["date"] == today.isoformat()]
        if today_marks:
            start = float(today_marks[0]["equity"])
            if start > 0 and (start - equity) / start * 100.0 >= RISK.max_daily_loss_pct:
                return "paper daily loss guard active"
        week_start = (today - timedelta(days=today.weekday())).isoformat()
        week_marks = [mark for mark in marks if mark["date"] >= week_start]
        if week_marks:
            start = float(week_marks[0]["equity"])
            if start > 0 and (start - equity) / start * 100.0 >= RISK.max_weekly_loss_pct:
                return "paper weekly loss guard active"
        return None

    def _mark_equity(self, timestamp: datetime, symbol: str, close: float) -> None:
        state = self._state
        unrealized = 0.0
        for position in state["open_positions"].values():
            mark = close if position["symbol"] == symbol else float(position.get("last_mark", position["entry_price"]))
            sign = 1.0 if position["direction"] == "buy" else -1.0
            unrealized += sign * (mark - position["entry_price"]) * position["volume"] * position["cash_per_price_unit_per_lot"]
        equity = float(state["cash"]) + unrealized
        mark = {"timestamp": timestamp.isoformat(), "date": timestamp.date().isoformat(), "equity": equity}
        curve = state["equity_marks"]
        if curve and curve[-1]["date"] == mark["date"]:
            curve[-1] = mark
        else:
            curve.append(mark)
        if symbol.startswith(_BENCHMARK_SYMBOL) and close > 0:
            if state["benchmark_start_price"] is None:
                state["benchmark_start_price"] = close
            state["benchmark_latest_price"] = close
            bench = {"date": timestamp.date().isoformat(), "price": close}
            marks = state["benchmark_marks"]
            if marks and marks[-1]["date"] == bench["date"]:
                marks[-1] = bench
            else:
                marks.append(bench)

    def report(self) -> dict[str, Any]:
        with _lock:
            state = self._state
            trades = list(state["closed_trades"])
            wins = [float(t["net_pnl"]) for t in trades if float(t["net_pnl"]) > 0]
            losses = [float(t["net_pnl"]) for t in trades if float(t["net_pnl"]) < 0]
            gross_profit, gross_loss = sum(wins), abs(sum(losses))
            marks = state["equity_marks"]
            peak = float(state["initial_balance"])
            max_dd = 0.0
            for point in marks:
                peak = max(peak, float(point["equity"]))
                if peak > 0:
                    max_dd = max(max_dd, (peak - float(point["equity"])) / peak * 100.0)
            first_date = date.fromisoformat(marks[0]["date"]) if marks else None
            days = (datetime.now(UTC).date() - first_date).days if first_date else 0
            observed_dates = sorted({date.fromisoformat(mark["date"]) for mark in marks})
            max_observation_gap = max(
                ((right - left).days for left, right in zip(observed_dates, observed_dates[1:])),
                default=0,
            )
            latest_mark_age = (datetime.now(UTC).date() - observed_dates[-1]).days if observed_dates else None
            monthly_alpha = self._monthly_alpha(state)
            last_three = monthly_alpha[-3:]
            consecutive_months = len(last_three) == 3 and all(
                (date.fromisoformat(last_three[index]["month"] + "-01").year * 12
                 + date.fromisoformat(last_three[index]["month"] + "-01").month)
                == (date.fromisoformat(last_three[index - 1]["month"] + "-01").year * 12
                    + date.fromisoformat(last_three[index - 1]["month"] + "-01").month) + 1
                for index in (1, 2)
            )
            profit_factor = gross_profit / gross_loss if gross_loss else (float("inf") if gross_profit else 0.0)
            eligibility = (
                days >= _MIN_QUALIFICATION_DAYS
                and len(trades) >= _MIN_QUALIFICATION_TRADES
                and len(observed_dates) >= int(_MIN_QUALIFICATION_DAYS * 0.65)
                and max_observation_gap <= 4
                and latest_mark_age is not None and latest_mark_age <= 2
                and profit_factor >= _MIN_PROFIT_FACTOR
                and max_dd <= RISK.max_drawdown_from_peak_pct
                and consecutive_months
                and all(row["alpha_pct"] is not None and row["alpha_pct"] > 0 for row in last_three)
            )
            return {
                "mode": "paper_simulation",
                "initial_balance": float(state["initial_balance"]),
                "cash": float(state["cash"]),
                "net_realized_pnl": float(state["cash"]) - float(state["initial_balance"]),
                "open_positions": list(state["open_positions"].values()),
                "closed_trade_count": len(trades),
                "win_rate_pct": len(wins) / len(trades) * 100.0 if trades else 0.0,
                "profit_factor": profit_factor if math.isfinite(profit_factor) else None,
                "max_drawdown_pct": max_dd,
                "strategy_attribution": self._attribute(trades),
                "closed_trades": trades[-500:],
                "equity_curve": marks[-1000:],
                "monthly_alpha_pct": monthly_alpha,
                "qualification": {
                    "eligible_for_operator_review": eligibility,
                    "automatic_live_promotion": False,
                    "days_observed": days,
                    "observed_candle_days": len(observed_dates),
                    "maximum_gap_days": max_observation_gap,
                    "latest_mark_age_days": latest_mark_age,
                    "minimum_days": _MIN_QUALIFICATION_DAYS,
                    "minimum_closed_trades": _MIN_QUALIFICATION_TRADES,
                    "minimum_profit_factor": _MIN_PROFIT_FACTOR,
                    "benchmark_symbol": _BENCHMARK_SYMBOL,
                    "consecutive_positive_alpha_months": self._consecutive_positive(monthly_alpha),
                    "requirements": [
                        "minimum observation period", "minimum closed trade count",
                        "profit factor threshold", "drawdown within configured limit",
                        "three completed consecutive months of positive benchmark-relative alpha",
                        "separate operator review and demo/live release gates",
                    ],
                },
            }

    @staticmethod
    def _attribute(trades: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        grouped: dict[str, list[dict[str, Any]]] = {}
        for trade in trades:
            grouped.setdefault(str(trade.get("strategy") or "unattributed"), []).append(trade)
        output: dict[str, dict[str, Any]] = {}
        for name, rows in grouped.items():
            pnls = [float(row["net_pnl"]) for row in rows]
            wins = [value for value in pnls if value > 0]
            losses = [value for value in pnls if value < 0]
            gross_loss = abs(sum(losses))
            output[name] = {
                "closed_trades": len(rows), "net_pnl": sum(pnls),
                "win_rate_pct": len(wins) / len(rows) * 100.0,
                "profit_factor": sum(wins) / gross_loss if gross_loss else None,
            }
        return output

    def _monthly_alpha(self, state: dict[str, Any]) -> list[dict[str, Any]]:
        marks = state["equity_marks"]
        benchmark = {row["date"]: float(row["price"]) for row in state["benchmark_marks"]}
        months: dict[str, list[dict[str, Any]]] = {}
        for row in marks:
            months.setdefault(row["date"][:7], []).append(row)
        alphas: list[dict[str, Any]] = []
        month_keys = sorted(months)
        for index, month in enumerate(month_keys[:-1]):  # only completed months
            first, last = months[month][0], months[month][-1]
            b0, b1 = benchmark.get(first["date"]), benchmark.get(last["date"])
            if b0 is None or b1 is None or b0 <= 0:
                alphas.append({"month": month, "alpha_pct": None})
                continue
            strategy_return = (float(last["equity"]) - float(first["equity"])) / max(float(first["equity"]), 1e-9)
            benchmark_return = (b1 - b0) / b0
            alphas.append({"month": month, "alpha_pct": (strategy_return - benchmark_return) * 100.0})
        return alphas

    @staticmethod
    def _consecutive_positive(values: list[dict[str, Any]]) -> int:
        count = 0
        prior_month: tuple[int, int] | None = None
        for row in reversed(values):
            value = row["alpha_pct"]
            if value is None or value <= 0:
                break
            month = row["month"].split("-")
            current = (int(month[0]), int(month[1]))
            if prior_month is not None and (current[0] * 12 + current[1]) != (prior_month[0] * 12 + prior_month[1]) - 1:
                break
            count += 1
            prior_month = current
        return count


paper_trader = PaperTradingEngine()
