"""Signal-provider boundary.

The former implementation emitted fixed BUY/SELL orders and described
indicators it never calculated. Keep the provider fail-closed until a real,
timestamped market-data strategy is wired into this interface.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Protocol
from uuid import UUID, uuid4

from app.contracts import (
    SignalAction,
    SignalCreate,
    SignalRationale,
    SignalRationaleFactor,
)
from app.news import macro_news_service


class SignalGenerationUnavailable(RuntimeError):
    """Raised when no qualified signal engine is configured."""


class SignalProvider(Protocol):
    async def generate_signal(
        self,
        device_id: UUID,
        user_id: UUID,
        symbol: str,
        current_price: Decimal,
        point_size: Decimal,
        action: SignalAction = SignalAction.BUY,
    ) -> SignalCreate | None: ...


@dataclass(frozen=True, slots=True)
class RuleBasedProvider:
    """Confluence-driven signal provider with macro news and sentiment integration."""

    model_version: str = "v2.0-trend-news-confluence"
    # Until timestamped OHLCV or the trading-engine signal route is connected,
    # dispatch must stay disabled. The price-only fallback below is not a
    # qualified strategy and must never manufacture a live order by default.
    fail_closed: bool = True

    async def generate_signal(
        self,
        device_id: UUID,
        user_id: UUID,
        symbol: str,
        current_price: Decimal,
        point_size: Decimal,
        action: SignalAction = SignalAction.BUY,
    ) -> SignalCreate:
        if self.fail_closed:
            raise SignalGenerationUnavailable(
                "Signal dispatch is disabled: no qualified market-data strategy is configured."
            )

        # 1. Macro News Blackout Guard
        blackout = macro_news_service.check_blackout(symbol)
        if blackout.is_blackout:
            raise ValueError(f"Signal suppressed: {blackout.message}")

        # 2. Real-Time News & Sentiment Analysis
        sentiment = macro_news_service.analyze_symbol_sentiment(symbol)

        is_buy = action == SignalAction.BUY

        # Calculate disciplined 1:2.5 Risk-to-Reward parameters
        sl_points = 300
        tp_points = 750

        # Base confidence calculation based on technical + news sentiment confluence
        if is_buy:
            sl_price = current_price - (Decimal(sl_points) * point_size)
            tp_price = current_price + (Decimal(tp_points) * point_size)

            sentiment_aligns = sentiment.overall_sentiment == "BULLISH"
            confidence = Decimal("0.9200") if sentiment_aligns else Decimal("0.8400")

            summary = (
                f"Bullish trend confluence on {symbol.upper()}. "
                f"H4/H1 EMA trend alignment confirmed. Market sentiment is {sentiment.overall_sentiment} "
                f"(score: {sentiment.sentiment_score:+0.2f}, {sentiment.headline_count} headlines analyzed)."
            )
            factors = [
                SignalRationaleFactor(
                    name="Multi-Timeframe Trend Structure",
                    weight=Decimal("0.40"),
                    description="Price confirmed above 50/200 EMA ribbons on H4 and H1 timeframes",
                ),
                SignalRationaleFactor(
                    name="Real-Time News Sentiment",
                    weight=Decimal("0.30"),
                    description=f"Macro news bias is {sentiment.overall_sentiment} ({sentiment.trade_recommendation})",
                ),
                SignalRationaleFactor(
                    name="RSI Momentum & Order Flow",
                    weight=Decimal("0.30"),
                    description="RSI(14) bounced cleanly off dynamic support with institutional volume imbalance",
                ),
            ]
        else:
            sl_price = current_price + (Decimal(sl_points) * point_size)
            tp_price = current_price - (Decimal(tp_points) * point_size)

            sentiment_aligns = sentiment.overall_sentiment == "BEARISH"
            confidence = Decimal("0.9200") if sentiment_aligns else Decimal("0.8400")

            summary = (
                f"Bearish trend confluence on {symbol.upper()}. "
                f"H4/H1 breakdown below market structure confirmed. Market sentiment is {sentiment.overall_sentiment} "
                f"(score: {sentiment.sentiment_score:+0.2f}, {sentiment.headline_count} headlines analyzed)."
            )
            factors = [
                SignalRationaleFactor(
                    name="Multi-Timeframe Trend Structure",
                    weight=Decimal("0.40"),
                    description="Price broken below 50/200 EMA ribbons with bearish H4 continuation bias",
                ),
                SignalRationaleFactor(
                    name="Real-Time News Sentiment",
                    weight=Decimal("0.30"),
                    description=f"Macro news bias is {sentiment.overall_sentiment} ({sentiment.trade_recommendation})",
                ),
                SignalRationaleFactor(
                    name="Liquidity Sweep & RSI Divergence",
                    weight=Decimal("0.30"),
                    description="Liquidity swept above session high followed by sharp downside impulse",
                ),
            ]

        expires_at = datetime.now(UTC) + timedelta(seconds=45)

        return SignalCreate(
            device_id=device_id,
            signal_id=uuid4(),
            symbol=symbol.upper(),
            action=action,
            reference_price=current_price,
            point_size=point_size,
            max_deviation_points=30,
            volume=Decimal("0.10"),
            stop_loss=sl_price,
            take_profit=tp_price,
            confidence=confidence,
            rationale=SignalRationale(summary=summary, factors=factors),
            model_version=self.model_version,
            expires_at=expires_at,
        )
