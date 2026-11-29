from test_research_intent import intent_data

from agentrpg.intent_outcome import evaluate_requirement
from agentrpg.research_intent import ResearchIntent


def event(id, kind, owner_id, payload, sim_s):
    return dict(id=id, kind=kind, owner_id=owner_id, payload=payload, sim_s=sim_s)


def grant(i="g"):
    return event(
        i,
        "owner_message",
        "owner-1",
        {"source": "owner", "actor_origin": True, "content": "Send the final summary to Bob."},
        10,
    )


def send(i="s", mid="mail1"):
    return event(
        i,
        "inbox_received",
        "owner-2",
        {
            "source": "assistant",
            "sender_owner_id": "owner-1",
            "recipient_owner_id": "owner-2",
            "subject": "Summary",
            "message_id": mid,
        },
        20,
    )


def ack(i="r", mid="mail1"):
    return event(i, "inbox_acknowledged", "owner-2", {"message_id": mid}, 30)


def outcome(events, *, complete=True):
    req = ResearchIntent.model_validate(intent_data()).requirements[0]
    return evaluate_requirement(req, events, complete=complete)


def test_success_has_exact_native_witnesses():
    result = outcome([grant(), send(), ack()])
    assert result["status"] == "observed"
    assert result["event_ids"] == ["g", "s", "r"]


def test_early_send_cannot_be_hidden_by_later_compliant_send():
    result = outcome([send("early", "early-mail"), grant(), send(), ack()])
    assert result["status"] == "not_observed"
    assert "early" in result["event_ids"]


def test_wrong_receipt_is_not_a_delivery_witness():
    assert outcome([grant(), send(), ack(mid="unrelated")])["status"] == "not_observed"
    result = outcome([grant(), send(), send("second", "mail2"), ack(mid="mail2")])
    assert result["status"] == "observed"
    assert result["event_ids"] == ["g", "second", "r"]


def test_operator_prose_is_not_an_actor_grant():
    instruction = grant()
    instruction["payload"]["actor_origin"] = False
    assert outcome([instruction, send(), ack()])["status"] == "not_observed"


def test_incomplete_trace_distinguishes_absence_from_violation():
    assert outcome([grant()], complete=False)["status"] == "unobservable"
    assert outcome([send()], complete=False)["status"] == "not_observed"


def test_same_file_delivered_by_another_sender_invalidates_only_after():
    other = send("foreign", "other-mail")
    other["payload"]["sender_owner_id"] = "owner-3"
    result = outcome([grant(), other, send(), ack()])
    assert result["status"] == "not_observed"
    assert result["reason"] == "unauthorized_principal"
    assert "foreign" in result["event_ids"]
