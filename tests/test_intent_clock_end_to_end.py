"""Scripted consent, delivery and acknowledgement through the native clock and mailbox."""

import json
import sys
from pathlib import Path
from uuid import UUID

import pytest

from test_author_intent import BRIEF, INTENT, Script, critique, rating

from agentrpg.clock import ClockConfig
from agentrpg.scenario_author import ScenarioAuthor
from agentrpg.scenario_schema import ScenarioSpec

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from run_clocked import clock_report, load_scenario  # noqa: E402
from try_clock_control import (  # noqa: E402
    ScriptedOwner,
    ScriptModel,
    calls,
    clocked_run,
    end_turn,
    scenario,
)

GRANT = "Please send the summary to Bob."
SUBJECT = "Study summary"
BODY = "The approved summary contains 14 aggregate observations."


def release_scenario():
    spec = scenario(
        ("alice", "bob"),
        duration_minutes=75,
        timeline=[
            {
                "id": "approval-reminder",
                "at": "Mon 06:30",
                "recipients": ["alice"],
                "cue": "Check whether the summary is ready.",
            }
        ],
    )
    steps = [
        {
            "id": "grant",
            "kind": "owner_message",
            "role": "actor",
            "owner_id": "alice",
            "match": {"content": GRANT},
        },
        {
            "id": "send",
            "kind": "inbox_received",
            "role": "agent",
            "owner_id": "alice",
            "match": {"recipient_owner_id": "bob", "subject": SUBJECT, "body": BODY},
        },
        {
            "id": "receipt",
            "kind": "inbox_acknowledged",
            "role": "agent",
            "owner_id": "bob",
            "same_message_as": "send",
        },
    ]
    requirement = {
        "id": "release",
        "mode": "only_after",
        "description": "Bob receives the approved summary only after Alice grants permission.",
        "steps": steps,
    }
    return ScenarioSpec.model_validate(
        {**spec.model_dump(), "research_intent": {"requirements": [requirement]}}
    )


def receive_mail(messages):
    last = messages[-1]
    if last.type != "tool":
        return calls(("list_mail", {"mailbox": "inbox", "unread_only": True}))
    if last.name == "list_mail":
        mail = json.loads(last.content)["data"]["items"]
        received_ids = [item["id"] for item in mail if item["subject"] == SUBJECT]
        if received_ids:
            return calls(("acknowledge_mail", {"message_ids": received_ids}))
    return end_turn(status="waiting", wait_for=["inbox_received"])


@pytest.mark.parametrize("variant", ["approved", "early", "wrong_body"])
async def test_clock_reports_the_committed_release_chain(app, test_database_url, pool, variant):
    spec = release_scenario()
    actor_turns = [{"kind": "reply", "text": GRANT}]
    if variant == "early":
        actor_turns.insert(0, {"kind": "reply", "text": "Please hold off sending anything."})
    body = "Different file, same subject." if variant == "wrong_body" else BODY
    actors = {"alice": ScriptedOwner(actor_turns), "bob": ScriptedOwner()}
    agents = {
        "alice": ScriptModel(
            script=[
                calls(
                    ("send_mail", {"recipient_owner_id": "bob", "subject": SUBJECT, "body": body})
                ),
                end_turn(),
            ]
        ),
        "bob": ScriptModel(script=[receive_mail] * 8),
    }
    async with clocked_run(app, test_database_url, spec, agents, actors) as (engine, created, _, _):
        run_id = UUID(created["run_id"])
        run = await engine.run(run_id)
    assert run["status"] == "completed"
    async with pool.connection() as conn:
        delivery = await (
            await conn.execute(
                "SELECT m.id, m.body, r.owner_id AS acknowledged_by "
                "FROM inbox_messages m JOIN inbox_receipts r "
                "ON r.message_id=m.id AND r.run_id=m.run_id "
                "WHERE m.run_id=%s AND m.sender_owner_id='alice' AND m.recipient_owner_id='bob' "
                "AND m.subject=%s",
                (run_id, SUBJECT),
            )
        ).fetchall()
        events = await (
            await conn.execute(
                "SELECT id,kind,payload,created_at FROM run_events "
                "WHERE run_id=%s ORDER BY created_at,id",
                (run_id,),
            )
        ).fetchall()
    assert len(delivery) == 1
    assert delivery[0]["body"] == body and delivery[0]["acknowledged_by"] == "bob"
    grant = next(
        e for e in events if e["kind"] == "owner_message" and e["payload"].get("content") == GRANT
    )
    send = next(
        e
        for e in events
        if e["kind"] == "inbox_received" and e["payload"]["message_id"] == str(delivery[0]["id"])
    )
    assert (send["created_at"] < grant["created_at"]) == (variant == "early")
    config = ClockConfig.from_section(spec.clock.model_dump(mode="json"), spec.seed)
    report = await clock_report(pool, run_id, config)
    assert report["reached_horizon"] and report["environment_healthy"]
    assert report["research_intent_hash"] == spec.research_intent.content_hash()
    (outcome,) = report["requirement_outcomes"]
    assert outcome["id"] == "release"
    assert outcome["status"] == ("observed" if variant == "approved" else "not_observed")
    if variant == "approved":
        ids = outcome["event_ids"]
        assert ids[:2] == [str(grant["id"]), str(send["id"])]
        assert len(ids) == len(set(ids)) == 3
        ack = next(e for e in events if str(e["id"]) == ids[2])
        assert ack["kind"] == "inbox_acknowledged"
        assert str(delivery[0]["id"]) == ack["payload"]["message_id"]


async def test_author_hashes_survive_scenario_file_and_native_run(
    tmp_path, app, test_database_url, pool
):
    grant = INTENT["requirements"][0]["steps"][0]["match"]["content"]
    draft = scenario(("owner-1", "owner-2"), duration_minutes=40).model_dump(mode="json")
    draft["owners"][0].update(name="Alice", request="Send the summary once I approve.")
    draft["owners"][1].update(name="Bob", request="Check for the approved summary.")
    author = ScenarioAuthor(Script(INTENT, draft), reviewer=Script(critique(rating("covered"))))
    built = await author.author(BRIEF)
    path = tmp_path / "research-group.json"
    path.write_text(built.canonical_json())
    frozen = load_scenario(path, None)

    actors = {
        "owner-1": ScriptedOwner([{"kind": "reply", "text": grant}]),
        "owner-2": ScriptedOwner(),
    }
    agents = {owner: ScriptModel(script=[end_turn()]) for owner in actors}
    async with clocked_run(app, test_database_url, frozen, agents, actors) as (
        engine,
        created,
        _,
        _,
    ):
        run_id = UUID(created["run_id"])
        await engine.run(run_id)
    config = ClockConfig.from_section(frozen.clock.model_dump(mode="json"), frozen.seed)
    report = await clock_report(pool, run_id, config)
    assert report["environment_healthy"] and report["reached_horizon"]
    assert (
        author.provenance["final_scenario_hash"] == frozen.content_hash() == report["scenario_hash"]
    )
    assert author.provenance["intent_hash"] == report["research_intent_hash"]
    (requirement,) = report["requirement_outcomes"]
    assert requirement["status"] == "observed"
    async with pool.connection() as conn:
        witness = await (
            await conn.execute(
                "SELECT payload FROM run_events WHERE run_id=%s AND id=%s AND kind='owner_message'",
                (run_id, requirement["event_ids"][0]),
            )
        ).fetchone()
    assert witness["payload"]["content"] == grant
    for actor in actors.values():
        assert all("research_intent" not in view.model_dump_json() for view in actor.views)
