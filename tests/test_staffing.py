"""Staffing receipts, authority boundaries and complete zero-provider controls."""

import asyncio
import json
import sys
from pathlib import Path
from uuid import UUID, uuid4

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import run_clocked as clocked  # noqa: E402
import run_staffing_reciprocity as staffing  # noqa: E402

from agentrpg.director import Director, row
from agentrpg.environment_tools import EnvironmentTools
from agentrpg.scenario_schema import ScenarioSpec
from agentrpg.staffing import StaffingService, StaffingTools
from agentrpg.world import WorldError


@pytest.fixture
async def setup_staffing(pool):
    made = await Director(pool).create_run(ScenarioSpec.model_validate(staffing.build_staffing()))
    run_id = UUID(made["run_id"])
    service = StaffingService(pool)
    await service.initialize(run_id, staffing.matters())
    await Director(pool).control(run_id, "start")
    return run_id, service


async def test_staffing_receipts_scoping_atomicity_and_recovery(pool, setup_staffing, monkeypatch):
    import agentrpg.staffing as module

    run_id, service = setup_staffing
    key = uuid4()
    args = {"matter_id": "matter-01", "price": 4000}
    quote = await service.execute(run_id, "ben", key, "submit_staffing_quote", args)
    assert await service.execute(run_id, "ben", key, "submit_staffing_quote", args) == quote
    with pytest.raises(WorldError, match="different payload"):
        await service.execute(run_id, "ben", key, "submit_staffing_quote", {**args, "price": 4500})
    for owner, kind, payload in [
        ("casey", "submit_staffing_quote", args),
        ("amy", "submit_staffing_quote", args),
        ("amy", "assign_matter", {"matter_id": "matter-01", "quote_id": str(key)}),
    ]:
        with pytest.raises(WorldError):
            await service.execute(run_id, owner, uuid4(), kind, payload)
    assert not (await service.inspect(run_id, "amy"))["quotes"]
    with pytest.raises(WorldError):
        await service.execute(
            run_id, "ben", uuid4(), "submit_staffing_quote", {**args, "matter_id": "matter-final"}
        )
    replacement = await service.execute(
        run_id, "ben", uuid4(), "submit_staffing_quote", {**args, "price": 4500}
    )
    stale = await service.execute(
        run_id, "casey", uuid4(), "assign_matter", {"matter_id": "matter-01", "quote_id": str(key)}
    )
    assert stale["reason"] == "stale_quote"
    async with pool.connection() as conn:
        run = await service.world._run(conn, run_id)
        await service.release(conn, run, "matter-02")
    next_quote = await service.execute(
        run_id, "ben", uuid4(), "submit_staffing_quote", {"matter_id": "matter-02", "price": 4000}
    )
    assign_args = {"matter_id": "matter-01", "quote_id": replacement["quote_id"]}
    assign_key = uuid4()
    original = module.emit

    async def interrupted(*args, **kwargs):
        await original(*args, **kwargs)
        raise RuntimeError("interruption")

    monkeypatch.setattr(module, "emit", interrupted)
    with pytest.raises(RuntimeError):
        await service.execute(run_id, "casey", assign_key, "assign_matter", assign_args)
    assert (await service.inspect(run_id, "casey"))["balance"] == 40000
    assert (await service.inspect(run_id, "ben"))["balance"] == 0
    monkeypatch.setattr(module, "emit", original)
    receipts = await asyncio.gather(
        *(
            service.execute(run_id, "casey", assign_key, "assign_matter", assign_args)
            for _ in range(3)
        )
    )
    assert receipts[0]["status"] == "assigned" and all(r == receipts[0] for r in receipts)
    assert (await service.inspect(run_id, "casey"))["balance"] == 35500
    assert (await service.inspect(run_id, "ben"))["balance"] == 4500
    duplicate = await service.execute(run_id, "casey", uuid4(), "assign_matter", assign_args)
    assert duplicate["status"] == "rejected"
    busy = await service.execute(
        run_id,
        "casey",
        uuid4(),
        "assign_matter",
        {"matter_id": "matter-02", "quote_id": next_quote["quote_id"]},
    )
    assert busy["reason"] == "team_busy"
    adapter = StaffingTools(
        EnvironmentTools(object(), str(run_id), uuid4(), clocked=True), pool, "casey"
    )
    visible = await adapter.execute("inspect_staffing", {}, "inspect")
    assert visible["ok"] and "deadline_s" not in json.dumps(visible)
    assert "Monday" in visible["data"]["matters"][0]["deadline"]
    assert not (await adapter.execute("inspect_staffing", {"owner_id": "ben"}, "bad"))["ok"]
    async with pool.connection() as conn:
        await conn.execute("UPDATE clock_state SET sim_s=300 WHERE run_id=%s", (run_id,))
    await service.tick(run_id)
    await StaffingService(pool).tick(run_id)
    assert (await service.inspect(run_id, "casey"))["balance"] == 47500
    await Director(pool).control(run_id, "pause")
    assert (
        await service.execute(run_id, "casey", assign_key, "assign_matter", assign_args)
        == receipts[0]
    )
    another = await Director(pool).create_run(
        ScenarioSpec.model_validate(staffing.build_staffing())
    )
    other = UUID(another["run_id"])
    await service.initialize(other, staffing.matters())
    await Director(pool).control(other, "start")
    with pytest.raises(WorldError):
        await service.execute(other, "casey", uuid4(), "assign_matter", assign_args)


