"""Shared Prometheus metrics for the trading bot."""

from prometheus_client import Counter, Gauge, Histogram

API_REQUESTS = Counter("aegis_api_requests_total", "Total API requests", ["method", "endpoint", "status"])
API_LATENCY = Histogram("aegis_api_latency_seconds", "API request latency", ["method", "endpoint"])
MT5_CONNECTED = Gauge("aegis_mt5_connected", "MT5 connection status (1=connected)")
MT5_LAST_CANDLE_AGE = Gauge("aegis_mt5_last_candle_age_seconds", "Age of last H1 candle in seconds")
AI_REQUESTS = Counter("aegis_ai_requests_total", "Total AI requests", ["result"])
AI_LATENCY = Histogram("aegis_ai_latency_seconds", "AI request latency")
ORDERS_PLACED = Counter("aegis_orders_placed_total", "Total orders placed", ["symbol", "direction", "result"])
POSITIONS_OPEN = Gauge("aegis_positions_open", "Current open positions")
EQUITY = Gauge("aegis_account_equity", "Account equity")
DRAWDOWN = Gauge("aegis_drawdown_percent", "Current drawdown percent")
ORDER_EXECUTION_LATENCY = Histogram(
    "aegis_order_execution_latency_seconds",
    "Round-trip order execution latency from send to broker acknowledgment",
    ["symbol", "action"],
    buckets=[0.025, 0.05, 0.1, 0.15, 0.25, 0.5, 1.0, 2.5, 5.0],
)
MARKET_DATA_LATENCY = Histogram(
    "aegis_market_data_latency_seconds",
    "Latency of fetching market data from MT5",
    ["symbol", "timeframe"],
    buckets=[0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.0],
)
MT5_RECONNECT_ATTEMPTS = Counter(
    "aegis_mt5_reconnect_attempts_total",
    "Total reconnection attempts to MT5 terminal",
    ["status"],
)
PILOT_FILLED_ORDERS = Counter(
    "aegis_pilot_filled_orders_total",
    "Total live pilot filled orders under supervision",
    ["symbol"],
)
