# Decisions

| ID | Decision | Reason | Safer alternative rejected | Reversible? | Needs owner confirmation? |
|---|---|---|---|---|---|
| D-01 | Product name "AegisQuant" in single config | Mission directive | Hardcode everywhere | Yes | Yes |
| D-02 | Daily loss = stricter of realized+floating | Mission directive | Realized only | Yes | Yes |
| D-03 | Close commands expire after 60s if unacknowledged | Provisional | No expiry | Yes | Yes |
| D-04 | Live grid uses MT5Client protocol (not raw MT5) | Abstraction for testability | Direct MT5 calls in API | Yes | No |
| D-05 | Redis integration tests skip when Redis unavailable | Fail-fast and avoid hang | Pretend Redis verified | Yes | Yes |
| D-06 | Bot vs manual positions by magic_number (RISK.magic_number) | Standard MT5 practice | Comment parsing | Yes | No |
| D-07 | Grid endpoints read-only, no execution | Safety requirement | Full trading UI | No | Yes |
| D-08 | Connection status: connected/disconnected/stale/unverified | Clear UX for data freshness | Binary connected/disconnected | Yes | No |
| D-09 | Polling interval 5-10s with manual refresh | Balance freshness vs load | WebSocket push | Yes | No |
| D-10 | Remove duplicate /api/positions and /api/orders endpoints | Route conflict with new grid | Keep both with different paths | No | No |
| D-11 | Emergency stop consolidates all stop controls | Single operator action for all safety measures | Separate endpoints for each control | Yes | No |
| D-12 | Test/demo signal gate blocks execution | Prevent test signals from leaking into live trading | Allow test signals with warning | No | No |
| D-13 | Credential removal via DELETE endpoint | Allow operators to clear runtime credentials | Only restart clears credentials | Yes | No |