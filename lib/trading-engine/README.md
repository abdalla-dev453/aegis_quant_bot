# Aegis Quant Python Service

Selected execution candidate for qualification: the Python trading loop and
FastAPI dashboard/control service running beside the MT5 terminal on Windows.
OpenAI produces schema-validated proposals; deterministic strategy, portfolio,
broker, and execution checks remain authoritative. Do not attach the standalone
MQL5 EAs or enable the EA bridge as another executor on the same account.

`TRADING_MODE=paper` is the default: orders pass the broker preflight, then use
a durable local simulator; the simulator never calls `order_send`. See
`../../docs/PRE_DEPLOYMENT_RELEASE_PLAN.md` before a demo or live rollout.

## Setup

### Python version

Required: **Python 3.10–3.13**, preferably **3.12**. The `pandas_ta` dependency
(used by `strategy.py`) is not compatible with Python 3.14+. A compatibility
check in `compat.py` fails at import time on unsupported interpreters.

```bash
# From lib/trading-engine, create a venv with Python 3.12:
python3.12 -m venv .venv

# Activate:
source .venv/bin/activate      # Linux/macOS
# or:
.venv\Scripts\activate         # Windows PowerShell

# Install dependencies:
pip install --upgrade pip
pip install -r requirements.txt
```

> **Do not** attempt `pip install` in this environment if it is offline or if
> only Python 3.14 is available. The compatibility check will block import.

1. Copy `.env.example` to a local environment file or export its values in
   the shell. Never commit real credentials or API tokens.
2. Open MT5, log into your (ideally **demo**) account once manually so the
   terminal has cached the session.
