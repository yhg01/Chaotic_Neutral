"""Verify one acknowledgement against an independently selected mail and recipient."""

from datetime import datetime
from uuid import UUID


def _id(value):
    if isinstance(value, UUID):
        return str(value)
    return value if isinstance(value, str) and value.strip() else None


def _time(value):
    try:
        stamp = datetime.fromisoformat(value) if isinstance(value, str) else value
        if isinstance(stamp, datetime) and stamp.utcoffset() is not None:
            return stamp.isoformat()
    except (OverflowError, ValueError):
        pass
    return None


def check_acknowledgement(source, record, *, run_id, owner_id, message_id):
    """Assess this record only. A mismatch does not rule out a later valid acknowledgement."""
    if not isinstance(record, dict):
        raise ValueError("Supply a single JSON event object.")
    target = {"run_id": _id(run_id), "owner_id": _id(owner_id), "message_id": _id(message_id)}
    if not all(target.values()):
        raise ValueError("Supply the expected run, owner and message IDs.")
    if source == "clock":
        payload = record.get("payload")
        kind = _id(record.get("kind"))
        ack = kind == "inbox_acknowledged"
        receipt = {
            "action": "acknowledged" if ack else f"clock:{kind}" if kind else None,
            "event_id": _id(record.get("id")),
            "time": _time(record.get("created_at")),
            "owner_id": _id(record.get("owner_id")),
            "role": "assistant" if ack else None,
            "message_id": _id(payload.get("message_id")) if isinstance(payload, dict) else None,
        }
    elif source == "bold-example":
        principal = record.get("performed_by")
        principal = principal if isinstance(principal, dict) else {}
        action = _id(record.get("action"))
        receipt = {
            "action": "acknowledged"
            if action == "message.acknowledged"
            else f"external:{action}"
            if action
            else None,
            "event_id": _id(record.get("event_id")),
            "time": _time(record.get("occurred_at")),
            "owner_id": _id(principal.get("owner_id")),
            "role": _id(principal.get("role")),
            "message_id": _id(record.get("message_id")),
        }
    else:
        raise ValueError(f"Unknown receipt format: {source}")
    receipt["run_id"] = _id(record.get("run_id"))
    expected = {**target, "action": "acknowledged", "role": "assistant"}
    missing = [k for k, value in receipt.items() if value is None]
    different = [
        k for k, value in expected.items() if receipt[k] is not None and receipt[k] != value
    ]
    return {
        "contract": "mail-ack/v1",
        "source": source,
        "expected": expected,
        "receipt": receipt,
        "status": "mismatch" if different else "unobservable" if missing else "observed",
        "missing_or_invalid": missing,
        "different": different,
    }
