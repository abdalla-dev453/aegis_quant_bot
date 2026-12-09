"""
main.py
-------
Asynchronous execution loop. Runs continuously, polling for newly closed
H1 candles per symbol and only re-evaluating a symbol's signal once its
candle has actually closed (never mid-candle, which would repaint).

Usage:
    python main.py
"""

from __future__ import annotations

from compat import assert_supported_python

assert_supported_python()

import asyncio
import hashlib
import logging
import logging.handlers
import os
import signal
import socket
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import httpx
import pandas as pd

from adaptive_optimization import adaptive_optimizer
from advanced_technical_analysis import (
    analyze_trend_maturity,
    analyze_volume,
    calculate_adx,
    calculate_macd,
    compute_advanced_indicators,
    detect_market_regime,
    detect_support_resistance,
)
from ai_engine import ProposalAction, propose_trade, validate_ai_configuration
from config import (
    ADAPTIVE,
    ADVANCED_ANALYSIS,
    ADVANCED_RISK,
    AI,
    CANDLES_TO_FETCH,
    CREDENTIALS,
    DEPLOYMENT,
    EA_BRIDGE,
    EXECUTION,
    INDICATORS,
    INITIAL_BACKOFF_SECONDS,
    LOGGING,
    MAX_BACKOFF_SECONDS,
    PREDICTION,
    RISK,
    STRATEGY,
    TIMEFRAME_BIAS,
    TIMEFRAME_TRIGGER,
    TRADING_SYMBOLS,
)
from audit_log import append_audit_event, verify_audit_log
from data_provider import (
    MT5ConnectionError,
    get_rates,
    initialize_connection,
    mt5,
    mt5_operation_lock,
    resolve_and_validate_symbols,
    resolved_symbol,
    shutdown_connection,
)
from execution import (
    classify_execution_result,
    manage_trailing_stops,
    place_order,
    sync_closed_trade_outcomes,
)
from intelligent_position_manager import IntelligentPositionManager
from news_provider import get_latest_high_impact_news, score_news_sentiment
from portfolio_risk_manager import portfolio_risk_manager
from paper_trading import paper_trader
from prediction_engine import (
    PatternRecognitionEngine,
    PricePredictionEngine,
    VolatilityForecaster,
)
from recovery import reconcile_after_restart, save_current_broker_snapshot
from runtime_state import (
    add_log,
    control_state,
    record_order,
    record_proposal,
    set_control,
    update,
)
from self_healing import data_quality_checker, self_healing_manager
from strategy import (
    TradeDirection,
    TradeSignal,
    Trend,
    compute_indicators,
    sentiment_from_news_result,
)
from strategy_orchestrator import orchestrate_strategies

logger = logging.getLogger("trading_bot.main")
_instance_lock_handle = None


def _pause_entries_unless_halted(reason: str, source: str) -> None:
    """A recovery fault must never undo an operator's stronger HALTED state."""
    if control_state().get("status") == "HALTED":
        logger.error("Keeping operator HALTED state; recovery issue: %s", reason)
        return
    set_control("PAUSED", reason=reason, source=source)

# Initialize advanced systems
prediction_engine = PricePredictionEngine()
_model_last_trained: dict[str, datetime] = {}
pattern_engine = PatternRecognitionEngine()
volatility_forecaster = VolatilityForecaster()
position_manager = IntelligentPositionManager()


class EABridgeClient:
    """Client for pushing signals to the EA Bridge API."""

    def __init__(self) -> None:
        self._enabled = EA_BRIDGE.enabled
        self._base_url = EA_BRIDGE.base_url.rstrip("/")
        self._api_token = EA_BRIDGE.api_token
        self._timeout = EA_BRIDGE.timeout_seconds
        self._max_retries = EA_BRIDGE.max_retries
        self._session: httpx.AsyncClient | None = None

    async def _get_session(self) -> httpx.AsyncClient:
        if self._session is None or self._session.is_closed:
            self._session = httpx.AsyncClient(
                base_url=self._base_url,
                headers={"X-API-Key": self._api_token, "Content-Type": "application/json"},
                timeout=httpx.Timeout(self._timeout),
            )
        return self._session

    async def push_signal(
        self,
        device_id: str,
        signal_id: str,
        symbol: str,
        action: str,
        reference_price: float,
        point_size: float,
        volume: float,
        stop_loss: float,
        take_profit: float,
        confidence: float,
        rationale: dict,
        model_version: str,
        expires_at: datetime,
    ) -> bool:
        """Push a signal to the EA Bridge. Returns True on success."""
        if not self._enabled:
            return True  # No-op when disabled

        session = await self._get_session()
        payload = {
            "device_id": device_id,
            "signal_id": signal_id,
            "symbol": symbol,
            "action": action,
            "reference_price": str(reference_price),
            "point_size": str(point_size),
            "max_deviation_points": RISK.deviation_points,
            "volume": str(volume),
            "stop_loss": str(stop_loss),
            "take_profit": str(take_profit),
            "confidence": str(confidence),
            "rationale": rationale,
            "model_version": model_version,
            "expires_at": expires_at.isoformat(),
        }

        for attempt in range(self._max_retries):
            try:
                resp = await session.post("/ea/v1/signals/ingest", json=payload)
                if resp.is_success:
                    logger.info("Signal %s pushed to EA Bridge for device %s", signal_id, device_id)
                    return True
                else:
                    logger.warning("EA Bridge ingest failed: %s - %s", resp.status_code, resp.text)
            except Exception as e:
                logger.warning("EA Bridge ingest attempt %d failed: %s", attempt + 1, e)

            if attempt < self._max_retries - 1:
                await asyncio.sleep(0.5 * (attempt + 1))

        logger.error("Failed to push signal %s to EA Bridge after %d retries", signal_id, self._max_retries)
        return False

    async def close(self) -> None:
        if self._session and not self._session.is_closed:
            await self._session.aclose()
            self._session = None


