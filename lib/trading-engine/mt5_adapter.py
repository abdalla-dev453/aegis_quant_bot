"""MT5 adapter port and deterministic fake for read-only reporting."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional, Protocol, runtime_checkable


@dataclass
class MT5Position:
    ticket: int
    position_id: int
    symbol: str
    side: str  # "buy" | "sell"
    volume: float
    entry_price: float
    stop_loss: float | None
    take_profit: float | None
    opened_at: datetime
    magic_number: int
    comment: str = ""
    current_price: float = 0.0
    profit: float = 0.0
    swap: float = 0.0
    commission: float = 0.0


@dataclass
class MT5Order:
    ticket: int
    symbol: str
    order_type: str  # "buy_limit" | "sell_limit" | "buy_stop" | "sell_stop" | "unknown"
    volume: float
    price: float
    stop_loss: float | None
    take_profit: float | None
    created_at: datetime
    expires_at: datetime | None
    magic_number: int
    comment: str = ""


@dataclass
class MT5Deal:
    deal_id: int
    position_id: int
    ticket: int
    symbol: str
    side: str
    volume: float
    price: float
    profit: float
    commission: float
    swap: float
    time: datetime
    entry_type: str  # "in" | "out"
    magic_number: int
    comment: str = ""


@dataclass
class MT5Account:
    balance: float
    equity: float
    currency: str = "USD"
    login: int = 0
    server: str = ""
    margin: float = 0.0
    margin_free: float = 0.0
    margin_level: float = 0.0
    trade_mode: int = 0
    leverage: int = 0


@runtime_checkable
class MT5Client(Protocol):
    def initialize(self) -> bool: ...
    def shutdown(self) -> None: ...
    def account_info(self) -> MT5Account: ...
    def positions_get(self, symbol: str | None = None) -> list[MT5Position]: ...
    def orders_get(self, symbol: str | None = None) -> list[MT5Order]: ...
    def history_deals_get(
        self, date_from: datetime, date_to: datetime, symbol: str | None = None
    ) -> list[MT5Deal]: ...


class FakeMT5Client:
    """Deterministic in-memory adapter for tests."""

    def __init__(
        self,
        positions: list[MT5Position] | None = None,
        orders: list[MT5Order] | None = None,
        deals: list[MT5Deal] | None = None,
        account: MT5Account | None = None,
        available: bool = True,
        init_ok: bool = True,
    ) -> None:
        self._positions = list(positions or [])
        self._orders = list(orders or [])
        self._deals = list(deals or [])
        self._account = account or MT5Account(balance=10000.0, equity=10000.0)
        self._available = available
        self._init_ok = init_ok
        self._initialized = False

    def initialize(self) -> bool:
        if not self._available:
            return False
        self._initialized = self._init_ok
        return self._initialized

    def shutdown(self) -> None:
        self._initialized = False

    def terminal_info(self) -> Any:
        if not self._available or not self._initialized:
            return None
        
        class TerminalInfo:
            connected = True
            name = "MetaTrader 5"
            build = 4000
            trade_allowed = True
        
        return TerminalInfo()

    def account_info(self) -> MT5Account:
        if not self._available or not self._initialized:
            raise RuntimeError("MT5 unavailable")
        return self._account

    def positions_get(self, symbol: str | None = None) -> list[MT5Position]:
        if not self._available or not self._initialized:
            raise RuntimeError("MT5 unavailable")
        rows = self._positions
        if symbol is not None:
            rows = [p for p in rows if p.symbol == symbol]
        return list(rows)

    def orders_get(self, symbol: str | None = None) -> list[MT5Order]:
        if not self._available or not self._initialized:
            raise RuntimeError("MT5 unavailable")
        rows = self._orders
        if symbol is not None:
            rows = [o for o in rows if o.symbol == symbol]
        return list(rows)

    def history_deals_get(
        self, date_from: datetime, date_to: datetime, symbol: str | None = None
    ) -> list[MT5Deal]:
        if not self._available or not self._initialized:
            raise RuntimeError("MT5 unavailable")
        rows = [d for d in self._deals if date_from <= d.time <= date_to]
        if symbol is not None:
            rows = [d for d in rows if d.symbol == symbol]
        return list(rows)

class RealMT5Client:
    """Adapter over the MetaTrader5 module (Windows/MT5 environment only)."""

    def __init__(self) -> None:
        try:
            import MetaTrader5 as mt5  # type: ignore
        except Exception as exc:  # pragma: no cover - environment dependent
            raise RuntimeError("MetaTrader5 is not available in this environment") from exc
        self._mt5 = mt5

    def initialize(self) -> bool:
        return bool(self._mt5.initialize())

    def shutdown(self) -> None:
        self._mt5.shutdown()

    def terminal_info(self) -> Any:
        return self._mt5.terminal_info()

    def account_info(self) -> MT5Account:
        info = self._mt5.account_info()
        if info is None:
            raise RuntimeError("MT5 account_info returned None")
        return MT5Account(
            balance=float(info.balance),
            equity=float(info.equity),
            currency=str(info.currency),
            login=int(info.login),
            server=str(info.server),
        )

    def positions_get(self, symbol: str | None = None) -> list[MT5Position]:
        positions = self._mt5.positions_get(symbol=symbol) if symbol else self._mt5.positions_get()
        if positions is None:
            return []
        out: list[MT5Position] = []
        for p in positions:
            out.append(
                MT5Position(
                    ticket=int(p.ticket),
                    position_id=int(getattr(p, "identifier", p.ticket)),
                    symbol=str(p.symbol),
                    side="buy" if p.type == self._mt5.POSITION_TYPE_BUY else "sell",
                    volume=float(p.volume),
                    entry_price=float(p.price_open),
                    stop_loss=float(p.sl) if p.sl else None,
                    take_profit=float(p.tp) if p.tp else None,
                    opened_at=datetime.fromtimestamp(int(p.time), tz=timezone.utc),
                    magic_number=int(p.magic),
                    comment=str(getattr(p, "comment", "")),
                    current_price=float(p.price_current),
                    profit=float(p.profit),
                    swap=float(getattr(p, "swap", 0.0)),
                    commission=float(getattr(p, "commission", 0.0)),
                )
            )
        return out

    def orders_get(self, symbol: str | None = None) -> list[MT5Order]:
        orders = self._mt5.orders_get(symbol=symbol) if symbol else self._mt5.orders_get()
        if orders is None:
            return []
        out: list[MT5Order] = []
        for o in orders:
            order_type_map = {
                self._mt5.ORDER_TYPE_BUY_LIMIT: "buy_limit",
                self._mt5.ORDER_TYPE_SELL_LIMIT: "sell_limit",
                self._mt5.ORDER_TYPE_BUY_STOP: "buy_stop",
                self._mt5.ORDER_TYPE_SELL_STOP: "sell_stop",
            }
            order_type = order_type_map.get(o.type, "unknown")
            out.append(
                MT5Order(
                    ticket=int(o.ticket),
                    symbol=str(o.symbol),
                    order_type=order_type,
                    volume=float(o.volume_initial),
                    price=float(o.price_open),
                    stop_loss=float(o.sl) if o.sl else None,
                    take_profit=float(o.tp) if o.tp else None,
                    created_at=datetime.fromtimestamp(int(o.time_setup), tz=timezone.utc),
                    expires_at=datetime.fromtimestamp(int(o.time_expiration), tz=timezone.utc) if o.time_expiration else None,
                    magic_number=int(o.magic),
                    comment=str(getattr(o, "comment", "")),
                )
            )
        return out

    def history_deals_get(
        self, date_from: datetime, date_to: datetime, symbol: str | None = None
    ) -> list[MT5Deal]:
        deals = self._mt5.history_deals_get(date_from, date_to, symbol=symbol) if symbol else self._mt5.history_deals_get(date_from, date_to)
        if deals is None:
            return []
        out: list[MT5Deal] = []
        for d in deals:
            entry = "in" if getattr(d, "entry", 0) == self._mt5.DEAL_ENTRY_IN else "out"
            out.append(
                MT5Deal(
                    deal_id=int(d.ticket),
                    position_id=int(getattr(d, "position_id", 0)),
                    ticket=int(getattr(d, "order", 0)),
                    symbol=str(d.symbol),
                    side="buy" if d.type == self._mt5.DEAL_TYPE_BUY else "sell",
                    volume=float(d.volume),
                    price=float(d.price),
                    profit=float(getattr(d, "profit", 0.0)),
                    commission=float(getattr(d, "commission", 0.0)),
                    swap=float(getattr(d, "swap", 0.0)),
                    time=datetime.fromtimestamp(int(d.time), tz=timezone.utc),
                    entry_type=entry,
                    magic_number=int(getattr(d, "magic", 0)),
                    comment=str(getattr(d, "comment", "")),
                )
            )
        return out
