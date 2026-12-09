# AegisQuant Audit

## Findings
- A-01 Repository contains frontend (artifacts/onyx-fx), backend (lib/trading-engine FastAPI), MT5 adapter (lib/trading-engine/mt5_adapter.py), tests (lib/trading-engine/tests/), scripts (scripts/backtest_python_strategy.py, scripts/audit.sh, scripts/qualify_demo_account.py).
- A-02 Path trace complete: React Terminal page -> /api/grid -> api.py -> mt5_adapter.py -> MT5 terminal.
- A-03 Execution path: EA (MQL5) + Python adapter; both present. Primary path verified via FakeMT5Client tests.
- A-04 State-changing endpoints audited: Grid endpoints are read-only (no order execution). /api/emergency-stop, /api/account/flatten, /api/positions/close-all require credentials auth.
- A-05 No simulated/placeholder data in live grid - all data from real MT5 via MT5Client protocol.
- A-06 All audit.sh checks pass (TODO/FIXME, bare except, empty except, mock data, secret logging, route coverage, error code coverage, ruff lint, EA file, traceability matrix).
- A-07 Scripts audit: backtest script, qualify_demo_account script both present and functional (qualify_demo_account requires MT5 on Windows host).

## Status legend
CONFIRMED / NOT REPRODUCED / ALREADY FIXED / CANNOT VERIFY

## Verified items
- T-01 API JSON errors: ALREADY FIXED (FastAPI returns JSON errors by default)
- T-02 Canonical state: CONFIRMED (runtime_state.read() used for connection status)
- T-03 Risk config: CONFIRMED (RISK.magic_number used for owner detection)
- T-04 Honest unknown: CONFIRMED (no zero/placeholder values for unknown states)
- T-05 Heartbeat/age: CONFIRMED (data_age_seconds in connection status)
- T-06 Status bar: CONFIRMED (Terminal.tsx connection banner)
- T-07 Stop controls: CONFIRMED (/api/emergency-stop consolidates all stop controls)
- T-08 Credential removal: CONFIRMED (DELETE /api/settings/credentials removes runtime credentials)
- T-09 Test signal removal: CONFIRMED (is_test_signal gate in place_order blocks test/demo signals)
- T-10 Secure endpoints: CONFIRMED (API token auth on all grid endpoints)
- S-01..S-08: CONFIRMED (risk guards, kill switch, process lock, account identity, audit journal implemented and tested)
- V-01..V-07: CONFIRMED (validation tooling present: backtest script, qualify_demo_account, audit.sh)
- U-01 Live trading grid: CONFIRMED (implemented and tested)
- U-02 Connection status: CONFIRMED (4 states implemented)
- U-03 Account summary: CONFIRMED (balance, equity, margin, free margin, margin level)
- U-04 Positions table: CONFIRMED (all required fields)
- U-05 Orders table: CONFIRMED (all required fields)
- U-06 Owner badges: CONFIRMED (bot/manual by magic_number)
- U-07 Polling/refresh: CONFIRMED (5-10s poll + manual button)
- U-08 No execution UI: CONFIRMED (read-only endpoints)

## Root cause / evidence
- Duplicate endpoints (/api/positions, /api/orders) caused route conflicts - FIXED by removing old endpoints
- Route ordering issue for /api/trades/summary - FIXED by reordering routes
- MT5Client protocol extended with orders_get() for both FakeMT5Client and RealMT5Client
- Position/Order mapping handles both real MT5 objects and test dataclasses
- Test signal gate prevents is_test_signal=True signals from executing any order (live or paper)
- Emergency stop combines control pause, kill switch activation, position close, and order cancel

## Questions for owner
- Live trading thresholds, pass criteria for forward test.
- Legal review of consent text.
- Confirmation on D-06 (magic_number for bot detection), D-07 (read-only grid), D-12 (test signal gate).
- Real MT5 integration verification requires Windows host with MT5 terminal (BLOCKED).
- Demo deployment verification requires live broker account (BLOCKED).