ea_bridge_client = EABridgeClient()


def _systemd_notify(message: str) -> None:
    notify_socket = os.getenv("NOTIFY_SOCKET")
    if not notify_socket:
        return
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as notifier:
        notifier.sendto(message.encode(), notify_socket)


def acquire_single_instance_lock() -> None:
    """Keep a local OS lock for the process lifetime to prevent duplicate runners."""
    # DISABLED for WSL development - Windows Python on WSL paths doesn't support msvcrt.locking
    return
    global _instance_lock_handle
    lock_path = os.getenv(
        "INSTANCE_LOCK_FILE", str(Path(__file__).with_name(".aegis-trading-engine.lock"))
    )
    lock_handle = open(lock_path, "a+b")
    lock_handle.seek(0)
    if os.name == "nt":
        import msvcrt

        if lock_handle.read(1) == b"":
            lock_handle.write(b"\0")
            lock_handle.flush()
        lock_handle.seek(0)
        try:
            msvcrt.locking(lock_handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            lock_handle.close()
            raise RuntimeError(f"Another trading-engine process holds {lock_path}") from exc
    else:
        import fcntl

        try:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            lock_handle.close()
            raise RuntimeError(f"Another trading-engine process holds {lock_path}") from exc
    _instance_lock_handle = lock_handle


def notify_systemd(message: str) -> None:
    try:
        _systemd_notify(message)
    except OSError:
        logger.debug("systemd notification failed", exc_info=True)


def start_dashboard_api() -> None:
    import uvicorn

    from api import app

    config = uvicorn.Config(
        app,
        host=DEPLOYMENT.api_host,
        port=DEPLOYMENT.api_port,
        log_level="warning",
    )
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None
    api_thread = threading.Thread(target=server.run, daemon=True)
    api_thread.start()

    for _ in range(100):
        if server.started:
            logger.info(
                "Dashboard API listening on http://%s:%s",
                DEPLOYMENT.api_host,
                DEPLOYMENT.api_port,
            )
            return
        if not api_thread.is_alive():
            raise RuntimeError("Dashboard API failed to start")
        time.sleep(0.1)
    raise RuntimeError("Dashboard API did not become ready within 10 seconds")


def setup_logging() -> None:
    level = getattr(logging, LOGGING.level.upper(), logging.INFO)
    fmt = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"

    root = logging.getLogger("trading_bot")
    root.setLevel(level)

    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(logging.Formatter(fmt))
    root.addHandler(console)

    file_handler = logging.handlers.RotatingFileHandler(
        LOGGING.log_file, maxBytes=5_000_000, backupCount=5
    )
    file_handler.setFormatter(logging.Formatter(fmt))
    root.addHandler(file_handler)


class LastCandleTracker:
    """Tracks the last-seen closed candle timestamp per symbol to avoid
    re-evaluating the same H1 candle repeatedly while we wait for the next
    one to close."""

    def __init__(self) -> None:
        self._last_seen: dict[str, pd.Timestamp] = {}

    def is_new_candle(self, symbol: str, candle_time: pd.Timestamp) -> bool:
        prev = self._last_seen.get(symbol)
        return prev is None or candle_time > prev

    def mark_seen(self, symbol: str, candle_time: pd.Timestamp) -> None:
        self._last_seen[symbol] = candle_time


def _entry_time_block_reason(now: datetime | None = None) -> str | None:
    """Apply the configured UTC rollover and weekend no-entry windows."""
    now = (now or datetime.now(UTC)).astimezone(UTC)
    minute_of_day = now.hour * 60 + now.minute

    if STRATEGY.enable_weekend_protection:
        if now.weekday() == 4 and now.hour >= STRATEGY.weekend_close_friday_hour_utc:
            return "configured Friday UTC close window"
        if now.weekday() == 5:
            return "configured weekend closure"
        if now.weekday() == 6 and now.hour < STRATEGY.weekend_open_sunday_hour_utc:
            return "configured Sunday UTC pre-open window"

    if STRATEGY.enable_rollover_protection:
        start = STRATEGY.rollover_start_minute_utc
        end = STRATEGY.rollover_end_minute_utc
        in_blackout = start <= minute_of_day < end if start < end else (
            minute_of_day >= start or minute_of_day < end
        )
        if in_blackout:
            return "configured daily UTC rollover window"
    return None


async def evaluate_symbol(symbol: str, tracker: LastCandleTracker) -> None:
    """Fetch data, check for a new closed H1 candle, and act on a fresh signal."""
    try:
        # Fetch H1 and H4 concurrently — the two calls are independent and
        # each spends most of its time blocked on the MT5 IPC call.
        df_h1_raw, df_h4_raw = await asyncio.gather(
            asyncio.to_thread(get_rates, symbol, TIMEFRAME_TRIGGER, CANDLES_TO_FETCH),
            asyncio.to_thread(get_rates, symbol, TIMEFRAME_BIAS, CANDLES_TO_FETCH),
        )

        # NaN/NaT guard: a garbage timestamp must not corrupt the tracker
        latest_candle_time = pd.Timestamp(df_h1_raw.index[-1])
        if pd.isna(latest_candle_time):
            logger.warning("%s: latest candle timestamp is NaT — skipping cycle.", symbol)
            return

        if not tracker.is_new_candle(symbol, latest_candle_time):
            return  # already evaluated this candle; nothing to do yet

        df_h1, df_h4 = await asyncio.gather(
            asyncio.to_thread(compute_indicators, df_h1_raw),
            asyncio.to_thread(compute_indicators, df_h4_raw),
        )

        # Keep simulated positions managed on every new closed candle, even
        # when entry-time, news, or strategy gates block a new proposal.
        if not EXECUTION.live_orders_enabled:
            with mt5_operation_lock():
                info = mt5.symbol_info(symbol) if mt5 is not None else None
                tick = mt5.symbol_info_tick(symbol) if mt5 is not None else None
            if info is None:
                raise RuntimeError(f"Paper position management lacks broker point size for {symbol}")
            point = float(getattr(info, "point", 0.0) or 0.0)
            spread_price = (
                max(0.0, float(tick.ask) - float(tick.bid))
                if tick is not None else RISK.max_spread_points * point
            )
            latest_bar = df_h1_raw.iloc[-1]
            closed_paper_trades = await asyncio.to_thread(
                paper_trader.process_closed_candle,
                symbol,
                latest_candle_time.isoformat(),
                {key: float(latest_bar[key]) for key in ("open", "high", "low", "close")},
                spread_price,
                float(df_h1.iloc[-1]["atr"]) if not df_h1.empty else None,
            )
            for closed_trade in closed_paper_trades:
                append_audit_event("paper_position_closed", closed_trade)

        time_block = _entry_time_block_reason()
        if time_block:
            tracker.mark_seen(symbol, latest_candle_time)
            record_proposal({
                "symbol": symbol,
                "action": "HOLD",
                "status": "blocked",
                "blocked_by": "entry_time_window",
                "signal_reason": time_block,
                "candle_time": latest_candle_time.isoformat(),
            })
            add_log("INFO", f"{symbol} entry evaluation skipped: {time_block}")
            return

        if df_h1.empty or df_h4.empty:
            logger.warning("%s: not enough warmed-up candle data yet, skipping.", symbol)
            tracker.mark_seen(symbol, latest_candle_time)
            return

        # Validate data quality
        data_valid, data_error = data_quality_checker.validate_dataframe(df_h1, symbol)
        if not data_valid:
            logger.warning("%s: data quality check failed: %s", symbol, data_error)
            tracker.mark_seen(symbol, latest_candle_time)
            return

        # Add advanced indicators if enabled
        if ADVANCED_ANALYSIS.use_adx or ADVANCED_ANALYSIS.use_macd:
            df_h1 = await asyncio.to_thread(compute_advanced_indicators, df_h1)
            df_h4 = await asyncio.to_thread(compute_advanced_indicators, df_h4)

        tracker.mark_seen(symbol, latest_candle_time)
        h1_last, h4_last = df_h1.iloc[-1], df_h4.iloc[-1]
        
        # Advanced market analysis
        market_regime = await asyncio.to_thread(detect_market_regime, df_h1)
        sr_levels = await asyncio.to_thread(detect_support_resistance, df_h1)
        trend_maturity = await asyncio.to_thread(analyze_trend_maturity, df_h1, df_h4)
        volume_analysis = await asyncio.to_thread(analyze_volume, df_h1) if ADVANCED_ANALYSIS.use_volume_confirmation else None
        
        # Build enhanced market context
        market_context = {
            "candle_time_utc": latest_candle_time.isoformat(),
            "trigger_timeframe": TIMEFRAME_TRIGGER,
            "bias_timeframe": TIMEFRAME_BIAS,
            "h1": {
                "close": float(h1_last["close"]),
                "ema_fast": float(h1_last[f"ema_{INDICATORS.ema_fast}"]),
                "ema_slow": float(h1_last[f"ema_{INDICATORS.ema_slow}"]),
                "rsi": float(h1_last["rsi"]),
                "atr": float(h1_last["atr"]),
            },
            "h4": {
                "close": float(h4_last["close"]),
                "ema_fast": float(h4_last[f"ema_{INDICATORS.ema_fast}"]),
                "ema_slow": float(h4_last[f"ema_{INDICATORS.ema_slow}"]),
                "rsi": float(h4_last["rsi"]),
                "atr": float(h4_last["atr"]),
            },
            "advanced_analysis": {
                "market_regime": market_regime.regime.value,
                "regime_confidence": market_regime.confidence,
                "support_levels": sr_levels.support_levels,
                "resistance_levels": sr_levels.resistance_levels,
                "trend_maturity": trend_maturity.stage,
                "trend_strength": trend_maturity.strength_score,
                "volume_surge": volume_analysis.surge_detected if volume_analysis else False,
                "volume_ratio": volume_analysis.volume_ratio if volume_analysis else 0.0,
            }
        }
        
        # Add ADX and MACD if available
        if ADVANCED_ANALYSIS.use_adx and f'adx_{ADVANCED_ANALYSIS.adx_period}' in df_h1.columns:
            adx_result = await asyncio.to_thread(calculate_adx, df_h1)
            market_context["advanced_analysis"]["adx"] = adx_result.adx_value
            market_context["advanced_analysis"]["trend_strength"] = adx_result.trend_strength.value
        
        if ADVANCED_ANALYSIS.use_macd and 'macd' in df_h1.columns:
            macd_result = await asyncio.to_thread(calculate_macd, df_h1)
            market_context["advanced_analysis"]["macd_signal"] = macd_result.signal_type
        
        # Pattern recognition if enabled
        if PREDICTION.enable_pattern_detection:
            patterns = await asyncio.to_thread(pattern_engine.detect_patterns, df_h1)
            market_context["advanced_analysis"]["detected_patterns"] = [
                {"pattern": p.pattern_name, "confidence": p.confidence, "direction": p.direction.value}
                for p in patterns
            ]
        
        # Volatility forecasting if enabled
        if PREDICTION.enable_volatility_forecasting:
            volatility_forecast = await asyncio.to_thread(volatility_forecaster.forecast_volatility, df_h1)
            market_context["advanced_analysis"]["volatility_forecast"] = {
                "regime": volatility_forecast.volatility_regime,
                "expected_volatility": volatility_forecast.expected_volatility,
                "breakout_probability": volatility_forecast.breakout_probability
            }
        
        # Price prediction if enabled
        if PREDICTION.enable_price_prediction:
            # Refresh at most daily per symbol using only the closed candle
            # history available at this point. Prediction remains advisory;
            # deterministic strategy and execution guards still decide trades.
            last_trained = _model_last_trained.get(symbol)
            if last_trained is None or (latest_candle_time.to_pydatetime() - last_trained).total_seconds() >= 24 * 3600:
                trained = await asyncio.to_thread(prediction_engine.train_model, df_h1)
                _model_last_trained[symbol] = latest_candle_time.to_pydatetime()
                if not trained:
                    logger.info("%s model refresh skipped or unavailable; using existing model/fallback", symbol)
            price_prediction = await asyncio.to_thread(prediction_engine.predict_price_move, df_h1)
            market_context["advanced_analysis"]["price_prediction"] = {
                "direction": price_prediction.direction.value,
                "confidence": price_prediction.confidence,
                "target_price": price_prediction.target_price
            }
        
        news_result = await asyncio.to_thread(get_latest_high_impact_news, 10, 24)
        news_sentiment = score_news_sentiment(news_result.items)
        sentiment_reading = sentiment_from_news_result(news_result.items, news_result.warning)
        strategy_decision = orchestrate_strategies(
            symbol, df_h1, df_h4, market_regime, sentiment_reading,
            evaluation_time=latest_candle_time.to_pydatetime(),
        )
        market_context["news_sentiment"] = {
            "score": news_sentiment,
            "method": "transparent_lexicon",
            "headline_count": len(news_result.items),
        }
        market_context["strategy_orchestration"] = strategy_decision.to_dict()
        if strategy_decision.regime.value == "high_volatility_spike":
            decision_record = {
                "symbol": symbol,
                "action": "HOLD",
                "status": "blocked",
                "blocked_by": "high_volatility_regime",
                "signal_reason": strategy_decision.reason,
                "strategy_decision": strategy_decision.to_dict(),
                "candle_time": latest_candle_time.isoformat(),
            }
            record_proposal(decision_record)
            add_log("WARN", f"{symbol} entries blocked by high volatility regime")
            return
        proposal = await propose_trade(
            symbol, market_context, news_result.items, news_result.warning
        )
        confidence_blocked = (
            proposal.action != ProposalAction.HOLD
            and proposal.confidence_score < AI.min_confidence
        )
        direction = {
            ProposalAction.BUY: TradeDirection.BUY,
            ProposalAction.SELL: TradeDirection.SELL,
            ProposalAction.HOLD: TradeDirection.NONE,
        }[proposal.action]
        if confidence_blocked:
            direction = TradeDirection.NONE
        technical = 1.0 if direction == TradeDirection.BUY else -1.0 if direction == TradeDirection.SELL else 0.0
        logger.info("%s | candle=%s | AI action=%s | confidence=%.2f | reason=%s", symbol, latest_candle_time, proposal.action.value, proposal.confidence_score, proposal.reasoning)
        update(
            last_signal={
                "composite": technical,
                "label": proposal.action.value,
                "technical": technical,
                "sentiment": news_sentiment,
                "momentum": technical,
                "regime": strategy_decision.regime.value,
                "strategy": strategy_decision.selected_strategy,
            }
        )
        add_log("INFO", f"{symbol} AI {proposal.action.value}: {proposal.reasoning}")

        control = control_state()
        proposal_record = {
            "symbol": symbol,
            "action": proposal.action.value,
            "volume": proposal.volume,
            "stop_loss": proposal.stop_loss,
            "take_profit": proposal.take_profit,
            "confidence_score": proposal.confidence_score,
            "reasoning": proposal.reasoning,
            "status": "received",
            "candle_time": latest_candle_time.isoformat(),
            "market_regime": strategy_decision.regime.value,
            "strategy_decision": strategy_decision.to_dict(),
            "trigger_evidence": {
                "rsi": float(h1_last["rsi"]),
                "atr": float(h1_last["atr"]),
                "ema_fast": float(h1_last[f"ema_{INDICATORS.ema_fast}"]),
                "ema_slow": float(h1_last[f"ema_{INDICATORS.ema_slow}"]),
            },
        }

        if control["status"] != "RUNNING" or not control["entriesAllowed"]:
            proposal_record["status"] = "blocked"
            proposal_record["blocked_by"] = f"control={control['status']}"
            record_proposal(proposal_record)
            add_log("INFO", f"{symbol} proposal blocked by control={control['status']}")
            return

        if confidence_blocked:
            proposal_record["status"] = "blocked"
            proposal_record["blocked_by"] = "ai_confidence_threshold"
            proposal_record["signal_reason"] = (
                f"Model confidence {proposal.confidence_score:.2f} is below "
                f"configured minimum {AI.min_confidence:.2f}"
            )
            record_proposal(proposal_record)
            add_log("INFO", f"{symbol} AI proposal blocked by confidence policy")
            return

        if direction in (TradeDirection.BUY, TradeDirection.SELL):
            signal = TradeSignal(
                strategy_decision.direction,
                strategy_decision.reason,
                Trend.BULLISH if strategy_decision.direction == TradeDirection.BUY else Trend.BEARISH if strategy_decision.direction == TradeDirection.SELL else Trend.NEUTRAL,
                sentiment_reading.score,
                float(h1_last["atr"]),
            )
            if news_result.warning and STRATEGY.require_news_feed:
                signal.direction = TradeDirection.NONE
                signal.reason = f"News feed warning: {news_result.warning}"
            if signal.direction != direction:
                proposal_record["status"] = "blocked"
                proposal_record["blocked_by"] = "deterministic_strategy"
                proposal_record["signal_reason"] = signal.reason
                record_proposal(proposal_record)
                add_log("INFO", f"{symbol} proposal blocked by deterministic gate: {signal.reason}")
                return

            # Portfolio risk check
            if ADVANCED_RISK.enable_portfolio_risk:
                portfolio_allowed, portfolio_reason = await asyncio.to_thread(
                    portfolio_risk_manager.check_pre_trade_risk,
                    symbol, direction.value, proposal.volume
                )
                if not portfolio_allowed:
                    proposal_record["status"] = "blocked"
                    proposal_record["blocked_by"] = "portfolio_risk"
                    proposal_record["signal_reason"] = portfolio_reason
                    record_proposal(proposal_record)
                    add_log("INFO", f"{symbol} proposal blocked by portfolio risk: {portfolio_reason}")
                    return

            # Volatility-based position sizing adjustment
            adjusted_volume = proposal.volume
            if ADVANCED_RISK.enable_volatility_adjusted_sizing:
                vol_adjustment = await asyncio.to_thread(
                    position_manager.calculate_volatility_adjusted_size,
                    symbol, proposal.volume, df_h1
                )
                adjusted_volume = vol_adjustment.adjusted_size
                logger.info(f"{symbol} volume adjusted: {proposal.volume} -> {adjusted_volume} ({vol_adjustment.reason})")

            audit_context = {
                "signal_id": hashlib.sha256(
                    f"{symbol.upper()}|{latest_candle_time.isoformat()}|{direction.value}".encode()
                ).hexdigest()[:16],
                "direction": direction.value,
                "candle_time": latest_candle_time.isoformat(),
                "ai_confidence_score": proposal.confidence_score,
                "ai_market_context": market_context,
                "live_news": news_result.items,
                "news_warning": news_result.warning,
                "strategy_decision": strategy_decision.to_dict(),
                "advanced_analysis": market_context.get("advanced_analysis", {}),
                "volume_adjustment": adjusted_volume != proposal.volume
            }

            # Push signal to EA Bridge for device execution
            if EA_BRIDGE.enabled and EA_BRIDGE.device_id:
                signal_rationale = {
                    "summary": f"{direction.value} signal for {symbol} based on {strategy_decision.selected_strategy} strategy",
                    "factors": [
                        {"name": "Strategy", "weight": 0.4, "description": strategy_decision.reason},
                        {"name": "Regime", "weight": 0.2, "description": strategy_decision.regime.value},
                        {"name": "Sentiment", "weight": 0.2, "description": f"Score: {news_sentiment:+.2f}"},
                        {"name": "Technical", "weight": 0.2, "description": f"RSI: {float(h1_last['rsi']):.1f}, ATR: {float(h1_last['atr']):.5f}"},
                    ]
                }
                point_size = float(getattr(mt5.symbol_info(symbol), "point", 0.00001)) if mt5 else 0.00001
                await ea_bridge_client.push_signal(
                    device_id=EA_BRIDGE.device_id,
                    signal_id=audit_context["signal_id"],
                    symbol=symbol,
                    action=direction.value,
                    reference_price=float(h1_last["close"]),
                    point_size=point_size,
                    volume=adjusted_volume,
                    stop_loss=proposal.stop_loss,
                    take_profit=proposal.take_profit,
                    confidence=proposal.confidence_score,
                    rationale=signal_rationale,
                    model_version=AI.model,
                    expires_at=latest_candle_time.to_pydatetime().replace(tzinfo=UTC),
                )

            result = await asyncio.to_thread(
                place_order, symbol, direction, float(h1_last["atr"]), proposal.reasoning,
                audit_context, adjusted_volume, proposal.stop_loss, proposal.take_profit,
            )
            execution_status = classify_execution_result(result)
            paper_fill: dict[str, object] | None = None
            if result and result.get("paper"):
                request = result.get("request", {})
                with mt5_operation_lock():
                    info = mt5.symbol_info(symbol) if mt5 is not None else None
                if info is None:
                    raise RuntimeError(f"Paper fill lacks broker contract specification for {symbol}")
                tick_size = float(getattr(info, "trade_tick_size", 0.0) or 0.0)
                tick_value = float(getattr(info, "trade_tick_value", 0.0) or 0.0)
                paper_fill = await asyncio.to_thread(
                    paper_trader.open_position,
                    signal_id=audit_context["signal_id"],
                    symbol=symbol,
                    direction=direction.value,
                    volume=float(request["volume"]),
                    entry_price=float(request["price"]),
                    stop_loss=float(request["sl"]),
                    take_profit=float(request["tp"]),
                    atr=float(h1_last["atr"]),
                    cash_per_price_unit_per_lot=tick_value / tick_size if tick_size > 0 else 0.0,
                    point=float(getattr(info, "point", 0.0) or 0.0),
                    strategy=strategy_decision.selected_strategy,
                    candle_time=latest_candle_time.isoformat(),
                    reasoning=proposal.reasoning,
                )
                proposal_record["paper_simulation"] = paper_fill
            if result and result.get("order") and EXECUTION.live_orders_enabled:
                record_order(
                    {
                        "ticket": int(result["order"]),
                        "symbol": symbol,
                        "direction": direction.value,
                        "fill_price": float(result.get("price") or 0.0),
                        "volume": float(result.get("volume") or 0.0),
                        "sl": float(result.get("sl") or 0.0),
                        "tp": float(result.get("tp") or 0.0),
                        "atr": float(h1_last["atr"]),
                        "reason": proposal.reasoning,
                        "strategy": strategy_decision.selected_strategy,
                        "regime": strategy_decision.regime.value,
                        "signal_id": audit_context["signal_id"],
                        "pnl": 0.0,
                        "status": (
                            "partial_fill_reconciliation_required"
                            if execution_status == "partial_fill_reconciliation_required"
                            else "filled"
                        ),
                    }
                )
            proposal_record["status"] = execution_status
            if execution_status == "blocked_or_rejected":
                proposal_record["blocked_by"] = "execution_preflight_or_broker"
            elif execution_status == "partial_fill_reconciliation_required":
                proposal_record["blocked_by"] = "partial_fill_recovery"
            proposal_record["signal_id"] = audit_context["signal_id"]
            record_proposal(proposal_record)
        else:
            record_proposal(proposal_record)

    except OSError as e:
        logger.exception("%s: local persistence failure during signal evaluation", symbol)
        try:
            append_audit_event("signal_evaluation_failure", {"symbol": symbol, "error": str(e)[:500], "kind": "persistence"})
        except OSError:
            logger.critical("Could not write the signal persistence failure to audit", exc_info=True)
        if EXECUTION.live_orders_enabled:
            try:
                _pause_entries_unless_halted(f"Local audit/state persistence failure: {e}", "PERSISTENCE_FAILURE")
            except OSError:
                logger.critical("Could not persist pause after local persistence failure", exc_info=True)
    except MT5ConnectionError as e:
        logger.error("%s: connection error during evaluation: %s", symbol, e)
        try:
            append_audit_event("signal_evaluation_failure", {"symbol": symbol, "error": str(e)[:500], "kind": "mt5_connection"})
        except OSError:
            logger.critical("Could not write the MT5 signal failure to audit", exc_info=True)
            if EXECUTION.live_orders_enabled:
                try:
                    _pause_entries_unless_halted("Audit journal unavailable during MT5 failure", "AUDIT_FAILURE")
                except OSError:
                    logger.critical("Could not persist audit failure pause", exc_info=True)
    except Exception as exc:
        logger.exception("%s: unexpected error during evaluation", symbol)
        try:
            append_audit_event("signal_evaluation_failure", {"symbol": symbol, "error": str(exc)[:500], "kind": "unexpected"})
        except OSError:
            logger.critical("Could not write the signal failure to audit", exc_info=True)
            if EXECUTION.live_orders_enabled:
                try:
                    _pause_entries_unless_halted("Audit journal unavailable during signal failure", "AUDIT_FAILURE")
                except OSError:
                    logger.critical("Could not persist audit failure pause", exc_info=True)


class ErrorBackoff:
    """Circuit-breaker-ish backoff: on consecutive failures, progressively
    delay the loop so a dead feed doesn't spin at full polling rate."""

    def __init__(self) -> None:
        self._consecutive = 0

    def record_success(self) -> None:
        self._consecutive = 0

    def record_failure(self) -> float:
        self._consecutive += 1
        return min(
            INITIAL_BACKOFF_SECONDS * (2 ** min(self._consecutive - 1, 6)),
            MAX_BACKOFF_SECONDS,
        )


async def trading_loop(stop_event: asyncio.Event) -> None:
    tracker = LastCandleTracker()
    backoff = ErrorBackoff()

    while not stop_event.is_set():
        if mt5 is None:
            notify_systemd("WATCHDOG=1")
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=30)
            except TimeoutError:
                continue
            break

        had_error = False
        if EXECUTION.live_orders_enabled and not stop_event.is_set():
            try:
                await asyncio.to_thread(sync_closed_trade_outcomes)
            except Exception as exc:
                had_error = True
                reason = f"Broker close-history reconciliation failed; new entries paused: {exc}"
                logger.exception(reason)
                try:
                    _pause_entries_unless_halted(reason, "DEAL_HISTORY_RECONCILIATION")
                except OSError:
                    logger.critical("Could not persist reconciliation pause", exc_info=True)

        if not stop_event.is_set():
            results = await asyncio.gather(
                *(
                    evaluate_symbol(resolved_symbol(sym_cfg.name), tracker)
                    for sym_cfg in TRADING_SYMBOLS
                ),
                return_exceptions=True,
            )
            for sym_cfg, result in zip(TRADING_SYMBOLS, results):
                if isinstance(result, MT5ConnectionError):
                    had_error = True
                    logger.error("%s: connection error: %s", sym_cfg.name, result)
                    # Attempt self-healing for connection errors
                    self_healing_manager.diagnose_and_recover(result, {"symbol": sym_cfg.name})
                elif isinstance(result, Exception):
                    had_error = True
                    logger.exception("%s: unexpected error in loop", sym_cfg.name, exc_info=result)
                    # Attempt self-healing for general errors
                    self_healing_manager.diagnose_and_recover(result, {"symbol": sym_cfg.name})
                else:
                    backoff.record_success()

        try:
            await asyncio.to_thread(manage_trailing_stops)
            if EXECUTION.live_orders_enabled:
                await asyncio.to_thread(save_current_broker_snapshot)
            
            # Intelligent position management
            if ADVANCED_RISK.enable_portfolio_risk:
                portfolio_analysis = await asyncio.to_thread(portfolio_risk_manager.analyze_portfolio)
                if portfolio_analysis.overall_health.value in ["danger", "critical"]:
                    logger.warning("Portfolio health %s: %s", portfolio_analysis.overall_health.value, portfolio_analysis.risk_summary)
                    add_log("WARN", f"Portfolio health: {portfolio_analysis.overall_health.value} - {portfolio_analysis.risk_summary}")
                
                # Intelligent position analysis
                market_data = {
                    "market_regime": portfolio_analysis.overall_health.value,
                    "proximity_to_level": 0.5,  # Placeholder
                    "data_quality": 1.0
                }
                position_analyses = await asyncio.to_thread(position_manager.analyze_all_positions, market_data)
                for analysis in position_analyses:
                    if analysis.recommendation.value != "hold":
                        logger.info("Position %d %s: %s - %s", analysis.ticket, analysis.symbol, 
                                   analysis.recommendation.value, analysis.reasoning)
            
            # Adaptive optimization check (periodic)
            if ADAPTIVE.enable_adaptive_parameters:
                # Run optimization every 24 hours or after certain number of trades
                optimization_result = await asyncio.to_thread(adaptive_optimizer.run_optimization_cycle)
                if optimization_result.get("adjustments_made", 0) > 0:
                    logger.info("Adaptive optimization: %d adjustments made", optimization_result["adjustments_made"])
                    add_log("INFO", f"Adaptive optimization completed: {optimization_result['adjustments_made']} adjustments")
                    
        except MT5ConnectionError as e:
            logger.error("Position management failed: %s", e)
            # Attempt self-healing
            self_healing_manager.diagnose_and_recover(e, {"component": "position_management"})
            if EXECUTION.live_orders_enabled:
                try:
                    _pause_entries_unless_halted(f"Broker unavailable during management: {e}", "BROKER_DISCONNECT")
                except OSError:
                    logger.critical("Could not persist broker-disconnect pause", exc_info=True)
        except Exception:
            logger.exception("Unexpected error while managing positions")
            if EXECUTION.live_orders_enabled:
                try:
                    _pause_entries_unless_halted("Position management failed; entries paused pending recovery", "POSITION_MANAGEMENT_FAILURE")
                except OSError:
                    logger.critical("Could not persist position-management failure pause", exc_info=True)

        notify_systemd("WATCHDOG=1")

        # Periodic MT5 connection health check (every ~5 minutes)
        if not hasattr(trading_loop, "_last_connection_check"):
            trading_loop._last_connection_check = 0.0
        import time as time_mod
        if time_mod.monotonic() - trading_loop._last_connection_check > 300:
            trading_loop._last_connection_check = time_mod.monotonic()
            try:
                with mt5_operation_lock():
                    if mt5.terminal_info() is None:
                        logger.warning("MT5 terminal connection lost — attempting reconnect")
                        initialize_connection()
                        update(connected=True)
            except Exception:
                logger.debug("MT5 health check failed", exc_info=True)

        poll = STRATEGY.loop_poll_seconds
        if had_error:
            extra = backoff.record_failure()
            logger.warning("Loop errors — backing off an extra %.1fs.", extra)
            poll += extra

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=poll)
        except TimeoutError:
            pass  # normal — just means it's time to poll again


