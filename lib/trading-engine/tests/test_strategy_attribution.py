from __future__ import annotations

import strategy_attribution


def test_closed_position_is_attributed_once(tmp_path, monkeypatch):
    monkeypatch.setattr(strategy_attribution, "_PATH", tmp_path / "attribution.json")
    strategy_attribution.record_open_position(42, {
        "strategy": "mean_reversion", "symbol": "EURUSD", "signal_id": "0123456789abcdef"
    })
    assert strategy_attribution.record_closed_position(42, 12.5, 1_800_000_000_000)
    assert not strategy_attribution.record_closed_position(42, 12.5, 1_800_000_000_000)
    report = strategy_attribution.report()
    assert report["strategy_attribution"]["mean_reversion"]["net_pnl"] == 12.5
    assert report["closed_trade_count"] == 1
