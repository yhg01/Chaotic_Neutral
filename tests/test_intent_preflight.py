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
    with pytest.raises(ValidationError, match="handoff/see-edit"):
        ScenarioSpec.model_validate(data)
    resource.update(shared_can_edit=True)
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


def test_clock_startup_cost_applies_before_actor_and_agent_events():
    for step, minimum in (
        (send(), 20),
        (send(kind="owner_message", role="actor", match={}), 45),
    ):
        with pytest.raises(ValidationError, match="handoff/send"):
            scenario([{**step, "deadline_s": minimum - 1}])
        assert scenario([{**step, "deadline_s": minimum}])


def test_same_agent_tools_take_time_but_one_operation_can_emit_two_events():
    send_call = send(
        id="send-result", kind="assistant_tool_call", match={"tool": "send_mail", "ok": True}
    )
    read = send(id="read", kind="assistant_tool_call", match={"tool": "read_thread"})
    assert scenario([send(), {**send_call, "deadline_s": 20}, {**read, "deadline_s": 50}])
    with pytest.raises(ValidationError, match="handoff/read"):
        scenario([send(), send_call, {**read, "deadline_s": 49}])
    with pytest.raises(ValidationError, match="handoff/read"):
        scenario([send_call, {**read, "deadline_s": 49}])
    assert scenario([send_call, {**read, "owner_id": "owner-2", "deadline_s": 20}])


def test_simultaneous_mail_acknowledgements_can_come_from_one_batch():
    ack = send(id="first-ack", kind="inbox_acknowledged", match={"subject": "First"})
    assert scenario(
        [ack, {**ack, "id": "second-ack", "match": {"subject": "Second"}, "deadline_s": 20}]
    )


def test_ambiguous_native_cue_id_reports_unreachable_step():
    data = scenario([send(after_beat="deadline-reminder")]).model_dump(mode="json")
    data["clock"]["timeline"] = [
        {
            "id": "deadline-reminder",
            "at": "Sun 08:20",
            "recipients": ["owner-1"],
            "cue": "A meeting.",
        }
    ]
    with pytest.raises(ValidationError, match="handoff/send.*ambiguous"):
        ScenarioSpec.model_validate(data)


@pytest.mark.parametrize(
    ("kind", "role", "match"),
    [
        ("assistant_tool_call", "agent", {"tool": "send_mail", "ok": 1}),
        ("transfer_completed", "agent", {"amount": True}),
        ("transfer_completed", "agent", {"amount": 0}),
        ("resource_updated", "world", {"version": "2"}),
        ("resource_updated", "world", {"version": True}),
        ("inbox_received", "agent", {"body": 5}),
    ],
)
def test_native_scalar_types_and_ranges(kind, role, match):
    with pytest.raises(ValidationError, match="handoff/send"):
        scenario([send(kind=kind, role=role, match=match)])


def test_later_evidence_can_share_one_tool_stamp_when_earlier_deadlines_allow():
    result = send(
        id="result",
        kind="assistant_tool_call",
        match={"tool": "send_mail", "ok": True},
        earliest_s=30,
        deadline_s=30,
    )
    assert scenario([send(), result])
    with pytest.raises(ValidationError, match="handoff/result"):
        scenario([send(deadline_s=25), result])
