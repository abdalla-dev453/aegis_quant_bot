"""Unit tests verifying live pilot mode safeguards."""

from __future__ import annotations

from dataclasses import replace
import pytest

import execution
from config import RISK
from strategy import TradeDirection


def test_pilot_mode_caps_lot_size(monkeypatch):
    class MockSymbolInfo:
        volume_min = 0.01
        volume_max = 50.0
        volume_step = 0.01
        point = 0.00001
        digits = 5

    class MockSym:
        step = 0.01
        step_decimals = 2
        tick_size = 0.00001
        tick_value = 1.0
        info = MockSymbolInfo()

    class MockAccount:
        margin_free = 50000.0
        equity = 50000.0
        margin = 0.0

    class MockMT5:
        ORDER_TYPE_BUY = 0
        ORDER_TYPE_SELL = 1

        def account_info(self):
            return MockAccount()

        def symbol_info_tick(self, _s):
            class MockTick:
                ask = 1.08500
                bid = 1.08490
            return MockTick()

        def order_calc_margin(self, *args, **kwargs):
            return 100.0

    monkeypatch.setattr(execution, "mt5", MockMT5())
    monkeypatch.setattr(execution, "require_mt5_runtime", lambda: None)
    monkeypatch.setattr(execution, "ensure_connected", lambda: None)
    monkeypatch.setattr(execution, "_get_symbol", lambda _s: MockSym())
    monkeypatch.setattr(execution, "get_account_equity", lambda: 50000.0)

    # Standard mode (no pilot cap): 50k equity risking 1.5% with 0.0030 SL gives > 2.0 lots
    monkeypatch.setattr(execution, "RISK", replace(RISK, pilot_mode_enabled=False))
    lots_normal = execution.calculate_lot_size("EURUSD", 0.0030)
    assert lots_normal > 1.0

    # Pilot mode enabled: must be capped at 0.01
    monkeypatch.setattr(execution, "RISK", replace(RISK, pilot_mode_enabled=True, pilot_max_volume=0.01))
    lots_pilot = execution.calculate_lot_size("EURUSD", 0.0030)
    assert lots_pilot == 0.01


def test_pilot_mode_blocks_multiple_symbols(monkeypatch):
    class MockPos:
        symbol = "EURUSD"

    monkeypatch.setattr(execution, "RISK", replace(RISK, pilot_mode_enabled=True, pilot_max_symbols=1))
    monkeypatch.setattr(execution, "get_open_positions", lambda: [MockPos()])
    execution._pilot_review_halted = False
    execution._pilot_fills_count = 0

    # Same symbol is permitted
    ok, _ = execution.check_pilot_guard("EURUSD")
    assert ok is True

    # Second distinct symbol is blocked
    ok, reason = execution.check_pilot_guard("GBPUSD")
    assert ok is False
    assert "symbol limit reached" in reason.lower()


def test_pilot_mode_50_fill_latch(monkeypatch):
    monkeypatch.setattr(execution, "RISK", replace(RISK, pilot_mode_enabled=True, pilot_max_supervised_fills=50))
    monkeypatch.setattr(execution, "get_open_positions", lambda: [])

    execution._pilot_fills_count = 50
    execution._pilot_review_halted = False

    ok, reason = execution.check_pilot_guard("EURUSD")
    assert ok is False
    assert "50-fill review latch reached" in reason
    assert execution._pilot_review_halted is True

    # Reset latch re-arms
    execution.reset_pilot_review_latch(evidence="audit complete")
    execution._pilot_fills_count = 10
    ok, _ = execution.check_pilot_guard("EURUSD")
    assert ok is True
