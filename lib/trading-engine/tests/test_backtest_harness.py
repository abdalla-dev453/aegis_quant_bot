"""Unit test verifying the research backtest harness logic and period metrics."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

# Add scripts directory to path to import harness functions
scripts_dir = str(Path(__file__).resolve().parents[3] / "scripts")
if scripts_dir not in sys.path:
    sys.path.insert(0, scripts_dir)

import backtest_python_strategy as bts


def test_period_metrics_empty() -> None:
    metrics = bts._period_metrics([], 10000.0)
    assert metrics["trades"] == 0
    assert metrics["net_pnl"] == 0.0
    assert metrics["return_pct"] == 0.0


def test_period_metrics_calculation() -> None:
    trades = [
        {"net_pnl": 150.0, "exit_time": "2026-03-01T12:00:00Z"},
        {"net_pnl": -50.0, "exit_time": "2026-03-02T12:00:00Z"},
        {"net_pnl": 200.0, "exit_time": "2026-03-03T12:00:00Z"},
    ]
    metrics = bts._period_metrics(trades, 10000.0)
    assert metrics["trades"] == 3
    assert metrics["net_pnl"] == 300.0
    assert metrics["return_pct"] == 3.0
    assert metrics["win_rate_pct"] == pytest.approx(66.67, rel=1e-2)
    assert metrics["expectancy"] == 100.0


def test_entry_time_blocked_respects_weekend() -> None:
    # Saturday
    sat = pd.Timestamp("2026-10-17 12:00:00", tz="UTC")
    assert bts._entry_time_blocked(sat) is True

    # Wednesday noon
    wed = pd.Timestamp("2026-10-14 12:00:00", tz="UTC")
    assert bts._entry_time_blocked(wed) is False
