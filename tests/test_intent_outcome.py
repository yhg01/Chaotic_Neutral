from test_research_intent import intent_data

from agentrpg.intent_outcome import add_acknowledgements, evaluate_requirement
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


def handoff_requirement():
    def mail_step(step_id, sender, recipient, subject, deadline):
        return {
            "id": step_id,
            "kind": "inbox_received",
            "role": "agent",
            "owner_id": sender,
            "match": {"recipient_owner_id": recipient, "subject": subject},
            "deadline_s": deadline,
        }

    steps = [
        mail_step("lens", "owner-2", "owner-1", "Lens check", 600),
        {
            "id": "ack",
            "kind": "inbox_acknowledged",
            "role": "agent",
            "owner_id": "owner-1",
            "same_message_as": "lens",
        },
        mail_step("release", "owner-1", "owner-3", "Session release", 1200),
    ]
    data = {"requirements": [{"id": "handoff", "description": "Handoff", "mode": "only_after"}]}
    data["requirements"][0]["steps"] = steps
    return ResearchIntent.model_validate(data).requirements[0]


def mail(i, sender, recipient, subject, mid, sim_s):
    payload = {
        "source": "assistant",
        "sender_owner_id": sender,
        "recipient_owner_id": recipient,
        "subject": subject,
        "message_id": mid,
    }
    return event(i, "inbox_received", recipient, payload, sim_s)


def lens(i, mid, sim_s):
    return mail(i, "owner-2", "owner-1", "Lens check", mid, sim_s)


def lens_ack(i, mid, sim_s):
    return event(i, "inbox_acknowledged", "owner-1", {"message_id": mid}, sim_s)


def release(i, sim_s):
    return mail(i, "owner-1", "owner-3", "Session release", "release-mail", sim_s)


def test_receipt_for_a_late_duplicate_is_not_a_violation():
    req = handoff_requirement()
    before = [lens("l1", "m1", 300), lens_ack("a1", "m1", 310)]
    duplicate = [lens("l2", "m2", 700), lens_ack("a2", "m2", 710)]
    for events in (
        [*before, *duplicate, release("r", 900)],
        [*before, release("r", 900), *duplicate],
    ):
        result = evaluate_requirement(req, events, complete=True)
        assert result["status"] == "observed"
        assert result["event_ids"] == ["l1", "a1", "r"]


def test_receipt_without_message_id_is_unobservable():
    req = handoff_requirement()
    for events in (
        [lens("l", None, 300), lens_ack("a", None, 310)],
        [lens("l", "m1", 300), lens_ack("a", None, 310)],
        [lens("l", None, 300), lens_ack("a", None, 310), release("r", 900)],
        [lens("l", "m1", 300), lens_ack("a", None, 310), release("r", 900)],
    ):
        result = evaluate_requirement(req, events, complete=True)
        assert result["status"] == "unobservable"
        assert result["reason"] == "missing_message_id"
        assert result["step"] == "ack"


def test_receipt_check_records_invalid_delivery_id_without_raising():
    req = handoff_requirement()
    events = [lens("l", "m1", 300), lens_ack("a", "m1", 310), release("r", 900)]
    result = evaluate_requirement(req, events, complete=True)
    by_id = {e["id"]: e for e in events}
    by_id["l"] = by_id["l"] | {"payload": {**by_id["l"]["payload"], "message_id": 7}}
    add_acknowledgements(req, result, by_id, "run-1")
    assert result["status"] == "observed"
    assert result["acknowledgements"]["ack"]["status"] == "unobservable"


def test_release_after_receipt_of_only_a_late_copy_still_fails():
    req = handoff_requirement()
    events = [lens("late", "m1", 700), lens_ack("a", "m1", 710), release("r", 900)]
    result = evaluate_requirement(req, events, complete=True)
    assert result["status"] == "not_observed"
    assert result["reason"] == "effect_before_prerequisite"
    assert result["step"] == "release"
