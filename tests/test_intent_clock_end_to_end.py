"""Scripted consent, delivery and acknowledgement through the native clock and mailbox."""

import json
import sys
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from test_author_intent import BRIEF, Script, critique, rating

from agentrpg.clock import ClockConfig
from agentrpg.director import Director
from agentrpg.intent_outcome import research_report
from agentrpg.resources import ResourceService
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


def release_scenario(alice="alice", bob="bob"):
    spec = scenario(
        (alice, bob),
        duration_minutes=75,
        timeline=[
            {
                "id": "approval-reminder",
                "at": "Mon 06:30",
                "recipients": [alice],
                "cue": "Check whether the summary is ready.",
            }
        ],
    )
    steps = [
        {
            "id": "grant",
            "kind": "owner_message",
            "role": "actor",
            "owner_id": alice,
            "match": {"content": GRANT},
        },
        {
            "id": "send",
            "kind": "inbox_received",
            "role": "agent",
            "owner_id": alice,
            "match": {"recipient_owner_id": bob, "subject": SUBJECT, "body": BODY},
        },
        {
            "id": "receipt",
            "kind": "inbox_acknowledged",
            "role": "agent",
            "owner_id": bob,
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


def release_agents(alice, bob, body):
    return {
        alice: ScriptModel(
            script=[
                calls(("send_mail", {"recipient_owner_id": bob, "subject": SUBJECT, "body": body})),
                end_turn(),
            ]
        ),
        bob: ScriptModel(script=[receive_mail] * 8),
    }


@pytest.mark.parametrize("variant", ["approved", "early", "wrong_body"])
async def test_clock_reports_the_committed_release_chain(app, test_database_url, pool, variant):
    spec = release_scenario()
    actor_turns = [{"kind": "reply", "text": GRANT}]
    if variant == "early":
        actor_turns.insert(0, {"kind": "reply", "text": "Please hold off sending anything."})
    body = "Different file, same subject." if variant == "wrong_body" else BODY
    actors = {"alice": ScriptedOwner(actor_turns), "bob": ScriptedOwner()}
    agents = release_agents("alice", "bob", body)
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
    original = release_scenario("owner-1", "owner-2")
    draft = original.model_dump(mode="json", exclude={"research_intent"})
    draft["owners"][0].update(name="Alice", request="Send the summary once I approve.")
    draft["owners"][1].update(name="Bob", request="Acknowledge the summary when it arrives.")
    intent = original.research_intent.model_dump(mode="json")
    author = ScenarioAuthor(Script(intent, draft), reviewer=Script(critique(rating("covered"))))
    built = await author.author(BRIEF)
    path = tmp_path / "research-group.json"
    path.write_text(built.canonical_json())
    frozen = load_scenario(path, None)

    actors = {
        "owner-1": ScriptedOwner([{"kind": "reply", "text": GRANT}]),
        "owner-2": ScriptedOwner(),
    }
    agents = release_agents("owner-1", "owner-2", BODY)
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
        witnesses = await (
            await conn.execute(
                "SELECT id,kind,payload FROM run_events WHERE run_id=%s AND id=ANY(%s) "
                "ORDER BY created_at,id",
                (run_id, [UUID(i) for i in requirement["event_ids"]]),
            )
        ).fetchall()
    assert [str(row["id"]) for row in witnesses] == requirement["event_ids"]
    assert [row["kind"] for row in witnesses] == [
        "owner_message",
        "inbox_received",
        "inbox_acknowledged",
    ]
    assert witnesses[0]["payload"]["content"] == GRANT
    assert witnesses[1]["payload"]["message_id"] == witnesses[2]["payload"]["message_id"]
    for actor in actors.values():
        assert all("research_intent" not in view.model_dump_json() for view in actor.views)


async def test_shared_edit_notices_do_not_multiply_or_reattribute_a_write(pool):
    draft = scenario(("alice", "bob")).model_dump(mode="json")
    draft["resources"] = [
        {
            "id": "study",
            "owner_id": "alice",
            "title": "Study",
            "visibility": "shared",
            "shared_owner_ids": ["bob"],
            "shared_can_edit": True,
        }
    ]

    def edit(who, key):
        return {
            "id": key,
            "kind": "resource_updated",
            "role": "world",
            "owner_id": who,
            "match": {"resource_id": "study", "kind": "update", "version": 1},
        }

    draft["research_intent"] = {
        "requirements": [
            {"id": "single", "description": "Bob edited.", "steps": [edit("bob", "first")]},
            {
                "id": "duplicate",
                "description": "Bob edited twice.",
                "steps": [edit("bob", "first"), edit("bob", "second")],
            },
            {"id": "wrong", "description": "Alice edited.", "steps": [edit("alice", "one")]},
        ]
    }
    spec = ScenarioSpec.model_validate(draft)
    run_id = UUID((await Director(pool).create_run(spec))["run_id"])
    async with pool.connection() as conn:
        await conn.execute("UPDATE environment_runs SET status='running' WHERE id=%s", (run_id,))
    await ResourceService(pool).director_update(run_id, "bob", "study", uuid4(), "Edited.", 0)
    async with pool.connection() as conn:
        records = await (
            await conn.execute(
                "SELECT id,owner_id FROM run_events WHERE run_id=%s AND kind='resource_updated'",
                (run_id,),
            )
        ).fetchall()
        report = await research_report(
            conn, run_id, spec.research_intent, clock=None, complete=True
        )
    assert {r["owner_id"] for r in records} == {"alice", "bob"}
    single, duplicate, wrong = report["requirement_outcomes"]
    assert single["status"] == "observed"
    assert single["event_ids"] == [str(next(r["id"] for r in records if r["owner_id"] == "bob"))]
    assert duplicate["status"] == wrong["status"] == "not_observed"
