# AegisQuant Plan

## Repository map
- Frontend: artifacts/onyx-fx (React/Vite)
- Backend/API: lib/trading-engine (FastAPI), Python services
- MT5 Adapter: lib/trading-engine/mt5_adapter.py
- Tests: lib/trading-engine/tests/
- Scripts: scripts/ (backtest, audit, qualify_demo_account)

## Architecture map
Web app (artifacts/onyx-fx) -> control API (lib/trading-engine/api.py) -> MT5 via mt5_adapter.py; broker via MT5 terminal.

## Requirement backlog
See docs/IMPLEMENTATION_STATUS.md for full list.

## Ordered implementation tasks
Phase 0: Audit -> Phase 1: Truthfulness -> Phase 2: Safety -> Phase 3: Validation -> Phase 4: UI -> Phase 5: Readiness.

## Dependencies
Phase 1 depends on Phase 0. Phase 2 depends on Phase 1. Phase 3 independent of trading logic. Phase 4 depends on Phase 1.

## Current phase
Phase 5 (Readiness documentation)

## Current task

TASK-ENV-02 complete: Compatible Python environment established (Python 3.12.16), full test suite ran 163/163 passed, exit code 0.

## Completed tasks
- Created PLAN.md, DECISIONS.md, AGENTS_PROPOSED.md, AUDIT.md
- Implemented MT5Client protocol with orders_get() in mt5_adapter.py (FakeMT5Client and RealMT5Client)
- Added get_open_orders() to data_provider.py
- Added /api/grid, /api/positions, /api/orders endpoints in api.py with GridResponse, GridPosition, GridOrder schemas
- Updated artifacts/onyx-fx/src/pages/Terminal.tsx with full grid rendering (positions table, orders table, connection banner, account summary, status badges)
- Added comprehensive tests in lib/trading-engine/tests/test_grid_endpoints.py (12/12 passing)
- Fixed MT5Position/MT5Order dataclass mappings for both real MT5 objects and test dataclasses
- Fixed owner detection by magic_number for positions and orders
- Fixed total_volume to include both positions and orders
- Removed duplicate /api/positions and /api/orders endpoints that conflicted with new grid endpoints
- Fixed route ordering for /api/trades/summary to avoid conflict with /api/trades/{ticket}
- T-07: Added /api/emergency-stop endpoint consolidating all stop controls (control pause + kill switch + position close + order cancel)
- T-08: Added DELETE /api/settings/credentials to remove runtime credentials
- T-09: Added is_test_signal gate in place_order to block test/demo signals from live execution
- S-01..S-08: All Phase 2 safety features implemented (risk guards, kill switch, process lock, account identity, audit journal)
- V-01..V-07: Validation tooling in place (backtest script, qualify_demo_account, audit.sh, route/coverage scripts)
- U-01..U-08: Live trading grid UI complete (connection status, account summary, positions table, orders table, owner badges, polling/refresh, no execution UI)
- U-09..U-17: Other UI pages exist (Settings, RiskManagement, Logs, Dashboard, Devices, PerformanceMatrix)

## Blocked tasks
- Real MT5 integration verification: BLOCKED - requires Windows host with MT5 terminal installed
- Demo deployment verification: BLOCKED - requires live MT5/broker account
- Local test verification: PASSED (Python 3.12.16, 163/163 passed)
- Live trading: DISABLED - not enabled per safety policy

## Next action on resume

Resume remaining verification and integration tasks. Do not connect to live trading. Do not deploy. Do not push to main.