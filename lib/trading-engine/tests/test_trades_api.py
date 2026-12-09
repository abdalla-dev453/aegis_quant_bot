"""Failing API contract tests for trades endpoints (endpoints not yet implemented)."""

from fastapi.testclient import TestClient
from unittest.mock import patch

from api import app


def _auth_headers():
    return {"X-API-Key": "test-token"}


def test_trades_list_returns_paginated():
    client = TestClient(app)
    with patch("api.API_TOKEN", "test-token"):
        r = client.get("/api/trades", headers=_auth_headers())
    assert r.status_code == 200
    body = r.json()
    assert set(body.keys()) == {"items", "total", "page", "page_size", "total_pages"}


def test_trade_by_ticket_404():
    client = TestClient(app)
    with patch("api.API_TOKEN", "test-token"):
        r = client.get("/api/trades/999999", headers=_auth_headers())
    assert r.status_code == 404


def test_trades_summary_shape():
    client = TestClient(app)
    with patch("api.API_TOKEN", "test-token"):
        r = client.get("/api/trades/summary", headers=_auth_headers())
    assert r.status_code == 200
    body = r.json()
    assert "total_trades" in body and "win_rate" in body


def test_positions_endpoint():
    client = TestClient(app)
    with patch("api.API_TOKEN", "test-token"):
        r = client.get("/api/positions", headers=_auth_headers())
    assert r.status_code == 200
    assert isinstance(r.json(), list)
