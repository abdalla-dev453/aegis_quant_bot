from __future__ import annotations

from types import SimpleNamespace

import paper_trading


def _engine(tmp_path, monkeypatch):
    monkeypatch.setattr(paper_trading, "_LEDGER_PATH", tmp_path / "paper.json")
    monkeypatch.setattr(paper_trading, "EXECUTION", SimpleNamespace(live_orders_enabled=False))
    return paper_trading.PaperTradingEngine()


def _open(engine, signal_id="0123456789abcdef"):
    return engine.open_position(
        signal_id=signal_id,
        symbol="EURUSD",
        direction="buy",
        volume=0.1,
        entry_price=100.0,
        stop_loss=95.0,
        take_profit=110.0,
        atr=1.0,
        cash_per_price_unit_per_lot=1.0,
        point=0.1,
        strategy="trend_following",
        candle_time="2026-01-01T00:00:00+00:00",
        reasoning="test signal",
        commission_per_lot_per_side=0.5,
    )


def test_paper_fill_is_persistent_and_idempotent(tmp_path, monkeypatch):
    engine = _engine(tmp_path, monkeypatch)
    assert _open(engine)["status"] == "opened"
    assert _open(engine)["status"] == "duplicate"
    restarted = paper_trading.PaperTradingEngine()
    assert len(restarted.report()["open_positions"]) == 1


def test_bar_crossing_stop_and_target_uses_stop_first(tmp_path, monkeypatch):
    engine = _engine(tmp_path, monkeypatch)
    _open(engine)
    bar = {"open": 100.0, "high": 111.0, "low": 94.0, "close": 101.0}
    closed = engine.process_closed_candle(
        "EURUSD", "2026-01-01T01:00:00+00:00", bar, 0.2
    )
    assert len(closed) == 1
    assert closed[0]["exit_reason"] == "stop_loss"
    assert closed[0]["net_pnl"] < 0
    assert engine.process_closed_candle(
        "EURUSD", "2026-01-01T01:00:00+00:00", bar, 0.2
    ) == []
    report = engine.report()
    assert report["closed_trade_count"] == 1
    assert report["strategy_attribution"]["trend_following"]["closed_trades"] == 1


def test_paper_trailing_stop_moves_only_after_bar_close(tmp_path, monkeypatch):
    engine = _engine(tmp_path, monkeypatch)
    _open(engine)
    engine.process_closed_candle(
        "EURUSD", "2026-01-01T01:00:00+00:00",
        {"open": 100.0, "high": 106.0, "low": 99.0, "close": 106.0},
        0.2, atr=1.0,
    )
    position = engine.report()["open_positions"][0]
    assert position["trailing"] is True
    assert position["stop_loss"] > 95.0
