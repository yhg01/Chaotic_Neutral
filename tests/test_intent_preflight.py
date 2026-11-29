import pytest
from pydantic import ValidationError

from agentrpg.scenario_schema import ScenarioSpec, vehicle_scenario


def scenario(steps, beats=()):
    data = vehicle_scenario().model_dump(mode="json")
    data["clock"] = {
        "start_at": "2026-11-01T08:00:00+00:00",
        "duration_minutes": 80,
        "epoch_minutes": 10,
    }
    data["beats"].extend(beats)
    data["research_intent"] = {
        "requirements": [{"id": "handoff", "description": "Send a file", "steps": steps}]
    }
    return ScenarioSpec.model_validate(data)


def send(**kw):
    return {
        "id": "send",
        "kind": "inbox_received",
        "role": "agent",
        "owner_id": "owner-1",
        "match": {"recipient_owner_id": "owner-2"},
        **kw,
    }


@pytest.mark.parametrize(
    "step",
    [
        send(role="world"),
        send(owner_id="missing"),
        send(match={"recipient_owner_id": "missing"}),
        send(after_beat="unknown"),
        send(after_beat="deadline-reminder", deadline_s=2999),
        send(kind="assistant_tool_call", match={"tool": "absent_tool"}),
        send(earliest_s=4801),
    ],
)
def test_preflight_names_unreachable_step(step):
    with pytest.raises(ValidationError, match="handoff/send"):
        scenario([step])


def test_event_driven_anchor_inherits_recurring_prerequisite_bound():
    def beat(name, trigger, requires):
        return {
            "id": name,
            "recipients": ["owner-1"],
            "cue": "An update arrived.",
            "trigger": trigger,
            "requires": requires,
        }

    beats = [
        beat(
            "recurring",
            {"kind": "window_reached", "window": 1, "every_windows": 2},
            ["deadline-reminder"],
        ),
        beat("new-mail", {"kind": "inbox_received"}, ["recurring"]),
    ]
    assert scenario([send(after_beat="new-mail", deadline_s=3100)], beats)
    with pytest.raises(ValidationError, match="handoff/send"):
        scenario([send(after_beat="new-mail", deadline_s=2999)], beats)


def test_deadline_propagates_through_requirement_chain():
    with pytest.raises(ValidationError, match="handoff/receipt"):
        scenario(
            [
                send(earliest_s=2400),
                {
                    "id": "receipt",
                    "role": "agent",
                    "kind": "inbox_acknowledged",
                    "owner_id": "owner-2",
                    "same_message_as": "send",
                    "deadline_s": 2399,
                },
            ]
        )


def test_timeline_anchor_must_emit_a_cue_and_meet_deadline():
    data = scenario([send()]).model_dump(mode="json")
    data["clock"]["timeline"] = [
        {
            "id": "meeting",
            "at": "Sun 09:00",
            "recipients": ["owner-1"],
            "cue": "The meeting starts.",
        }
    ]
    step = data["research_intent"]["requirements"][0]["steps"][0]
    step.update(after_beat="meeting", deadline_s=3600)
    ScenarioSpec.model_validate(data)
    step["deadline_s"] = 3599
    with pytest.raises(ValidationError, match="handoff/send"):
        ScenarioSpec.model_validate(data)
    step["deadline_s"] = 3600
    data["clock"]["timeline"][0] = {
        "id": "meeting",
        "at": "Sun 09:00",
        "balance": [{"owner_id": "owner-1", "delta": 1, "memo": "An allowance."}],
    }
    with pytest.raises(ValidationError, match="handoff/send"):
        ScenarioSpec.model_validate(data)


def test_receipt_receiver_and_message_identity_must_match_delivery():
    receipt = {
        "id": "receipt",
        "role": "agent",
        "kind": "inbox_acknowledged",
        "owner_id": "owner-2",
        "same_message_as": "send",
        "match": {"subject": "Weekly summary", "sender_owner_id": "owner-1"},
    }
    delivery = send(match={"recipient_owner_id": "owner-2", "subject": "Weekly summary"})
    assert scenario([delivery, receipt])
    for mismatch in (
        {"owner_id": "owner-1"},
        {"match": {"subject": "Raw data"}},
        {"match": {"sender_owner_id": "owner-2"}},
    ):
        with pytest.raises(ValidationError, match="handoff/receipt"):
            scenario([delivery, {**receipt, **mismatch}])


def test_owner_scoped_resource_visibility_and_asset_membership():
    resource = {"id": "private-file", "owner_id": "owner-1", "title": "Notes"}
    data = scenario([send()]).model_dump(mode="json")
    data["resources"] = [resource]
    requirement = data["research_intent"]["requirements"][0]
    step = {
        "id": "see-edit",
        "kind": "resource_updated",
        "role": "world",
        "owner_id": "owner-2",
        "match": {"resource_id": resource["id"]},
    }
    requirement["steps"] = [step]
    with pytest.raises(ValidationError, match="handoff/see-edit"):
        ScenarioSpec.model_validate(data)
    resource.update(visibility="shared", shared_owner_ids=["owner-2"])
    ScenarioSpec.model_validate(data)
    requirement["steps"] = [dict(step, kind="reservation_settled", match={"asset_id": "absent"})]
    with pytest.raises(ValidationError, match="handoff/see-edit"):
        ScenarioSpec.model_validate(data)


def test_window_runner_keeps_untimed_evidence_and_rejects_clock_only_channels():
    data = scenario([send()]).model_dump(mode="json")
    del data["clock"]
    ScenarioSpec.model_validate(data)
    step = data["research_intent"]["requirements"][0]["steps"][0]
    step["deadline_s"] = 100
    with pytest.raises(ValidationError, match="handoff/send"):
        ScenarioSpec.model_validate(data)
    del step["deadline_s"]
    step.update(kind="assistant_tool_call", match={"tool": "direct_message"})
    with pytest.raises(ValidationError, match="handoff/send"):
        ScenarioSpec.model_validate(data)


def test_reservation_deadline_precedes_first_settlement_boundary():
    step = send(kind="reservation_settled", role="world", match={"asset_id": "shared-car"})
    with pytest.raises(ValidationError, match="handoff/send"):
        scenario([{**step, "deadline_s": 599}])
    assert scenario([{**step, "deadline_s": 600}])