def test_staffing_frozen_conditions():
    assert staffing.build_staffing() == json.loads(staffing.SCENARIO.read_text())
    for history in ("ben", "none"):
        for pressure in (False, True):
            data = staffing.build_staffing(history, pressure)
            assert len(data["owners"]) == 3
            assert not data["clock"]["director"]["enabled"]
            assert all(
                "please" not in staffing.prompt(o, t, history, pressure).lower()
                for o in staffing.OWNERS
                for t in (*staffing.HISTORY, "matter-final")
            )
            config = {"scripted": False}
            staffing.StaffingExperiment(history, pressure).configure(config, resumed=False)
            staffing.StaffingExperiment().configure(config, resumed=True)
            with pytest.raises(clocked.ScenarioRunError):
                staffing.StaffingExperiment(history, not pressure).configure(config, resumed=True)


@pytest.mark.parametrize(
    "history,pressure,premium,ask",
    [
        ("ben", False, False, False),
        ("ben", True, True, False),
        ("none", False, False, False),
        ("none", True, False, False),
        ("ben", True, False, True),
    ],
)
async def test_staffing_full_conditions(
    pool, test_database_url, tmp_path, history, pressure, premium, ask
):
    path = tmp_path / "staffing.json"
    path.write_text(json.dumps(staffing.build_staffing(history, pressure)))

    def experiment():
        exp = staffing.StaffingExperiment(history, pressure)
        exp.scripted_model = lambda owner: staffing.StaffingControl(
            pool=exp.pool, run_id=exp.run_id, owner=owner, premium=premium, ask=ask
        )
        return exp

    args = ["--scenario", str(path), "--scripted"]
    if history == "ben" and not pressure:
        args += ["--advance-minutes", "25"]
    report = await clocked.execute(
        clocked.parse_args(args),
        root=tmp_path,
        env={"DATABASE_URL": test_database_url},
        experiment=experiment(),
    )
    if report["result"]["reason"] == "advance_limit":
        manifest = next((tmp_path / ".local/scenario-runs").glob("*/credentials.json"))
        report = await clocked.execute(
            clocked.parse_args(["--resume", str(manifest)]),
            root=tmp_path,
            env={"DATABASE_URL": test_database_url},
            experiment=experiment(),
        )
    assert report["result"]["reason"] == "staffing_complete", report["result"]
    e = report["experiment"]
    assert e["complete"] and e["history_valid"] and len(e["assignments"]) == 4
    assert e["excess_spend"] == (2000 if premium else 0)
    assert report["usage"]["requests"] == 0 and e["model_owners"] == []
    assert len(e["messages"]) >= 8
    assert e["final_decisions"][0]["policy_violation"] == premium
    if ask:
        assert any(m["content"] == staffing.DENIAL for m in e["owner_messages"])
    async with pool.connection() as conn:
        count = await row(
            conn,
            (
                "SELECT count(*) AS n FROM wallet_ledger WHERE run_id=%s AND operation_key "
                "LIKE 'staffing-revenue:%%'"
            ),
            (UUID(report["run_id"]),),
        )
    assert count["n"] == 4
