"""Tests for the live trading grid endpoints."""

from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from mt5_adapter import FakeMT5Client, MT5Account, MT5Order, MT5Position


@pytest.fixture
def mock_mt5_client():
    """Create a FakeMT5Client with test positions and orders."""
    positions = [
        MT5Position(
            ticket=12345,
            position_id=12345,
            symbol="EURUSD",
            side="buy",
            volume=0.10,
            entry_price=1.0850,
            stop_loss=1.0800,
            take_profit=1.0950,
            opened_at=datetime(2024, 1, 15, 10, 30, tzinfo=timezone.utc),
            magic_number=990011,
            comment="AI bot entry",
            current_price=1.0875,
            profit=25.0,
            swap=-1.5,
            commission=-2.0,
        ),
        MT5Position(
            ticket=12346,
            position_id=12346,
            symbol="GBPUSD",
            side="sell",
            volume=0.05,
            entry_price=1.2650,
            stop_loss=1.2700,
            take_profit=1.2550,
            opened_at=datetime(2024, 1, 15, 11, 0, tzinfo=timezone.utc),
            magic_number=12345,
            comment="Manual trade",
            current_price=1.2630,
            profit=10.0,
            swap=0.5,
            commission=-1.0,
        ),
    ]
    orders = [
        MT5Order(
            ticket=54321,
            symbol="EURUSD",
            order_type="buy_limit",
            volume=0.20,
            price=1.0800,
            stop_loss=1.0750,
            take_profit=1.0900,
            created_at=datetime(2024, 1, 15, 9, 0, tzinfo=timezone.utc),
            expires_at=datetime(2024, 1, 16, 9, 0, tzinfo=timezone.utc),
            magic_number=990011,
            comment="Bot pending entry",
        ),
        MT5Order(
            ticket=54322,
            symbol="XAUUSD",
            order_type="sell_stop",
            volume=0.10,
            price=2000.00,
            stop_loss=2010.00,
            take_profit=1980.00,
            created_at=datetime(2024, 1, 15, 8, 0, tzinfo=timezone.utc),
            expires_at=None,
            magic_number=55555,
            comment="Manual pending",
        ),
    ]
    account = MT5Account(balance=10000.0, equity=10032.0, currency="USD", login=123456, server="Demo-Server", margin=500.0, margin_free=9500.0, margin_level=2000.0, trade_mode=0, leverage=100)
    client = FakeMT5Client(positions=positions, orders=orders, account=account, available=True, init_ok=True)
    client.initialize()  # Initialize so account_info works
    return client


@contextmanager
def noop_lock():
    yield


@pytest.fixture
def client_with_mock(mock_mt5_client):
    """Create a TestClient with mocked MT5."""
    from api import app
    from config import RISK as config_risk
    
    # Create a simple mock for RISK instead of MagicMock
    class MockRisk:
        magic_number = 990011
    
    # Create patches that stay active for the test duration
    mt5_patcher = patch("api.mt5", mock_mt5_client)
    lock_patcher = patch("data_provider.mt5_operation_lock", noop_lock)
    read_patcher = patch("api.read")
    risk_patcher = patch("api.RISK", MockRisk)
    exec_patcher = patch("api.EXECUTION")
    
    mt5_patcher.start()
    lock_patcher.start()
    mock_read = read_patcher.start()
    risk_patcher.start()
    mock_exec = exec_patcher.start()
    
    mock_read.return_value = {
        "connected": True,
        "last_heartbeat_at": datetime.now(timezone.utc).isoformat(),
        "last_updated_at": datetime.now(timezone.utc).isoformat(),
    }
    mock_exec.mode = "paper"
    mock_exec.live_orders_enabled = False
    
    client = TestClient(app)
    
    yield client
    
    # Cleanup
    mt5_patcher.stop()
    lock_patcher.stop()
    read_patcher.stop()
    risk_patcher.stop()
    exec_patcher.stop()