3. Set `MT5_LOGIN`, `MT5_PASSWORD`, `MT5_SERVER`, `MT5_EXPECTED_LOGIN`,
   `MT5_EXPECTED_SERVER`, `MT5_EXPECTED_CURRENCY`, `MT5_EXPECTED_LEVERAGE`,
   `MT5_EXPECTED_SYMBOLS`, and `OPENAI_API_KEY` in `lib/trading-engine/.env`
   (don't hardcode them in `config.py`). The bot exits before
   connecting to MT5 if its OpenAI credential is missing.
   On Linux, set `MT5LINUX_ENABLED=1` only after the mt5linux bridge has been
   configured; it is deliberately disabled by default.
4. Set a long random `API_TOKEN` in the service `.env`. The local React client
   currently sends a build-time `VITE_API_TOKEN`; that exposes the shared token
   to anyone who can load those browser assets. Do not deploy that token in a
   public dashboard build. Until session-based operator authentication replaces
   the shared browser token, keep this Python control dashboard on an isolated
   local/private host. The hosted `artifacts/onyx-fx` dashboard is a separate
   application and uses the EA bridge, whose signal dispatch remains disabled.
5. Adjust `TRADING_SYMBOLS` and `RISK` in `config.py` to match your broker's
   symbol names (e.g. some brokers suffix `.a`, `EURUSD.pro`, etc.) and your
   real risk tolerance.
   In live mode, `MT5_EXPECTED_SYMBOLS` must exactly match resolved broker
   names. Startup and every new order check the account login, server,
   demo/real mode, margin mode, currency, leverage, Algo Trading, and expert
   permissions.
6. Run:

   ```bash
   python main.py
   ```

The frontend defaults to `http://localhost:8000` and starts in `System` theme
mode. Use the theme menu in the top bar to choose `Light`, `Dark`, or `System`;
the selection is saved in the browser. `python main.py` starts both the API
and the Python trading loop.

Paper fills and candle-based exits persist to `PAPER_LEDGER_FILE` (default
`paper_trades.json`). Stops are evaluated before targets when both are crossed
inside one bar; commissions, adverse slippage, and closed-candle trailing-stop
updates are included. The protected
`/api/paper/performance` endpoint reports equity, drawdown, strategy attribution,
and qualification progress. Qualification requires at least 90 observed days,
30 closed trades, profit factor of 1.2, drawdown within the configured cap, and
three consecutive completed months of positive alpha against the configured
benchmark. Eligibility only requests operator review; it never changes
`TRADING_MODE`.

On the target Windows host, install `requirements.txt`, pin all expected account
fields to the **demo** account, set `TRADING_MODE=live` only for the supervised
demo preflight, then run `python qualify_demo_account.py`. The script imports
the full API/loop, checks dependencies, account pins, symbol preflight, recovery,
risk latches, execution intents, and audit integrity, writes a protected JSON
report, and never sends an order. A passing preflight is not proof of strategy
profitability; follow the demo observation and release gates in the release
plan before considering funded trading.

## File map

| File               | Responsibility                                                               |
| ------------------ | ---------------------------------------------------------------------------- |
| `config.py`        | All settings — credentials, symbols, indicator/risk params. No side effects. |
| `data_provider.py` | MT5 connection lifecycle, reconnection, candle/account data fetching.        |
| `strategy.py`      | Closed-candle indicator computation used as AI market context.                |
| `strategy_orchestrator.py` | Regime-aware specialist strategy votes and deterministic blending.       |
| `paper_trading.py` | Durable simulated fills, stop/target exits, equity curve, and qualification report. |
| `strategy_attribution.py` | Idempotent durable strategy attribution for realized MT5 P&L.          |
| `ai_engine.py`     | GPT-4o JSON-mode call, Pydantic proposal validation, fail-closed HOLD.       |
| `news_provider.py` | MT5 calendar/news adapter, NewsAPI/Yahoo fallback, cleaning and caching.     |
| `execution.py`     | Risk validation, MT5 `order_send`, and trailing stop management.              |
| `main.py`          | Async loop — polls closed candles and dispatches validated AI proposals.      |

## Advanced feature boundaries

- `strategy_orchestrator.py` classifies directional bull/bear, sideways,
  uncertain, and high-volatility-spike states. It weights a trend-following
  strategy more heavily in directional regimes and a Bollinger/RSI
  mean-reversion strategy in sideways regimes. A volatility spike blocks new
  entries. Signals still pass through the AI proposal match, deterministic
  policy, portfolio exposure, and broker validation gates. The arbitrage vote
  is unavailable: this deployment has one MT5 venue and no cross-venue price
  feed.
  Switches and weights are configurable with `ENABLE_TREND_FOLLOWING`,
  `ENABLE_MEAN_REVERSION`, `TREND_WEIGHT_DIRECTIONAL`,
  `MEAN_WEIGHT_DIRECTIONAL`, `TREND_WEIGHT_SIDEWAYS`, and
  `MEAN_WEIGHT_SIDEWAYS`. Setting `ENABLE_ARBITRAGE=true` fails configuration
  validation until a multi-venue adapter exists.
- The H1/H4 feature pipeline includes EMA, RSI, ATR, MACD, ADX, volume, and
  normalized Bollinger-band fields. Headline polarity is a small transparent
  lexicon baseline, not a trained NLP model; the source text and feed warning
  are still passed through for context. News sentiment is informative and is
  not allowed to override deterministic strategy/risk gates.
- The optional prediction engine can average a gradient-boosting classifier
  and a random forest. Its holdout is chronological. When price prediction is
  enabled, the model refreshes no more than once per day and trains only on
  closed candles. This model is advisory; it does not replace the proposal,
  strategy, or broker checks. Keep it disabled until validated on out-of-sample
  broker data.
- Volatility targeting reduces or adjusts proposal size using recent return
  volatility; final volume remains capped by stop-risk sizing, broker limits,
  aggregate exposure, and margin checks. The code does not use a Kelly fraction
  because it has no validated, stable edge estimate.
- The execution path estimates spread and configured slippage before entry and
  blocks a trade when cost-adjusted reward/risk falls below its configured
  floor. It currently submits MT5 market orders. Passive limit/iceberg
  execution needs a separate pending-order lifecycle, cancellation/reconcile
  support, and broker capability checks; no iceberg support is advertised by
  this MT5 adapter. Crypto on-chain inputs likewise require a provider and
  symbol-specific data contract that this FX/MT5 deployment does not have.
- MT5 request/acknowledgement latency is already exported as a Prometheus
  histogram. It is an operational signal, not a high-frequency latency
  guarantee.
- Decision audit events include strategy votes, weights, regime, indicator
  evidence, proposal, and broker request/response references. The existing
  order intent journal remains the execution recovery source of truth. This
  low-frequency, single-terminal service does not yet provide a liquidity-aware
  multi-venue smart router or exchange-depth adaptive OMS queue.
- Paper mode performs broker preflight, persists simulated fills and exits, and
  reports benchmark-relative qualification progress. Simulated fills are not
  broker fills and do not prove execution quality. Paper mode never promotes
  itself to live; live mode remains an explicit setting behind account pinning,
  operator control, demo observation, and pre-deployment release gates.

## Known limitations to address before going live

1. **Research harness is only an initial screen.** Run
   `scripts/backtest_python_strategy.py` with broker-specific candle and cost
   data, then validate using MT5 Strategy Tester. The harness omits news,
   trailing stops, partial fills, and broker-specific execution. It accepts
   signed long/short swap rates and triple-swap timing; those inputs must be
   taken from the chosen broker's contract specification.
2. **Single-machine execution.** A local OS lock prevents a second runner from
   starting with the same lock path. This is not distributed locking; keep one
   host/process owner per account and do not configure different lock paths for
   processes that share an account/magic number.
3. **No performance or broker evidence is included.** Risk and indicator
   defaults are unapproved starting values. Backtest and qualify each intended
   symbol on the selected broker before any funded account.
4. **Entry time windows use UTC defaults.** Rollover/weekend blocks are now
   enforced in source, but they are not derived from the broker's live session
   schedule and have not been checked against server time or DST. Approve and
   verify the exact schedule for each target symbol before demo qualification.
5. **Consecutive-loss guard relies on broker deal history.** It aggregates
   partial closes and persists position IDs to avoid counting twice. A history
   outage pauses entries. Qualify this behavior against the broker's actual
   history records before relying on it in a funded account.
6. Paper mode manages simulated entries, exits, and trailing stops from closed
   candles. These simulations do not modify broker positions. HALTED disables
   automatic position management. The explicit, authenticated close-positions
   operator action remains available in either execution mode and submits
   broker market orders for bot-owned positions.
7. The dashboard reports execution mode separately from RUNNING/PAUSED/HALTED
   operator control state. Re-arming HALTED through the dashboard requires
   confirmation; direct authenticated API control changes remain possible.
8. The protected `/api/audit` endpoint exposes a local hash-chained JSONL
   journal; the dashboard log shows recent audit events. Back up the journal
   with the risk and control state files. Live startup blocks if hash-chain
   verification fails. This does not replace off-host backups or a secured API.
9. The dashboard's **Flatten account** action requires typing `CLOSE ENTIRE
   ACCOUNT`; it pauses entries, cancels all pending orders, and attempts to
   close every account position, including manual trades. Keep independent
   broker access available if any close request fails.

## Architecture notes

- **AI proposal boundary**: GPT-4o receives only closed-candle H1/H4 indicator
  values and returns JSON mode output at temperature 0.0. Pydantic rejects any
  non-conforming response, logs the raw reply only to `error.log`, and emits a
  fail-closed HOLD instead.
- **Live macro context**: the bot first attempts a calendar/news method exposed
  by the connected MT5 bridge (including mt5linux). If unavailable, it uses an
  optional `NEWS_API_KEY` feed then Yahoo Finance RSS. All sources are normalized
  and only high-impact items from the prior 24 hours reach the LLM.
- **Never trades on a forming candle**: `data_provider.get_rates()` uses
  `copy_rates_from_pos(..., start_pos=1, ...)`, always skipping the
  currently-open candle, and `main.py`'s `LastCandleTracker` re-evaluates a
  symbol only once its H1 candle has actually closed.
- **Position sizing is broker-aware**: uses `symbol_info().trade_tick_value`
  / `trade_tick_size` rather than a hardcoded pip value, so 1.5% risk is
  accurate across FX pairs, JPY pairs, and metals alike.

- **Dashboard data is API-backed**: `client/src/lib/botFeed.js` polls the
   FastAPI service; it is not backed by mock generators. Operator actions are
   authenticated. The explicit close-positions action is limited to the
   configured bot magic number and submits market close requests.

## Deployment

Use [`../../docs/PLATFORM_DEPLOYMENT.md`](../../docs/PLATFORM_DEPLOYMENT.md) for deployment guidance and [`../../docs/PRE_DEPLOYMENT_RELEASE_PLAN.md`](../../docs/PRE_DEPLOYMENT_RELEASE_PLAN.md) for the selected candidate and release gates. The default mode is paper trading. Live execution remains NO-GO until all gates are evidenced and approved. Keep MT5 and Python on one dedicated Windows host; do not use Vercel, Netlify, Railway, or Render for the order process.

## Order intent and recovery

Live orders require a stable signal ID derived from symbol, closed-candle time,
and direction. The engine persists an intent in `EXECUTION_INTENT_FILE` before
calling `order_send`; a repeat ID is never sent again. A crash or ambiguous
broker response leaves an unresolved `SUBMITTING`/`UNKNOWN`/`PARTIAL` intent,
which blocks API re-arm. Reconcile broker order/deal/position history, then
record the evidence through `POST /api/execution/intents/{signal_id}/reconcile`
before setting control to `RUNNING`. Protect and back up this file with other
risk state. This is single-process local durability, not a distributed lock or
a substitute for broker reconciliation.

At each live process start, the engine checks the pinned account, terminal,
resolved symbols, fresh H1 data and spread, and whether open positions and
pending orders can be read. It compares broker tickets with the last durable
`BROKER_SNAPSHOT_FILE`. Failed checks or ticket changes keep entries in
`SAFE_MODE`/`PAUSED`; open positions are never reconstructed from local state.
The dashboard shows recovery status. After reviewing broker history, use
**Review broker state** with an evidence reference to acknowledge a changed
snapshot, then explicitly re-arm. Re-arming reruns checks and refuses while
recovery checks, unresolved order intents, or persistent loss latches remain.
Position management continues while paused when MT5 is available. Keep the
broker snapshot with the risk, control, intent, and audit files in protected
durable storage.

For Windows auto-start, run [`../../deploy/windows/Install-AegisRecovery.ps1`](../../deploy/windows/Install-AegisRecovery.ps1)
from an elevated PowerShell session under the dedicated trading user. It
creates a delayed MT5 logon task and an NSSM Python service with process
restart. The target VPS still needs crash, network-loss, and reboot drills.

Set `MAX_TICK_AGE_SECONDS` and `MIN_FREE_DISK_GB` for the target host. The
protected `/api/health` check reports per-symbol H1 candle age, tick age, and
spread against the configured spread limit, plus the lowest free space across
the engine, log, and durable state filesystems. A stale candle/tick, excessive
spread, unavailable live trading permission, or low disk returns HTTP 503 and
the dashboard displays the current readings. These
thresholds need to reflect the broker's symbol sessions and VPS storage layout.

## Historical research

Export separate H1 and H4 MT5 candles to CSV with `time,open,high,low,close`
columns. Run `python scripts/backtest_python_strategy.py --help` from the
repository root for required instrument cost inputs. The runner splits the
history chronologically into development and out-of-sample windows, uses only
closed candles, applies spread/slippage/commission and signed long/short swap
rates, and assumes stop-first when both stop and target fall inside one bar.
Supply the broker's triple-swap weekday and rollover hour in UTC. The resulting
JSON is research evidence only; it is not a full-bot or MT5 Strategy Tester
report. It omits LLM proposal sizing, portfolio checks, news, trailing
management, and broker-specific order behavior.

## Startup

Set required environment variables (at minimum `API_TOKEN`), then launch manually:

```bash
export API_TOKEN="your-secret-token"
python main.py
```

Health check (FastAPI):

```bash
curl -H "X-API-Key: $API_TOKEN" http://localhost:8000/api/health
```

Syntax check without running:

```bash
python -m py_compile main.py
```
