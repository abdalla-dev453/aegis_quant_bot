"""Failing API contract tests for trades endpoints (endpoints not yet implemented)."""

from fastapi.testclient import TestClient

from api import app


def test_trades_list_returns_paginated():
    client = TestClient(app)
    r = client.get("/api/trades")
    assert r.status_code == 200
    body = r.json()
    assert set(body.keys()) == {"items", "total", "page", "page_size", "total_pages"}


def test_trade_by_ticket_404():
    client = TestClient(app)
    r = client.get("/api/trades/999999")
    assert r.status_code == 404


def test_trades_summary_shape():
    client = TestClient(app)
    r = client.get("/api/trades/summary")
    assert r.status_code == 200
    body = r.json()
    assert "total_trades" in body and "win_rate" in body


def test_positions_endpoint():
    client = TestClient(app)
    r = client.get("/api/positions")
    assert r.status_code == 200
    assert isinstance(r.json(), list)