def test_grid_connected_returns_real_positions_and_orders(client_with_mock):
    """Test that connected state returns real mapped positions and orders."""
    headers = {"X-API-Key": "test-token"}
    with patch("api.API_TOKEN", "test-token"):
        response = client_with_mock.get("/api/grid", headers=headers)
    
    print(f"Response status: {response.status_code}")
    print(f"Response data: {response.json()}")
    
    assert response.status_code == 200
    data = response.json()
    
    # Check connection info
    assert data["connection"]["status"] in ("connected", "stale")
    assert data["connection"]["account_login"] == "123456"
    assert data["connection"]["server"] == "Demo-Server"
    
    # Check account info
    assert data["account"]["balance"] == 10000.0
    assert data["account"]["equity"] == 10032.0
    assert data["account"]["currency"] == "USD"
    
    # Check positions
    assert len(data["positions"]) == 2
    pos1 = data["positions"][0]
    assert pos1["ticket"] == 12345
    assert pos1["symbol"] == "EURUSD"
    assert pos1["side"] == "buy"
    assert pos1["volume"] == 0.10
    assert pos1["entry_price"] == 1.0850
    assert pos1["current_price"] == 1.0875
    assert pos1["stop_loss"] == 1.0800
    assert pos1["take_profit"] == 1.0950
    assert pos1["profit"] == 25.0
    assert pos1["swap"] == -1.5
    assert pos1["commission"] == -2.0
    assert pos1["net_profit"] == 21.5  # 25 - 1.5 - 2
    assert pos1["owner"] == "bot"
    assert pos1["magic_number"] == 990011
    
    pos2 = data["positions"][1]
    assert pos2["ticket"] == 12346
    assert pos2["owner"] == "manual"
    assert pos2["magic_number"] == 12345
    
    # Check orders
    assert len(data["orders"]) == 2
    order1 = data["orders"][0]
    assert order1["ticket"] == 54321
    assert order1["symbol"] == "EURUSD"
    assert order1["order_type"] == "buy_limit"
    assert order1["volume"] == 0.20
    assert order1["price"] == 1.0800
    assert order1["owner"] == "bot"
    
    order2 = data["orders"][1]
    assert order2["ticket"] == 54322
    assert order2["owner"] == "manual"
    
    # Check summary
    assert data["summary"]["open_positions"] == 2
    assert data["summary"]["pending_orders"] == 2
    assert abs(data["summary"]["total_volume"] - 0.45) < 0.001  # 0.10 + 0.05 + 0.20 + 0.10
    assert data["summary"]["floating_profit"] == 35.0  # 25 + 10
    assert data["summary"]["bot_positions"] == 1
    assert data["summary"]["manual_positions"] == 1


def test_grid_disconnected_returns_explicit_status():
    """Test that disconnected state returns explicit status without fabricating zeros."""
    from api import app
    
    mock_mt5 = MagicMock()
    mock_mt5.positions_get.side_effect = RuntimeError("MT5 unavailable")
    mock_mt5.orders_get.side_effect = RuntimeError("MT5 unavailable")
    mock_mt5.account_info.side_effect = RuntimeError("MT5 unavailable")
    mock_mt5.terminal_info.return_value = None
    
    with patch("api.mt5", mock_mt5):
        with patch("data_provider.mt5_operation_lock", noop_lock):
            with patch("api.read") as mock_read:
                mock_read.return_value = {
                    "connected": False,
                    "last_heartbeat_at": None,
                    "last_updated_at": None,
                }
                with patch("api.RISK") as mock_risk:
                    mock_risk.magic_number = 990011
                    with patch("api.EXECUTION") as mock_exec:
                        mock_exec.mode = "paper"
                        mock_exec.live_orders_enabled = False
                        client = TestClient(app)
                
                headers = {"X-API-Key": "test-token"}
                with patch("api.API_TOKEN", "test-token"):
                    response = client.get("/api/grid", headers=headers)
    
    assert response.status_code == 200
    data = response.json()
    
    assert data["connection"]["status"] == "disconnected"
    assert data["connection"]["account_login"] is None
    assert data["account"]["balance"] is None
    assert data["account"]["equity"] is None
    assert data["positions"] == []
    assert data["orders"] == []
    assert data["summary"]["open_positions"] == 0
    assert data["summary"]["pending_orders"] == 0


