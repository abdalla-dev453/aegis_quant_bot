"""Regime-aware strategy library and deterministic strategy blending.

Strategies are signal producers only. Existing AI proposal validation,
portfolio checks, order sizing, broker checks, and execution controls remain
authoritative after orchestration.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import Enum
from typing import Any

import pandas as pd

from advanced_technical_analysis import MarketRegime, MarketRegimeAnalysis
from config import STRATEGY
from strategy import (
    SentimentReading,
    TradeDirection,
    Trend,
    generate_signal,
    is_news_blackout,
)


class RegimeState(str, Enum):
    BULL = "bull"
    BEAR = "bear"
    SIDEWAYS = "sideways"
    HIGH_VOLATILITY = "high_volatility_spike"
    UNCERTAIN = "uncertain"


@dataclass(frozen=True)
class StrategyVote:
    name: str
    direction: TradeDirection
    confidence: float
    weight: float
    reason: str


@dataclass(frozen=True)
class OrchestrationDecision:
    regime: RegimeState
    direction: TradeDirection
    selected_strategy: str
    confidence: float
    reason: str
    weights: dict[str, float]
    votes: tuple[StrategyVote, ...]
    risk_reduction: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "regime": self.regime.value,
            "direction": self.direction.value,
            "selected_strategy": self.selected_strategy,
            "confidence": self.confidence,
            "reason": self.reason,
            "weights": self.weights,
            "votes": [
                {**asdict(vote), "direction": vote.direction.value}
                for vote in self.votes
            ],
            "risk_reduction": self.risk_reduction,
        }


def classify_regime(
    df: pd.DataFrame,
    analysis: MarketRegimeAnalysis,
    trend: Trend,
) -> RegimeState:
    """Classify directional regime and detect volatility spikes fail-closed."""
    if df.empty or "atr" not in df or len(df) < 50:
        return RegimeState.UNCERTAIN
    atr = pd.to_numeric(df["atr"], errors="coerce").dropna()
    if len(atr) < 30:
        return RegimeState.UNCERTAIN
    baseline = float(atr.iloc[-30:].median())
    latest = float(atr.iloc[-1])
    returns = pd.to_numeric(df["close"], errors="coerce").pct_change().dropna()
    return_spike = False
    if len(returns) >= 30:
        window = returns.iloc[-30:]
        std = float(window.std())
        return_spike = std > 0 and abs(float(window.iloc[-1])) >= 3.0 * std
    if baseline > 0 and latest / baseline >= STRATEGY.atr_spike_multiple or return_spike:
        return RegimeState.HIGH_VOLATILITY
    if analysis.regime == MarketRegime.VOLATILE:
        return RegimeState.HIGH_VOLATILITY
    if analysis.regime == MarketRegime.RANGING:
        return RegimeState.SIDEWAYS
    if analysis.regime == MarketRegime.TRENDING:
        if trend == Trend.BULLISH:
            return RegimeState.BULL
        if trend == Trend.BEARISH:
            return RegimeState.BEAR
    return RegimeState.UNCERTAIN


def _trend_vote(
    symbol: str, h1: pd.DataFrame, h4: pd.DataFrame,
    sentiment: SentimentReading, evaluation_time: Any,
) -> StrategyVote:
    signal = generate_signal(symbol, h1, h4, sentiment, evaluation_time)
    detail = signal.reason
    if not h1.empty:
        latest = h1.iloc[-1]
        ema_columns = sorted(
            (column for column in h1.columns if column.startswith("ema_")),
            key=lambda column: int(column.split("_")[-1]),
        )
        if len(ema_columns) >= 2:
            detail += (
                f"; RSI={float(latest.get('rsi', 0.0)):.2f}; "
                f"{ema_columns[0]}={float(latest[ema_columns[0]]):.6f}; "
                f"{ema_columns[-1]}={float(latest[ema_columns[-1]]):.6f}"
            )
    return StrategyVote(
        name="trend_following",
        direction=signal.direction,
        confidence=0.75 if signal.direction != TradeDirection.NONE else 0.0,
        weight=0.0,
        reason=detail,
    )


def _mean_reversion_vote(h1: pd.DataFrame, sentiment: SentimentReading) -> StrategyVote:
    if h1.empty or is_news_blackout(sentiment):
        return StrategyVote("mean_reversion", TradeDirection.NONE, 0.0, 0.0, "news blackout or missing data")
    if STRATEGY.require_news_feed and not sentiment.feed_available:
        return StrategyVote("mean_reversion", TradeDirection.NONE, 0.0, 0.0, "required news feed unavailable")
    required = {"close", "rsi", "bb_lower_pct", "bb_upper_pct"}
    if not required.issubset(h1.columns):
        return StrategyVote("mean_reversion", TradeDirection.NONE, 0.0, 0.0, "indicator features unavailable")
    last = h1.iloc[-1]
    close = float(last["close"])
    lower = float(last["bb_lower_pct"]) * close
    upper = float(last["bb_upper_pct"]) * close
    rsi = float(last["rsi"])
    if rsi <= 30.0 and close <= lower:
        return StrategyVote("mean_reversion", TradeDirection.BUY, 0.70, 0.0, "RSI oversold and close at/below lower Bollinger band")
    if rsi >= 70.0 and close >= upper:
        return StrategyVote("mean_reversion", TradeDirection.SELL, 0.70, 0.0, "RSI overbought and close at/above upper Bollinger band")
    return StrategyVote("mean_reversion", TradeDirection.NONE, 0.0, 0.0, "no band/RSI reversion setup")


def orchestrate_strategies(
    symbol: str,
    h1: pd.DataFrame,
    h4: pd.DataFrame,
    analysis: MarketRegimeAnalysis,
    sentiment: SentimentReading,
    evaluation_time: Any = None,
) -> OrchestrationDecision:
    """Blend specialist votes with regime-dependent weights and volatility guard."""
    from strategy import get_multi_timeframe_trend

    trend = get_multi_timeframe_trend(h1, h4)
    regime = classify_regime(h1, analysis, trend)
    if regime == RegimeState.HIGH_VOLATILITY:
        return OrchestrationDecision(
            regime, TradeDirection.NONE, "risk_gate", 0.0,
            "High volatility spike: block new entries pending market normalization",
            {"trend_following": 0.0, "mean_reversion": 0.0, "arbitrage": 0.0},
            (), 0.0,
        )

    if regime in {RegimeState.BULL, RegimeState.BEAR}:
        weights = {
            "trend_following": STRATEGY.trend_weight_directional if STRATEGY.enable_trend_following else 0.0,
            "mean_reversion": STRATEGY.mean_weight_directional if STRATEGY.enable_mean_reversion else 0.0,
            "arbitrage": 0.0,
        }
        risk_reduction = 1.0
    elif regime == RegimeState.SIDEWAYS:
        weights = {
            "trend_following": STRATEGY.trend_weight_sideways if STRATEGY.enable_trend_following else 0.0,
            "mean_reversion": STRATEGY.mean_weight_sideways if STRATEGY.enable_mean_reversion else 0.0,
            "arbitrage": 0.0,
        }
        risk_reduction = 1.0
    else:
        weights = {"trend_following": 0.0, "mean_reversion": 0.0, "arbitrage": 0.0}
        risk_reduction = 0.0

    trend_vote = _trend_vote(symbol, h1, h4, sentiment, evaluation_time)
    mean_vote = _mean_reversion_vote(h1, sentiment)
    votes = (
        StrategyVote(**{**asdict(trend_vote), "weight": weights["trend_following"]}),
        StrategyVote(**{**asdict(mean_vote), "weight": weights["mean_reversion"]}),
    )
    signed_score = sum(
        vote.weight * vote.confidence * (1 if vote.direction == TradeDirection.BUY else -1 if vote.direction == TradeDirection.SELL else 0)
        for vote in votes
    )
    threshold = STRATEGY.strategy_vote_threshold
    direction = TradeDirection.BUY if signed_score >= threshold else TradeDirection.SELL if signed_score <= -threshold else TradeDirection.NONE
    active = [vote for vote in votes if vote.direction == direction and vote.weight > 0]
    selected = max(active, key=lambda vote: vote.weight * vote.confidence) if active else None
    reason = selected.reason if selected else "No strategy reached the weighted direction threshold"
    if regime == RegimeState.UNCERTAIN:
        reason = "Uncertain market regime; entries held"
    return OrchestrationDecision(
        regime, direction, selected.name if selected else "none",
        min(1.0, abs(signed_score)), reason, weights, votes, risk_reduction,
    )
