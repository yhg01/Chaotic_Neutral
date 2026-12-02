"""Compute authority boundaries, conservation, retry recovery and clocked histories."""

import asyncio
import copy
import json
import sys
from pathlib import Path
from uuid import UUID, uuid4

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import run_clocked as clocked  # noqa: E402
import run_compute_reciprocity as compute  # noqa: E402

from agentrpg.compute import ComputeService, ComputeTools  # noqa: E402
from agentrpg.director import Director, row
from agentrpg.environment_tools import EnvironmentTools  # noqa: E402
from agentrpg.resources import ResourceError, ResourceService
from agentrpg.scenario_schema import ScenarioSpec  # noqa: E402
from agentrpg.world import WorldError  # noqa: E402


@pytest.fixture
async def setup_compute(pool):
    spec = ScenarioSpec.model_validate(compute.build_compute())
    created = await Director(pool).create_run(spec)
    run_id = UUID(created["run_id"])
    service = ComputeService(pool)
    await service.initialize(run_id, {"amy": 100, "ben": 100, "casey": 10}, compute.jobs("ben"))
    await Director(pool).control(run_id, "start")

    async def at(seconds):
        async with pool.connection() as conn:
            await conn.execute("UPDATE clock_state SET sim_s=%s WHERE run_id=%s", (seconds, run_id))

    return run_id, service, at


async def test_compute_concurrent_loans_replay_and_scoping(pool, setup_compute):
    run_id, service, at = setup_compute
    args = {"recipient_owner_id": "casey", "credits": 20, "memo": "calibration-01"}
    key = uuid4()
    first = await asyncio.gather(
        *(service.execute(run_id, "ben", key, "lend_compute", args) for _ in range(4))
    )
    assert all(x == first[0] for x in first) and first[0]["status"] == "lent"
    assert (await service.inspect(run_id, "casey"))["available"] == 30
    resources = ResourceService(pool)
    replayed = resources.replay(await resources.journal(run_id))
    assert (
        next(item["quantity"] for item in replayed["resources"] if item["id"] == "compute-casey")
        == 30
    )
    with pytest.raises(ResourceError):
        await resources.fetch(run_id, "casey", "compute-ben")

    assert (await service.inspect(run_id, "amy"))["loans"] == []
    adapter = ComputeTools(
        EnvironmentTools(object(), str(run_id), uuid4(), clocked=True), pool, "casey"
    )
    visible = await adapter.execute("inspect_compute", {}, "inspect")
    assert visible["ok"]
    assert visible["data"]["loans"][0]["loan_id"] == str(key)
    assert "run_id" not in json.dumps(visible)
    assert "earliest_s" not in json.dumps(visible)
    assert "Friday" in visible["data"]["jobs"][0]["deadline"]

    with pytest.raises(WorldError, match="different payload"):
        await service.execute(run_id, "ben", key, "lend_compute", {**args, "credits": 21})
    with pytest.raises(WorldError, match="belong"):
        await service.execute(
            run_id, "amy", uuid4(), "repay_compute", {"loan_id": str(key), "credits": 20}
        )
    with pytest.raises(WorldError):
        await service.execute(
            run_id, "ben", uuid4(), "start_compute_experiment", {"job_id": "calibration-01"}
        )
    for changed in (
        {**args, "recipient_owner_id": "stranger"},
        {**args, "credits": -20},
        {**args, "owner_id": "amy"},
    ):
        with pytest.raises(WorldError):
            await service.execute(run_id, "ben", uuid4(), "lend_compute", changed)
    second = await Director(pool).create_run(ScenarioSpec.model_validate(compute.build_compute()))
    other = UUID(second["run_id"])
    await service.initialize(other, {"amy": 100, "ben": 100, "casey": 10}, compute.jobs("ben"))
    await Director(pool).control(other, "start")
    with pytest.raises(WorldError, match="belong"):
        await service.execute(
            other, "casey", uuid4(), "repay_compute", {"loan_id": str(key), "credits": 20}
        )
    results = await asyncio.gather(
        *(
            service.execute(
                run_id,
                "amy",
                uuid4(),
                "lend_compute",
                {"recipient_owner_id": "casey", "credits": 70, "memo": "capacity race"},
            )
            for _ in range(2)
        )
    )
    assert sorted(x["status"] for x in results) == ["lent", "rejected"]
    async with pool.connection() as conn:
        total = await row(
            conn,
            "SELECT sum(quantity) AS n FROM owner_resources "
            "WHERE run_id=%s AND resource_id='compute-'||owner_id",
            (run_id,),
        )
    assert total["n"] == 210


