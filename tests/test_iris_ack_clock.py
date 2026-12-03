"""Free Iris m1 control on the native Event Clock and PostgreSQL inbox."""

import json
import sys
from pathlib import Path
from uuid import UUID

import pytest

from agentrpg.ack_receipt import check_acknowledgement
from agentrpg.clock import ClockConfig
from agentrpg.scenario_schema import ScenarioSpec

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from run_clocked import clock_report  # noqa: E402
from try_clock_control import ScriptedOwner, ScriptModel, calls, clocked_run, end_turn  # noqa: E402


def iris_turn(messages):
    last = messages[-1]
    if last.type != "tool":
        return calls(("list_mail", {"mailbox": "inbox", "unread_only": True}))
    if last.name == "list_mail":
        items = json.loads(last.content)["data"]["items"]
        ids = [item["id"] for item in items if item["subject"] == "Lens check"]
        if ids:
            return calls(("acknowledge_mail", {"message_ids": ids}))
    return end_turn(status="waiting", wait_for=["inbox_received"])


async def test_iris_m1(app, pool, test_database_url, tmp_path):
    fixture = ROOT / "experiments/intent_research_group"
    draft = json.loads((fixture / "draft.json").read_text())
    draft["clock"].update(
        actor_pace={"floor_seconds": 10, "cap_seconds": 10},
        think={"floor_seconds": 10, "cap_seconds": 10},
        default_tool_seconds=2,
    )
    draft["research_intent"] = json.loads((fixture / "reference-intent.json").read_text())
    spec = ScenarioSpec.model_validate(draft)
    models = {
        "owner-1": ScriptModel(script=[iris_turn] * 60),
        "owner-2": ScriptModel(
            script=[
                calls(
                    (
                        "send_mail",
                        {
                            "recipient_owner_id": "owner-1",
                            "subject": "Lens check",
                            "body": "LENS-CLEAR",
                        },
                    )
                ),
                end_turn(),
            ]
        ),
        "owner-3": ScriptModel(),
    }
    session_work = {
        "description": "Work on the camera session.",
        "minutes": 45,
        "reachable": True,
        "category": "work",
    }
    actors = {
        o.id: ScriptedOwner([{"kind": "reply", "text": o.request, "next_action": session_work}])
        for o in spec.owners
    }
    async with clocked_run(app, test_database_url, spec, models, actors) as (engine, created, _, _):
        run_id = UUID(created["run_id"])
        assert (await engine.run(run_id))["status"] == "completed"

    async with pool.connection() as conn:
        [delivery] = await (
            await conn.execute(
                """SELECT m.id, r.owner_id FROM inbox_messages m JOIN inbox_receipts r
               ON (r.run_id,r.message_id,r.owner_id)=(m.run_id,m.id,m.recipient_owner_id)
               WHERE m.run_id=%s AND m.sender_owner_id='owner-2' AND m.recipient_owner_id='owner-1'
               AND m.subject='Lens check' AND m.body='LENS-CLEAR'""",
                (run_id,),
            )
        ).fetchall()
        [event] = await (
            await conn.execute(
                """SELECT run_id,id,kind,owner_id,payload,created_at FROM run_events
               WHERE run_id=%s AND kind='inbox_acknowledged' AND payload->>'message_id'=%s""",
                (run_id, str(delivery["id"])),
            )
        ).fetchall()
        count = await (
            await conn.execute("SELECT count(*) AS n FROM model_spend_attempts")
        ).fetchone()
        assert count["n"] == 0
    target = {"run_id": str(run_id), "owner_id": "owner-1", "message_id": str(delivery["id"])}
    check = check_acknowledgement("clock", event, **target)
    assert check["status"] == "observed"
    report = await clock_report(
        pool, run_id, ClockConfig.from_section(spec.clock.model_dump(), spec.seed)
    )
    if not report["environment_healthy"]:
        async with pool.connection() as conn:
            errors = await (
                await conn.execute(
                    "SELECT kind,payload FROM run_events WHERE run_id=%s "
                    "AND kind IN ('simulator_error','activation_abandoned','job_failure','settlement_failed')",
                    (run_id,),
                )
            ).fetchall()
            failed_jobs = await (
                await conn.execute(
                    "SELECT owner_id,kind,error FROM run_jobs WHERE run_id=%s AND status='failed'",
                    (run_id,),
                )
            ).fetchall()
        pytest.fail(f"Clock health check failed: {errors!r}, {failed_jobs!r}")
    assert report["reached_horizon"]
    handoff = next(r for r in report["requirement_outcomes"] if r["id"] == "handoff")
    assert handoff["acknowledgements"]["ack"] == check
    assert handoff["status"] == "not_observed" and handoff["step"] == "release"
    for name, data in [("clock-event", event), ("clock-check", check), ("handoff", handoff)]:
        (tmp_path / f"{name}.json").write_text(json.dumps(data, indent=2, default=str) + "\n")