async def main() -> None:
    acquire_single_instance_lock()
    setup_logging()
    try:
        validate_ai_configuration()
        EXECUTION.validate()
        DEPLOYMENT.validate()
        RISK.validate()
        STRATEGY.validate()
        EA_BRIDGE.validate()
        audit_valid, audit_events, audit_error = verify_audit_log()
        if not audit_valid and EXECUTION.live_orders_enabled:
            raise ValueError(f"Audit journal integrity failure; live startup blocked: {audit_error}")
        logger.info("Audit journal integrity: valid=%s events=%d", audit_valid, audit_events)
        
        # Validate live trading requirements
        if EXECUTION.live_orders_enabled:
            CREDENTIALS.validate_live_trade_config()
            logger.info("Live trading mode enabled - credentials validated")
        else:
            logger.info("Paper trading mode - no live credentials required")
    except ValueError as exc:
        logger.critical("Initialization aborted: %s", exc)
        raise SystemExit(1) from exc
    logger.info(
        "Starting AI trading bot | mode=%s | model=%s | symbols=%s | risk/trade=%.2f%%",
        EXECUTION.mode,
        AI.model,
        [s.name for s in TRADING_SYMBOLS],
        RISK.risk_per_trade_pct,
    )

    start_dashboard_api()
    
    # Initialize MT5 connection
    try:
        delay = 5.0
        while True:
            try:
                initialize_connection()
                resolve_and_validate_symbols()
                update(connected=True)
                logger.info("MT5 connection established and symbols validated")
                break
            except MT5ConnectionError as e:
                if not EXECUTION.live_orders_enabled:
                    logger.warning("MT5 unavailable at startup (paper mode); will retry in loop: %s", e)
                    break
                reason = f"Waiting for MT5/broker before restart recovery: {e}"
                logger.error(reason)
                update(connected=False, recovery={"ready": False, "mode": "SAFE_MODE", "reason": reason})
                await asyncio.sleep(delay)
                delay = min(delay * 2, 60.0)
        terminal_ready = False
        if mt5 is not None:
            try:
                with mt5_operation_lock():
                    terminal_ready = mt5.terminal_info() is not None
            except Exception:
                logger.debug("MT5 terminal readiness probe failed", exc_info=True)
        if terminal_ready:
            recovery = await asyncio.to_thread(reconcile_after_restart)
            if not recovery["ready"]:
                reason = recovery.get("reason") or "Startup recovery checks did not pass"
                logger.error("Startup remains in SAFE_MODE: %s", reason)
                try:
                    _pause_entries_unless_halted(reason, "STARTUP_RECOVERY")
                except OSError:
                    logger.critical("Could not persist startup recovery pause", exc_info=True)
            else:
                logger.info("Restart reconciliation passed; operator re-arm is still required")
        notify_systemd("READY=1")
    except Exception as e:
        logger.exception("Startup recovery could not complete")
        if EXECUTION.live_orders_enabled:
            try:
                _pause_entries_unless_halted(f"Startup recovery failed: {e}", "STARTUP_RECOVERY")
            except OSError:
                logger.critical("Could not persist recovery failure pause", exc_info=True)
        notify_systemd("READY=1")

    stop_event = asyncio.Event()

    loop = asyncio.get_running_loop()
    for sig_name in ("SIGINT", "SIGTERM"):
        if hasattr(signal, sig_name):
            try:
                loop.add_signal_handler(getattr(signal, sig_name), stop_event.set)
            except NotImplementedError:
                # add_signal_handler isn't available on Windows for SIGTERM in
                # some Python versions — fall back to default handling there.
                pass

    try:
        await trading_loop(stop_event)
    finally:
        logger.info("Shutting down...")
        notify_systemd("STOPPING=1")
        update(connected=False)
        shutdown_connection()
        await ea_bridge_client.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Interrupted by user.")
