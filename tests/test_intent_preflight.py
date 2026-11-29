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
