"""Pytest configuration for trading-engine tests."""

from __future__ import annotations

import os
os.environ.setdefault("API_TOKEN", "test-token")
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest

from mt5_adapter import FakeMT5Client, MT5Account


@pytest.fixture
def fake_mt5_client():
    return FakeMT5Client()


@pytest.fixture
def seeded_mt5_client():
    from datetime import datetime, timezone
    from mt5_adapter import MT5Deal, MT5Position

    pos = MT5Position(
        ticket=1001,
        position_id=5001,
        symbol="EURUSD",
        side="buy",
        volume=0.1,
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1100,
        opened_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        magic_number=12345,
    )
    deals = [
        MT5Deal(
            deal_id=1,
            position_id=5001,
            ticket=1001,
            symbol="EURUSD",
            side="buy",
            volume=0.1,
            price=1.1000,
            profit=0.0,
            commission=0.0,
            swap=0.0,
            time=datetime(2026, 1, 1, tzinfo=timezone.utc),
            entry_type="in",
            magic_number=12345,
        ),
        MT5Deal(
            deal_id=2,
            position_id=5001,
            ticket=1001,
            symbol="EURUSD",
            side="buy",
            volume=0.1,
            price=1.1050,
            profit=50.0,
            commission=-1.0,
            swap=-0.5,
            time=datetime(2026, 1, 2, tzinfo=timezone.utc),
            entry_type="out",
            magic_number=12345,
        ),
    ]
    return FakeMT5Client(positions=[pos], deals=deals, account=MT5Account(balance=10050.0, equity=10050.0))