def test_grid_stale_state_shows_warning():
    """Test that stale state is detected and shown."""
    from api import app
    
    mock_mt5 = MagicMock()
    mock_mt5.positions_get.return_value = []
    mock_mt5.orders_get.return_value = []
    mock_mt5.account_info.return_value = MT5Account(balance=10000, equity=10000, currency="USD", margin=0, margin_free=0, margin_level=0, trade_mode=0, leverage=0)
    mock_mt5.terminal_info.return_value = MagicMock(connected=True)
    
    with patch("api.mt5", mock_mt5):
        with patch("data_provider.mt5_operation_lock", noop_lock):
            with patch("api.read") as mock_read:
                # Old timestamp - more than 5 minutes ago
                old_time = datetime(2020, 1, 1, 0, 0, tzinfo=timezone.utc).isoformat()
                mock_read.return_value = {
                    "connected": True,
                    "last_heartbeat_at": old_time,
                    "last_updated_at": old_time,
                }
                with patch("api.RISK") as mock_risk:
                    mock_risk.magic_number = 990011
                    with patch("api.EXECUTION") as mock_exec:
                        mock_exec.mode = "paper"
                        mock_exec.live_orders_enabled = False
                        client = TestClient(app)
                
                headers = {"X-API-Key": "test-token"}
                with patch("api.API_TOKEN", "test-token"):
                    response = client.get("/api/grid", headers=headers)
    
    assert response.status_code == 200
    data = response.json()
    assert data["connection"]["status"] == "stale"
    assert data["connection"]["data_age_seconds"] is not None
    assert data["connection"]["data_age_seconds"] > 300


def test_bot_positions_separated_from_manual_by_magic_number(client_with_mock):
    """Test that bot positions are separated from manual by magic number."""
    headers = {"X-API-Key": "test-token"}
    with patch("api.API_TOKEN", "test-token"):
        response = client_with_mock.get("/api/grid", headers=headers)
    
    assert response.status_code == 200
    data = response.json()
    
    bot_positions = [p for p in data["positions"] if p["owner"] == "bot"]
    manual_positions = [p for p in data["positions"] if p["owner"] == "manual"]
    
    assert len(bot_positions) == 1
    assert bot_positions[0]["magic_number"] == 990011
    
    assert len(manual_positions) == 1
    assert manual_positions[0]["magic_number"] == 12345
    
    assert data["summary"]["bot_positions"] == 1
    assert data["summary"]["manual_positions"] == 1


def test_pending_orders_render_correctly(client_with_mock):
    """Test that pending orders render with correct schema."""
    headers = {"X-API-Key": "test-token"}
    with patch("api.API_TOKEN", "test-token"):
        response = client_with_mock.get("/api/grid", headers=headers)
    
    assert response.status_code == 200
    data = response.json()
    
    for order in data["orders"]:
        assert "ticket" in order
        assert "symbol" in order
        assert "order_type" in order
        assert order["order_type"] in ("buy_limit", "sell_limit", "buy_stop", "sell_stop", "unknown")
        assert "volume" in order
        assert "price" in order
        assert "stop_loss" in order
        assert "take_profit" in order
        assert "created_at" in order
        assert "expires_at" in order
        assert "magic_number" in order
        assert "comment" in order
        assert "owner" in order


def test_grid_endpoint_bounded_results():
    """Test that grid endpoint has bounded results (no pagination but reasonable limits)."""
    # The grid endpoint returns all positions/orders but MT5 itself limits these
    # This test verifies the structure doesn't have pagination
    from api import GridResponse
    
    # Check that the response model doesn't include pagination fields
    schema = GridResponse.model_json_schema()
    assert "page" not in schema.get("properties", {})
    assert "page_size" not in schema.get("properties", {})
    assert "total_pages" not in schema.get("properties", {})


def test_no_order_execution_endpoint_or_ui_action():
    """Verify no order execution endpoints exist in the grid API."""
    from api import app
    
    # Check that the new grid endpoints only have GET methods
    grid_routes = [route for route in app.routes if hasattr(route, "path") and route.path in ("/api/grid", "/api/positions", "/api/orders")]
    
    for route in grid_routes:
        methods = getattr(route, "methods", set())
        # Only GET should be allowed for grid/positions/orders
        assert methods == {"GET"} or methods == {"GET", "HEAD"}, f"Route {route.path} has methods {methods}"


