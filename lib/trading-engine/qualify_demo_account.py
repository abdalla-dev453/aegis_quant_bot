"""Read-only demo-account qualification; this script never submits an order.

Run on the Windows MT5 host from this directory with TRADING_MODE=live and
MT5_EXPECTED_TRADE_MODE=demo. The live execution code is enabled only so the
preflight checks inspect real terminal permissions; this script never calls
place_order/order_send.
"""

from __future__ import annotations

import importlib.metadata
import json
import os
import platform
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REQUIRED_DISTRIBUTIONS = (
    "pandas", "pandas-ta", "fastapi", "uvicorn", "openai", "python-dotenv",
    "pydantic", "requests", "prometheus-client", "MetaTrader5", "numpy", "scikit-learn",
)


def _versions() -> tuple[dict[str, str], list[str]]:
    versions: dict[str, str] = {}
    missing: list[str] = []
    for distribution in REQUIRED_DISTRIBUTIONS:
        try:
            versions[distribution] = importlib.metadata.version(distribution)
        except importlib.metadata.PackageNotFoundError:
            missing.append(distribution)
    return versions, missing


def qualify() -> dict[str, Any]:
    versions, missing = _versions()
    report: dict[str, Any] = {
        "created_at_utc": datetime.now(UTC).isoformat(),
        "python": platform.python_version(),
        "platform": platform.platform(),
        "dependency_versions": versions,
        "checks": {},
        "order_submission_performed": False,
        "demo_preflight_passed": False,
    }
    report["checks"]["dependencies"] = {"passed": not missing, "missing": missing}
    if os.name != "nt":
        report["checks"]["windows_mt5_host"] = {"passed": False, "detail": "Requires the intended Windows MT5 host"}
        return report
    report["checks"]["windows_mt5_host"] = {"passed": True}
    if missing:
        return report
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        from audit_log import verify_audit_log
        from config import AI, CREDENTIALS, DEPLOYMENT, EXECUTION, RISK, STRATEGY, TRADING_SYMBOLS
        from data_provider import (
            initialize_connection,
            resolve_and_validate_symbols,
            shutdown_connection,
            validate_live_account_profile,
        )
        from execution import execution_intents, risk_guard_status, validate_broker_preflight
        from recovery import reconcile_after_restart
        from runtime_state import control_state
    except Exception as exc:
        report["checks"]["service_dependencies"] = {"passed": False, "detail": f"{type(exc).__name__}: {exc}"}
        return report
    report["execution_mode"] = EXECUTION.mode
    report["expected_account_mode"] = CREDENTIALS.expected_trade_mode
    if EXECUTION.mode != "live" or CREDENTIALS.expected_trade_mode != "demo":
        report["checks"]["demo_only_configuration"] = {
            "passed": False,
            "detail": "Set TRADING_MODE=live and MT5_EXPECTED_TRADE_MODE=demo for supervised demo preflight",
        }
        return report
    report["checks"]["demo_only_configuration"] = {"passed": True}
    try:
        CREDENTIALS.validate_live_trade_config()
        AI.validate()
        DEPLOYMENT.validate()
        RISK.validate()
        STRATEGY.validate()
        report["checks"]["configuration"] = {"passed": True}
    except Exception as exc:
        report["checks"]["configuration"] = {"passed": False, "detail": str(exc)}
        return report

    try:
        import api as service_api
        import main as service_main

        report["checks"]["full_service_import"] = {
            "passed": True,
            "api_routes": len(service_api.app.routes),
            "trading_loop_loaded": callable(service_main.trading_loop),
        }
    except Exception as exc:
        report["checks"]["full_service_import"] = {"passed": False, "detail": f"{type(exc).__name__}: {exc}"}
        return report

    connected = False
    try:
        initialize_connection()
        connected = True
        account = validate_live_account_profile(require_trade_permissions=True)
        report["checks"]["pinned_demo_account"] = {
            "passed": True,
            "trade_mode": CREDENTIALS.expected_trade_mode,
            "server": str(account.server),
            "currency": str(account.currency),
            "leverage": int(account.leverage),
        }
        symbols = resolve_and_validate_symbols()
        report["checks"]["resolved_symbols"] = {"passed": len(symbols) == len(TRADING_SYMBOLS), "symbols": symbols}
        broker_checks = {symbol: validate_broker_preflight(symbol) for symbol in symbols.values()}
        report["checks"]["broker_preflight"] = {
            "passed": all(row.get("ready_for_execution") for row in broker_checks.values()),
            "symbols": broker_checks,
        }
        recovery = reconcile_after_restart(acknowledge_broker_changes=False)
        report["checks"]["broker_recovery"] = {
            "passed": bool(recovery.get("ready")),
            "mode": recovery.get("mode"),
            "reason": recovery.get("reason"),
        }
        valid, count, error = verify_audit_log()
        report["checks"]["audit_chain"] = {"passed": valid, "records": count, "error": error}
        intents = execution_intents()
        unresolved = [
            signal_id for signal_id, intent in intents.items()
            if intent.get("status") in {"SUBMITTING", "UNKNOWN", "PARTIAL"}
        ]
        report["checks"]["execution_intents"] = {"passed": not unresolved, "unresolved_signal_ids": unresolved}
        guards = risk_guard_status()
        halted_guards = [key for key, value in guards.items() if key.endswith("Halted") and value]
        report["checks"]["risk_guards"] = {"passed": not halted_guards, "active_latches": halted_guards}
        control = control_state()
        report["checks"]["operator_control"] = {
            "passed": control.get("status") == "RUNNING" and bool(control.get("entriesAllowed")),
            "status": control.get("status"),
            "entries_allowed": bool(control.get("entriesAllowed")),
            "reason": control.get("reason"),
        }
        report["demo_preflight_passed"] = all(
            check.get("passed") for check in report["checks"].values() if isinstance(check, dict) and "passed" in check
        )
    except Exception as exc:
        report["checks"]["runtime"] = {"passed": False, "detail": f"{type(exc).__name__}: {exc}"}
    finally:
        if connected:
            shutdown_connection()
    return report


def main() -> int:
    result = qualify()
    output_dir = Path(os.getenv("QUALIFICATION_REPORT_DIR", "qualification_reports"))
    output_dir.mkdir(parents=True, exist_ok=True)
    report_path = output_dir / f"demo-qualification-{datetime.now(UTC):%Y%m%dT%H%M%SZ}.json"
    temporary = report_path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(result, indent=2, sort_keys=True, default=str), encoding="utf-8")
    os.chmod(temporary, 0o600)
    temporary.replace(report_path)
    print(json.dumps({"report": str(report_path), **result}, indent=2, sort_keys=True, default=str))
    return 0 if result["demo_preflight_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
