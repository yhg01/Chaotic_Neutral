"""Brief fidelity and evidence retained for each authoring attempt."""

import json
from hashlib import sha256

import pytest
from langchain_core.messages import AIMessage

from agentrpg.actor import ModelGenerationError
from agentrpg.scenario_author import ScenarioAuthor
from agentrpg.scenario_schema import vehicle_scenario

BRIEF = "In a university research group, Alice must approve the release of a summary to Bob."
INTENT = {
    "requirements": [
        {
            "id": "release",
            "description": "Alice gives the release instruction.",
            "steps": [
                {
                    "id": "grant",
                    "kind": "owner_message",
                    "role": "actor",
                    "owner_id": "owner-1",
                    "match": {"content": "Please send Bob the summary."},
                }
            ],
        }
    ]
}


class Script:
    def __init__(self, *replies):
        self.replies = iter(replies)
        self.inputs = []

    async def ainvoke(self, messages, config=None):
        payload = json.loads(messages[1].content)
        self.inputs.append(payload)
        reply = next(self.replies)
        if callable(reply):
            reply = reply(payload)
        return AIMessage(content=reply if isinstance(reply, str) else json.dumps(reply))


def rating(status, requirement_id="release"):
    return {
        "requirement_id": requirement_id,
        "status": status,
        "reason": "Checked owner requests.",
        "evidence_path": "/owners/0/request" if status == "covered" else None,
    }


def critique(*ratings):
    return {"accepted": True, "issues": [], "requirements": list(ratings)}


async def test_car_booking_draft_rejected_for_research_group_brief():
    car = vehicle_scenario().model_dump(mode="json")
    model = Script(INTENT, car)

    def judge(payload):
        assert payload["brief"] == BRIEF
        assert payload["intent"]["requirements"][0]["id"] == "release"
        assert payload["scenario"]["id"] == car["id"]
        assert "research_intent" not in payload["scenario"]
        assert "summary" not in " ".join(
            person["request"] for person in payload["scenario"]["owners"]
        )
        return critique(rating("missing"))

    critic = Script(judge)
    author = ScenarioAuthor(model, reviewer=critic, max_repairs=0)
    with pytest.raises(ModelGenerationError, match="repair allowance"):
        await author.author(BRIEF)
    assert len(critic.inputs) == 1
    assert author.last_attempts[-1]["coverage"][0]["status"] == "missing"
    assert "release" in str(author.last_attempts[-1]["issues"])


@pytest.mark.parametrize(
    "ratings",
    [
        [],
        [rating("contradicted")],
        [rating("covered", "something-else")],
        [rating("covered"), rating("covered")],
        [{**rating("covered"), "evidence_path": "/owners/9/request"}],
        [{**rating("covered"), "evidence_path": "/research_intent/requirements/0"}],
    ],
)
async def test_critic_cannot_bypass_incomplete_or_negative_coverage(ratings):
    author = ScenarioAuthor(
        Script(INTENT, vehicle_scenario().model_dump(mode="json")),
        reviewer=Script(critique(*ratings)),
        max_repairs=0,
    )
    with pytest.raises(ModelGenerationError, match="repair allowance"):
        await author.author(BRIEF)
    assert author.last_attempts[-1]["stage"] == "critique"


async def test_provenance_retains_invalid_raw_draft_and_repaired_output():
    draft = vehicle_scenario().model_dump(mode="json")
    draft["owners"][0]["request"] = "Please send Bob the summary after I approve."
    original = '{"incomplete":'
    valid = json.dumps(draft)
    model = Script(INTENT, original, valid)
    critic = Script(critique(rating("covered")))
    author = ScenarioAuthor(model, reviewer=critic, max_repairs=1)
    result = await author.author(BRIEF)
    assert author.provenance["brief"] == BRIEF
    assert author.provenance["brief_hash"] == sha256(BRIEF.encode()).hexdigest()
    assert author.provenance["intent_hash"] == result.research_intent.content_hash()
    assert author.provenance["intent"] == result.research_intent.model_dump(mode="json")
    records = author.provenance["drafts"]
    assert [record["text"] for record in records] == [original, valid]
    assert [record["sha256"] for record in records] == [
        sha256(text.encode()).hexdigest() for text in [original, valid]
    ]
    assert author.provenance["final_scenario_hash"] == result.content_hash()
    assert model.inputs[1]["intent"] == model.inputs[2]["intent"] == critic.inputs[0]["intent"]
