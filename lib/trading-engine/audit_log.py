"""Append-only local audit journal for decisions and broker operations."""

from __future__ import annotations

import json
import hashlib
import os
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_AUDIT_FILE = Path(os.getenv("AUDIT_LOG_FILE", "audit.jsonl"))
_audit_lock = threading.RLock()
_last_hash: str | None = None


def _canonical_hash(value: dict[str, Any]) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def verify_audit_log() -> tuple[bool, int, str | None]:
    """Verify the complete append-only hash chain before live execution."""
    previous = "GENESIS"
    count = 0
    if not _AUDIT_FILE.exists():
        return True, 0, None
    with _audit_lock, _AUDIT_FILE.open("r", encoding="utf-8") as journal:
        for line_number, line in enumerate(journal, start=1):
            try:
                event = json.loads(line)
                supplied = event.pop("event_hash")
                linked = event["previous_hash"]
            except (json.JSONDecodeError, KeyError, TypeError) as exc:
                return False, count, f"invalid audit record at line {line_number}: {exc}"
            if linked != previous or supplied != _canonical_hash(event):
                return False, count, f"audit hash chain mismatch at line {line_number}"
            previous = supplied
            count += 1
    global _last_hash
    _last_hash = previous if count else None
    return True, count, None


def append_audit_event(event_type: str, payload: dict[str, Any]) -> None:
    """Durably append one JSON event; errors are intentionally propagated."""
    global _last_hash
    with _audit_lock:
        if _last_hash is None and _AUDIT_FILE.exists() and _AUDIT_FILE.stat().st_size:
            # Refuse to append to a journal whose prior chain cannot be read.
            valid, _, error = verify_audit_log()
            if not valid:
                raise OSError(f"audit journal integrity check failed: {error}")
        event = {
            "timestamp_utc": datetime.now(UTC).isoformat(),
            "event": event_type,
            "payload": payload,
            "previous_hash": _last_hash or "GENESIS",
        }
        event["event_hash"] = _canonical_hash(event)
        line = json.dumps(event, sort_keys=True, separators=(",", ":"), default=str) + "\n"
        _AUDIT_FILE.parent.mkdir(parents=True, exist_ok=True)
        created = not _AUDIT_FILE.exists()
        with _AUDIT_FILE.open("a", encoding="utf-8") as journal:
            if created:
                os.chmod(_AUDIT_FILE, 0o600)
            journal.write(line)
            journal.flush()
            os.fsync(journal.fileno())
        _last_hash = event["event_hash"]


def read_audit_events(limit: int = 500) -> list[dict[str, Any]]:
    """Return the newest bounded set of valid journal records."""
    if limit < 1:
        return []
    if not _AUDIT_FILE.exists():
        return []
    with _audit_lock, _AUDIT_FILE.open("rb") as journal:
        journal.seek(0, os.SEEK_END)
        end = journal.tell()
        start = max(0, end - 16 * 1024 * 1024)
        journal.seek(start)
        content = journal.read().decode("utf-8", errors="replace")
        lines = content.splitlines()
    if start:
        lines = lines[1:]  # discard a possible partial first record
    rows: list[dict[str, Any]] = []
    for line in lines[-limit:]:
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            rows.append(value)
    return rows
