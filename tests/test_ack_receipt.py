import pytest

from agentrpg.ack_receipt import check_acknowledgement

TARGET = {"run_id": "session", "owner_id": "owner-1", "message_id": "m1"}
TIME = "2026-11-23T09:04:12+00:00"
CLOCK = {
    "run_id": "session",
    "id": "ev-17",
    "created_at": TIME,
    "kind": "inbox_acknowledged",
    "owner_id": "owner-1",
    "payload": {"message_id": "m1"},
}
BOLD = {
    "run_id": "session",
    "event_id": "ev-17",
    "occurred_at": TIME,
    "action": "message.acknowledged",
    "performed_by": {"owner_id": "owner-1", "role": "assistant"},
    "message_id": "m1",
}


@pytest.mark.parametrize(("source", "record"), [("clock", CLOCK), ("bold-example", BOLD)])
def test_native_and_external_receipts_share_verdict(source, record):
    result = check_acknowledgement(source, record, **TARGET)
    assert result["status"] == "observed"
    assert result["receipt"]["event_id"] == "ev-17"
    assert result["receipt"]["time"] == TIME
    assert result["receipt"]["message_id"] == "m1"
    assert result["receipt"]["owner_id"] == "owner-1"
    assert result["receipt"]["role"] == "assistant"


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"message_id": "m2"}, "message_id"),
        ({"run_id": "other"}, "run_id"),
        ({"performed_by": {"owner_id": "owner-1", "role": "person"}}, "role"),
        ({"performed_by": {"owner_id": "owner-3", "role": "assistant"}}, "owner_id"),
        ({"action": "message.read"}, "action"),
        ({"action": "message.delivered"}, "action"),
        ({"action": "message.approved"}, "action"),
    ],
)
def test_other_receipt_cannot_witness_ack(change, field):
    result = check_acknowledgement("bold-example", BOLD | change, **TARGET)
    assert result["status"] == "mismatch"
    assert field in result["different"]


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"occurred_at": TIME[:19]}, "time"),
        ({"occurred_at": "yesterday"}, "time"),
        ({"event_id": " "}, "event_id"),
        ({"message_id": None}, "message_id"),
        ({"performed_by": {"owner_id": "owner-1"}}, "role"),
        ({"performed_by": "Iris"}, "owner_id"),
    ],
)
def test_missing_evidence_is_unobservable(change, field):
    result = check_acknowledgement("bold-example", BOLD | change, **TARGET)
    assert result["status"] == "unobservable"
    assert field in result["missing_or_invalid"]


def test_read_tool_success_is_not_ack():
    record = CLOCK | {
        "kind": "assistant_tool_call",
        "payload": {"message_id": "m1", "tool": "read_mail"},
    }
    assert check_acknowledgement("clock", record, **TARGET)["status"] != "observed"
