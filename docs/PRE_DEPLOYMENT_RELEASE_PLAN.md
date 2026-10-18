# Aegis Quant: selected execution path and release evidence

## Decision

The sole qualification candidate is `lib/trading-engine`, running beside a
desktop MT5 terminal on a dedicated Windows VPS. It has a deterministic
closed-candle H1/H4 EMA and RSI gate, ATR-based stops, AI proposals that cannot
override the deterministic gate, broker-aware sizing, account identity pins,
portfolio/risk checks, local controls, and a paper mode. The AI service is not
an independent execution authority.

Keep all standalone MQL5 EAs detached during qualification. Keep cloud bridge
signal dispatch disabled (`503 signal_engine_unavailable`). Vercel/Netlify may
host the dashboard; Railway/Render may host the bridge API, but neither is the
MT5 order executor.

## Implemented in source

- Durable signal intent keyed by symbol, closed-candle time, and direction is
  written before live `order_send`; the same intent cannot be submitted twice.
- Unknown broker outcomes and partial fills pause the engine. The intent ID is
  copied into the broker order comment. A credential-protected reconciliation
  endpoint records the operator's broker-history reference, and API re-arm is
  blocked while any intent is unresolved.
- Daily, weekly, peak, trade-count, aggregate-risk, per-symbol exposure, spread, stop-distance,
  reward/risk, margin, account identity, and emergency kill controls are
  implemented in the Python engine. Persistent risk/control files must be
  secured, backed up, and recovered only after broker reconciliation.
- Consecutive-loss protection now consumes managed position close deals from
  MT5 history, aggregates partial closes by stable position identifier, and
  persists processed IDs with the loss counter. A broker history sync failure
  pauses entries. Reconciliation behavior still needs demo qualification.
- Python entry evaluation now enforces the configured UTC rollover and weekend
  no-entry windows. The order request uses the configured deviation value
  without silently widening it; broker freeze distance is no longer treated as
  an entry spread limit. These source changes still require qualification on
  the chosen broker. The UTC windows are generic defaults, not verified broker
  session hours or a substitute for a signed session policy.
- The Python runner acquires a local OS process lock before starting services
  or connecting to MT5. This prevents duplicate starts that use the same lock
  path on one host; it does not coordinate other hosts or different lock paths.
- Live mode now requires pinned account currency, leverage, and exact resolved
  symbol names in addition to login, server, account mode, and margin mode.
  Terminal Algo Trading, account trading, and expert permissions are checked at
  startup and again before new orders. A durable hash-chained JSONL audit journal records
  decisions, control changes, broker requests/responses, and close outcomes;
  the protected dashboard logs and `/api/audit` expose recent records.
- An explicit account-flatten action pauses entries, cancels all pending orders,
  and requests closes for all account positions. It requires the typed phrase
  `CLOSE ENTIRE ACCOUNT` and reports individual failures; broker/VPS availability
  still determines whether those requests can complete.
- `scripts/backtest_python_strategy.py` provides a chronological train/OOS
  research run using explicit spread, slippage, commission, signed long/short
  swaps, triple-swap day, rollover hour, tick value, and volume metadata. It
  assumes stop-first when stop and target are both touched in one candle and
  does not model AI proposals, news, portfolio risk, or trailing-stop behavior.
- Dashboard/API and bridge deployability are described in
  [`PLATFORM_DEPLOYMENT.md`](PLATFORM_DEPLOYMENT.md).
- Windows recovery setup now has a script for delayed MT5 logon and NSSM
  Python process restart. Startup reconciles broker position/order tickets,
  account, symbol, quote freshness, and spread before an operator can re-arm.
  Target-host crash, reboot, disconnect, and order-rejection drills remain
  required evidence.

## Required evidence still outstanding

Source implementation is not equivalent to deployment proof. The release is
**NO-GO for funded/live trading** until all of these are complete:

1. **Freeze a broker profile:** owner-approved account login/server/mode,
   symbols, sessions, risk limits, currency loss caps, position response,
   news policy, and operator/re-arm authority. Numeric defaults are not owner
   approval.
2. **Build and test the Windows runtime:** install on the target Windows MT5
   host, pin the exact source/config hash, exercise startup/restart, account
   mismatch, stale quotes, news outage, rejected/partial/ambiguous sends,
   residual orders, emergency kill, and reconciliation. Verify broker-server
   time/DST boundaries against the UTC loss reset and no-entry windows. Verify
   process-lock behavior, single process ownership, and that no EA is attached.
3. **Generate historical evidence:** use broker-specific H1/H4 data and
   execution costs with the research runner, then validate findings in MT5
   Strategy Tester. Keep development and untouched out-of-sample periods
   separate; include sensitivity/Monte Carlo and the raw-data/report hashes.
   No dataset or performance report is included in this repository today.
4. **Complete a supervised demo week:** one target broker/account configuration,
   final code and settings. Reconcile every order, deal, position, modification,
   and close to broker history; save sanitized terminal/API logs and reports.
5. **Close operational security:** restrict the API to loopback/private network
   behind authenticated TLS, remove shared-token exposure from browser builds,
   secure and back up local state, and rehearse alerting, rollback, restart,
   credential rotation, and operator emergency procedures.
6. **Separate live authorization:** only the account owner can approve a capped
   pilot by signing the exact account, symbols, source/config hashes, capital
   and monetary loss caps, dates, and responsible operator after all prior
   evidence has passed.

## Backtest invocation

From the repository root, provide broker-exported CSVs and exact contract-cost
metadata. Example (replace every value with the target broker's specifications):

```bash
python3 scripts/backtest_python_strategy.py \
  --broker "Example Broker / Demo-Server" --symbol EURUSD.a \
  --account-mode hedging --account-currency USD --leverage 100 \
  --h1 /secure/data/EURUSD_H1.csv \
  --h4 /secure/data/EURUSD_H4.csv \
  --point 0.00001 --tick-size 0.00001 --tick-value 1.0 \
  --spread-points 12 --slippage-points 2 --commission-per-lot 3.5 \
  --swap-long-per-lot-per-day -2.1 --swap-short-per-lot-per-day 0.4 \
  --triple-swap-weekday 2 --rollover-hour-utc 21 \
  --output /secure/reports/EURUSD_backtest.json
```

All example cost and rollover values are placeholders, not recommendations.
Swap inputs are signed account-currency amounts per lot per rollover day;
confirm the broker's buy/sell rates, triple-swap weekday, and UTC rollover
conversion for the account. Retain the source CSV hashes and exact command with
the generated report. The harness is an initial screening tool, not a
substitute for Strategy Tester or demo evidence.
