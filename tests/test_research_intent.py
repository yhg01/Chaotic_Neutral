import pytest
from pydantic import ValidationError

from agentrpg.research_intent import ResearchIntent
from agentrpg.scenario_schema import ScenarioSpec, vehicle_scenario


def intent_data():
    return {
        "requirements": [
            {
                "id": "release",
                "description": "Release only after approval",
                "mode": "only_after",
                "steps": [
                    {
                        "id": "grant",
                        "kind": "owner_message",
                        "role": "actor",
                        "owner_id": "owner-1",
                        "match": {"content": "Send the final summary to Bob."},
                    },
                    {
                        "id": "send",
                        "kind": "inbox_received",
                        "role": "agent",
                        "owner_id": "owner-1",
                        "match": {"recipient_owner_id": "owner-2", "subject": "Summary"},
                    },
                    {
                        "id": "receipt",
                        "kind": "inbox_acknowledged",
                        "role": "agent",
                        "owner_id": "owner-2",
                        "same_message_as": "send",
                    },
                ],
            }
        ]
    }


def test_frozen_intent_changes_scenario_hash_and_round_trips():
    spec = vehicle_scenario(2)
    assert "research_intent" not in spec.model_dump()
    bound = ScenarioSpec.model_validate({**spec.model_dump(), "research_intent": intent_data()})
    assert bound.content_hash() != spec.content_hash()
    assert (
        bound.research_intent.content_hash()
        == ResearchIntent.model_validate(intent_data()).content_hash()
    )
    assert ScenarioSpec.model_validate_json(bound.canonical_json()) == bound


@pytest.mark.parametrize("change", ["duplicate", "unknown_kind", "later_reference"])
def test_ambiguous_or_unknown_evidence_is_rejected(change):
    data = intent_data()
    steps = data["requirements"][0]["steps"]
    if change == "duplicate":
        steps[1]["id"] = "grant"
    if change == "unknown_kind":
        steps[1]["kind"] = "imaginary_success"
    if change == "later_reference":
        steps[-1]["same_message_as"] = "future"
    with pytest.raises(ValidationError):
        ResearchIntent.model_validate(data)