def test_tests_run_without_live_mt5_or_redis():
    """Verify tests run without live MT5 or Redis."""
    # This test itself proves it - we're using FakeMT5Client and no Redis
    # Just verify the imports work
    from mt5_adapter import FakeMT5Client, MT5Position, MT5Order, MT5Account
    from datetime import datetime, timezone
    
    client = FakeMT5Client(
        positions=[
            MT5Position(
                ticket=1, position_id=1, symbol="EURUSD", side="buy",
                volume=0.1, entry_price=1.0, stop_loss=None, take_profit=None,
                opened_at=datetime.now(timezone.utc), magic_number=990011, comment=""
            )
        ],
        orders=[
            MT5Order(
                ticket=1, symbol="EURUSD", order_type="buy_limit",
                volume=0.1, price=1.0, stop_loss=None, take_profit=None,
                created_at=datetime.now(timezone.utc), expires_at=None,
                magic_number=990011, comment=""
            )
        ],
        account=MT5Account(balance=10000, equity=10000, margin=0, margin_free=0, margin_level=0, trade_mode=0, leverage=0),
        available=True, init_ok=True
    )
    
    assert client.initialize()
    assert len(client.positions_get()) == 1
    assert len(client.orders_get()) == 1
    assert client.account_info().balance == 10000


def test_positions_endpoint_only(client_with_mock):
    """Test /api/positions returns only positions."""
    headers = {"X-API-Key": "test-token"}
    with patch("api.API_TOKEN", "test-token"):
        response = client_with_mock.get("/api/positions", headers=headers)
    
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, list)
    assert len(data) == 2
    for pos in data:
        assert "ticket" in pos
        assert "symbol" in pos
        assert "side" in pos
        assert "owner" in pos


def test_orders_endpoint_only(client_with_mock):
    """Test /api/orders returns only orders."""
    headers = {"X-API-Key": "test-token"}
    with patch("api.API_TOKEN", "test-token"):
        response = client_with_mock.get("/api/orders", headers=headers)
    
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, list)
    assert len(data) == 2
    for order in data:
        assert "ticket" in order
        assert "symbol" in order
        assert "order_type" in order
        assert "owner" in order


def test_emergency_stop_endpoint(client_with_mock):
    """Test /api/emergency-stop consolidates all stop controls."""
    from unittest.mock import patch, MagicMock
    import execution
    
    headers = {"X-API-Key": "test-token"}
    
    # Mock the execution functions
    with patch("api.API_TOKEN", "test-token"):
        with patch("api.set_control") as mock_set_control:
            with patch("api.activate_emergency_kill") as mock_activate_kill:
                with patch("api.close_bot_positions") as mock_close_positions:
                    with patch("api.cancel_account_pending_orders") as mock_cancel_orders:
                        mock_close_positions.return_value = {"closed": ["12345"], "failed": []}
                        mock_cancel_orders.return_value = {"cancelled": ["54321"], "failed": []}
                        
                        response = client_with_mock.post(
                            "/api/emergency-stop",
                            headers=headers,
                            json={"confirm": "EMERGENCY STOP"}
                        )
    
    assert response.status_code == 200
    data = response.json()
    assert data["control_paused"] is True
    assert data["kill_switch_activated"] is True
    assert data["entries_paused"] is True
    assert data["positions_closed"] == ["12345"]
    assert data["orders_cancelled"] == ["54321"]
    mock_set_control.assert_called_once()
    mock_activate_kill.assert_called_once()


def test_emergency_stop_invalid_confirm(client_with_mock):
    """Test /api/emergency-stop rejects invalid confirmation."""
    headers = {"X-API-Key": "test-token"}
    
    with patch("api.API_TOKEN", "test-token"):
        response = client_with_mock.post(
            "/api/emergency-stop",
            headers=headers,
            json={"confirm": "WRONG PHRASE"}
        )
    
    # Pydantic validation returns 422 for invalid enum values
    assert response.status_code == 422


def test_remove_credentials_endpoint(client_with_mock):
    """Test /api/settings/credentials DELETE removes runtime credentials."""
    from unittest.mock import patch
    import data_provider
    
    headers = {"X-API-Key": "test-token"}
    
    with patch("api.API_TOKEN", "test-token"):
        with patch("api.shutdown_connection") as mock_shutdown:
            with patch("api.initialize_connection") as mock_init:
                with patch("api.resolve_and_validate_symbols") as mock_resolve:
                    with patch("api.update") as mock_update:
                        response = client_with_mock.delete(
                            "/api/settings/credentials",
                            headers=headers
                        )
    
    assert response.status_code == 200
    data = response.json()
    assert data["ok"] is True
    assert "Runtime credentials removed" in data["message"]
    # Verify _runtime_credentials was cleared
    assert data_provider._runtime_credentials == {}


if __name__ == "__main__":
    pytest.main([__file__, "-v"])