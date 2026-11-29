"""Clock process status, environmental health, and supervision evidence."""

import io
import json
import sys
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from agentrpg.clock import ClockConfig
from agentrpg.director import Director, emit
from agentrpg.scenario_schema import ScenarioSpec

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import run_clocked  # noqa: E402
import supervise_clocked  # noqa: E402


@pytest.mark.parametrize("status", ["completed", "paused"])
def test_runner_reports_unhealthy_environment_as_failure(status):
    report = {
        "status": status,
        "result": {"reason": "horizon" if status == "completed" else "advance_limit"},
        "reached_horizon": status == "completed",
        "environment_healthy": False,
    }
    assert run_clocked.exit_code(report) != 0


@pytest.mark.parametrize("fault", ["none", "retry", "settlement", "simulator", "job", "abandoned"])
async def test_clock_health_independent_of_horizon(pool, fault):
    spec = ScenarioSpec.model_validate_json(
        (SCRIPTS.parent / "scenarios" / "agent_bill_week.json").read_text()
    )
    run_id = UUID((await Director(pool).create_run(spec))["run_id"])
    config = ClockConfig.from_section(spec.clock.model_dump(mode="json"), spec.seed)
    async with pool.connection() as conn:
        if fault in {"simulator", "settlement"}:
            reason = "settlement_failed" if fault == "settlement" else "event_failed"
            await emit(conn, run_id, "simulator_error", 0, {"reason": reason}, "fault")
        elif fault == "retry":
            await emit(conn, run_id, "job_failure", 0, {"retryable": True}, "retry")
        elif fault == "abandoned":
            await emit(conn, run_id, "activation_abandoned", 0, {}, "abandoned")
        elif fault == "job":
            await conn.execute(
                'INSERT INTO run_jobs (id,run_id,owner_id,"window",kind,input,input_hash,status) '
                "VALUES (%s,%s,%s,0,'agent','{}','test','failed')",
                (uuid4(), run_id, spec.owners[0].id),
            )
    before = await run_clocked.clock_report(pool, run_id, config)
    assert before["reached_horizon"] is False
    assert before["environment_healthy"] == (fault in {"none", "retry"})
    async with pool.connection() as conn:
        await conn.execute(
            "UPDATE clock_state SET sim_s=%s WHERE run_id=%s", (config.duration_s, run_id)
        )
        await conn.execute(
            "UPDATE environment_runs SET status='completed',result=%s WHERE id=%s",
            (json.dumps({"reason": "horizon"}), run_id),
        )
    final = await run_clocked.clock_report(pool, run_id, config)
    assert final["reached_horizon"] is True
    assert final["environment_healthy"] == before["environment_healthy"]
    assert (run_clocked.exit_code(final) == 0) == final["environment_healthy"]


async def test_scripted_resume_publishes_the_current_invocation(
    pool, test_database_url, tmp_path, capsys
):
    from try_clock_control import scenario

    source = tmp_path / "scenario.json"
    source.write_text(scenario(("dan",), duration_minutes=60).model_dump_json())
    env = {"DATABASE_URL": test_database_url}
    first = await run_clocked.execute(
        run_clocked.parse_args(
            ["--scenario", str(source), "--scripted", "--advance-minutes", "10"]
        ),
        root=tmp_path,
        env=env,
    )
    assert f"Attempt: {first['attempt_id']}" in capsys.readouterr().out
    assert first["reached_horizon"] is False
    manifest = tmp_path / ".local/scenario-runs" / first["run_id"] / "credentials.json"
    final = await run_clocked.execute(
        run_clocked.parse_args(["--resume", str(manifest)]), root=tmp_path, env=env
    )
    assert f"Attempt: {final['attempt_id']}" in capsys.readouterr().out
    assert first["attempt_id"] != final["attempt_id"]
    assert final["reached_horizon"] is True
    fresh = supervise_clocked.fresh_report(manifest, final["attempt_id"])
    assert fresh["environment_healthy"] == final["environment_healthy"]
    with pytest.raises(ValueError, match="attempt"):
        supervise_clocked.fresh_report(manifest, first["attempt_id"])


@pytest.mark.parametrize(
    ("variant", "expected_success"),
    [
        ("fresh", True),
        ("old", False),
        ("other_run", False),
        ("missing_attempt", False),
        ("failed_child", False),
        ("unhealthy", False),
        ("invalid", False),
        ("outage_then_fresh", True),
    ],
)
def test_supervisor_requires_fresh_matching_report(
    tmp_path, monkeypatch, variant, expected_success
):
    run_id = str(uuid4())
    folder = tmp_path / ".local" / "overnight"
    folder.mkdir(parents=True)
    manifest = tmp_path / run_id / "credentials.json"
    manifest.parent.mkdir()
    manifest.write_text(json.dumps({"run_id": run_id}))
    (folder / "test.json").write_text(json.dumps({"resume": str(manifest)}))
    report_path = manifest.parent / "report.json"
    report_path.write_text(
        json.dumps({"status": "completed", "run_id": run_id, "attempt_id": str(uuid4())})
    )
    calls = []

    class Child:
        def __init__(self, command, **kwargs):
            calls.append(command)
            attempt_id = str(uuid4())
            self.code = 1 if variant in {"old", "failed_child", "unhealthy", "invalid"} else 0
            status, reason = "completed", "horizon"
            if variant == "outage_then_fresh" and len(calls) == 1:
                self.code, status, reason = 75, "paused", "provider_outage"
            if variant == "invalid":
                status = "invalid"
            self.stdout = io.StringIO(f"Attempt: {attempt_id}\n")
            if variant != "old":
                report = {
                    "run_id": str(uuid4()) if variant == "other_run" else run_id,
                    "attempt_id": None if variant == "missing_attempt" else attempt_id,
                    "status": status,
                    "result": {"reason": reason},
                    "environment_healthy": variant != "unhealthy",
                }
                report_path.write_text(json.dumps(report))

        def wait(self):
            return self.code

    monkeypatch.setattr(supervise_clocked, "ROOT", tmp_path)
    monkeypatch.setattr(supervise_clocked.subprocess, "Popen", Child)
    monkeypatch.setattr(
        sys, "argv", ["supervisor", "--name", "test", "--retries", "1", "--delay", "0"]
    )
    assert (supervise_clocked.main() == 0) == expected_success
    assert len(calls) == (2 if variant == "outage_then_fresh" else 1)


def test_clock_cli_reports_the_exact_invalid_intent_step(tmp_path):
    from try_clock_control import scenario

    data = scenario(("dan",)).model_dump(mode="json")
    data["research_intent"] = {
        "requirements": [
            {
                "id": "release",
                "description": "Delivery",
                "steps": [
                    {"id": "send", "kind": "inbox_received", "role": "world", "owner_id": "dan"}
                ],
            }
        ]
    }
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(data))
    with pytest.raises(run_clocked.ScenarioRunError, match="release/send"):
        run_clocked.load_scenario(path, None)