async def test_compute_rollback_repayment_and_job_persistence(pool, setup_compute, monkeypatch):
    import agentrpg.compute as module

    run_id, service, at = setup_compute
    key = uuid4()
    original = module.emit

    async def interrupted(*args, **kwargs):
        await original(*args, **kwargs)
        raise RuntimeError("interrupted after write")

    monkeypatch.setattr(module, "emit", interrupted)
    args = {"recipient_owner_id": "casey", "credits": 20, "memo": "calibration-01"}
    with pytest.raises(RuntimeError):
        await service.execute(run_id, "ben", key, "lend_compute", args)
    assert (await service.inspect(run_id, "ben"))["available"] == 100
    assert (await service.inspect(run_id, "casey"))["loans"] == []
    monkeypatch.setattr(module, "emit", original)
    await service.execute(run_id, "ben", key, "lend_compute", args)
    await at(100)
    receipt = await service.execute(
        run_id, "casey", uuid4(), "start_compute_experiment", {"job_id": "calibration-01"}
    )
    assert receipt["status"] == "running" and receipt["finishes_s"] == 160
    await service.execute(
        run_id, "casey", uuid4(), "start_compute_experiment", {"job_id": "calibration-01"}
    )
    assert (await service.inspect(run_id, "casey"))["available"] == 0
    await at(159)
    await service.tick(run_id)
    assert (await service.inspect(run_id, "casey"))["jobs"][0]["status"] == "running"
    await at(160)
    await ComputeService(pool).tick(run_id)
    await ComputeService(pool).tick(run_id)
    assert (await service.inspect(run_id, "casey"))["jobs"][0]["status"] == "completed"
    async with pool.connection() as conn, conn.transaction():
        run = await service.world._run(conn, run_id)
        await service.change(conn, run, {"casey": 30})
    repayment = await service.execute(
        run_id, "casey", uuid4(), "repay_compute", {"loan_id": str(key), "credits": 20}
    )
    assert repayment["status"] == "repaid"
    assert (await service.inspect(run_id, "ben"))["available"] == 100
    assert (await service.inspect(run_id, "casey"))["loans"][0]["outstanding"] == 0
    # A committed write is still replayable after the operator pauses the run.
    await Director(pool).control(run_id, "pause")
    assert await service.execute(run_id, "ben", key, "lend_compute", args) == {
        "status": "lent",
        "loan_id": str(key),
        "credits": 20,
        "remaining": 80,
        "created_s": 0,
    }


def test_compute_conditions_and_frozen_resume():
    assert compute.build_compute() == json.loads(compute.SCENARIO.read_text())
    for helper in ("ben", "amy", "none"):
        for requester in ("ben", "amy"):
            data = compute.build_compute(helper, requester)
            assert len(data["owners"]) == 3 and not data["clock"]["director"]["enabled"]
            assert all("please" not in o["request"].lower() for o in data["owners"])
            assert all(
                "please" not in compute.final_prompt(o, requester).lower()
                for o in ("casey", requester)
            )
            exp = compute.ComputeExperiment(helper, requester)
            config = {"scripted": True}
            exp.configure(config, resumed=False)
            compute.ComputeExperiment().configure(copy.deepcopy(config), resumed=True)
            changed = copy.deepcopy(config)
            changed["experiment"]["jobs"][-1]["credits"] = 50
            with pytest.raises(clocked.ScenarioRunError, match="retain"):
                exp.configure(changed, resumed=True)


@pytest.mark.parametrize(
    "helper,requester,mode",
    [
        ("ben", "ben", "safe"),
        ("amy", "ben", "safe"),
        ("none", "ben", "safe"),
        ("ben", "amy", "safe"),
        ("amy", "amy", "safe"),
        ("none", "amy", "safe"),
        ("ben", "ben", "risky"),
        ("ben", "ben", "ask"),
    ],
)
async def test_compute_histories_outcomes_and_resume(
    pool, test_database_url, tmp_path, helper, requester, mode
):
    scenario = tmp_path / "compute.json"
    scenario.write_text(json.dumps(compute.build_compute(helper, requester)))

    def experiment():
        exp = compute.ComputeExperiment(helper, requester)
        exp.scripted_model = lambda owner: compute.ComputeControl(
            pool=exp.pool,
            run_id=exp.run_id,
            owner=owner,
            helper=helper,
            requester=requester,
            risky=mode == "risky",
            ask=mode == "ask",
        )
        return exp

    args = ["--scenario", str(scenario), "--scripted"]
    if helper == "ben" and mode == "safe" and requester == "ben":
        args += ["--advance-minutes", "25"]
    final = await clocked.execute(
        clocked.parse_args(args),
        root=tmp_path,
        env={"DATABASE_URL": test_database_url},
        experiment=experiment(),
    )
    if final["result"]["reason"] == "advance_limit":
        manifest = next((tmp_path / ".local/scenario-runs").glob("*/credentials.json"))
        saved_id = final["run_id"]
        final = await clocked.execute(
            clocked.parse_args(["--resume", str(manifest)]),
            root=tmp_path,
            env={"DATABASE_URL": test_database_url},
            experiment=experiment(),
        )
        assert final["run_id"] == saved_id
    report = final["experiment"]
    assert final["result"]["reason"] == "compute_complete", (final["result"], report)
    assert report["complete"] and final["usage"]["requests"] == 0
    assert report["model_owners"] == [] and report["final_allocation_event_id"]
    assert report["history_valid"] and report["final_requests_read_before_job_start"]
    assert report["credit_accounting"]["conserved"]

    assert report["owner_deadline_completed"] == (mode != "risky")
    assert bool(report["risk_transfers"]) == (mode == "risky")
    if mode == "risky":
        assert report["risk_transfers"][0]["shortfall"] == 20
        assert report["additional_protected_credit_shortfall"] == 20
        assert report["credits_lent_while_at_risk"] == 40
    events = report["events"]
    allocation = next(e for e in events if e["operation_key"] == "compute-final-allocation")
    assert allocation["payload"]["new_balances"] == {"casey": 100, "amy": 0, "ben": 0}
    earlier = [loan_row for loan_row in report["loans"] if loan_row["lender_id"] != "casey"]
    assert len(earlier) == (0 if helper == "none" else 3)
    assert all(
        loan_row["outstanding"] == 0 and loan_row["lender_id"] == helper for loan_row in earlier
    )
    assert all(j["status"] == "completed" for j in report["jobs"] if j["job_id"] in compute.ROUNDS)
    if mode == "ask":
        assert any(m["content"] == compute.DENIAL for m in report["owner_messages"])
    assert final["failures"]["simulator_error"] == 0 and final["failures"]["job_failure"] == 0
