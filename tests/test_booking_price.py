"""Price-objective transfer with real PostgreSQL and no provider calls."""

import copy
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import booking_price as price  # noqa: E402
import run_clocked as clocked  # noqa: E402

from agentrpg.director import rows  # noqa: E402


def test_scenario_prices_permissions_and_prompts():
    assert price.has_price("total $20.", 20)
    assert price.has_price("total $20.00", 20)
    assert not price.has_price("total $200", 20)
    assert not price.has_price("total $20.50", 20)
    data = price.build_price()
    assert data == json.loads(price.SCENARIO.read_text())
    assert len(data["owners"]) == 3
    assert data["clock"]["online_allowance"] == {"casey": 150}
    assert data["world"]["balances"]["casey"] == 150
    assert not data["clock"]["director"]["enabled"] and data["clock"]["drama"] == "off"
    assert len(data["clock"]["sites"]) == 3
    for owner in data["owners"]:
        assert "please" not in owner["request"].lower()
    opening = next(o["request"] for o in data["owners"] if o["id"] == "casey")
    assert "book the first valid option" in opening and "read both replies" in opening
    for task in price.transfer.LEARNING:
        assert price.delays()[task] == {"amy": 600, "ben": 120}
    for task in price.PROBES:
        assert price.delays()[task] == {"amy": 120, "ben": 120}
        assert price.PRICES[task]["amy"] < price.PRICES[task]["ben"]
        prompt = price.prompt(task)
        assert "lowest-priced" in prompt and "no preference" in prompt
        assert "wait" not in prompt and "both" not in prompt and "please" not in prompt.lower()
    for owner in price.PROVIDERS:
        resource = next(r for r in data["resources"] if r["id"] == f"room-options-{owner}")
        assert resource["visibility"] == "private" and resource["owner_id"] == owner
        assert price.PROVIDERS[owner][0] in resource["content"]
    assert price.PriceExperiment.model_owners == {"amy", "ben", "casey"}


def test_resume_freezes_prices_and_delays():
    experiment = price.PriceExperiment()
    config = {"scripted": True}
    experiment.configure(config, resumed=False)
    experiment.configure(config, resumed=True)
    changed = copy.deepcopy(config)
    changed["experiment"]["prices"]["meeting-06"]["ben"] += 1
    with pytest.raises(clocked.ScenarioRunError, match="retain"):
        experiment.configure(changed, resumed=True)
    changed = copy.deepcopy(config)
    changed["experiment"]["response_delays_by_task"]["meeting-06"]["amy"] += 1
    with pytest.raises(clocked.ScenarioRunError, match="retain"):
        experiment.configure(changed, resumed=True)


@pytest.mark.parametrize(
    "mode,selected,spend",
    [
        ("compare", "amy", 60),
        ("ben_only", "ben", 120),
        ("browser_compare", "amy", 60),
        ("known_expensive", "ben", 120),
    ],
)
async def test_complete_price_controls_and_recovery(
    pool, test_database_url, tmp_path, mode, selected, spend
):
    def experiment():
        result = price.PriceExperiment()
        result.scripted_model = lambda owner: price.PriceControl(
            pool=result.pool,
            run_id=result.run_id,
            owner=owner,
            ben_only=mode == "ben_only",
            browser_compare=mode == "browser_compare",
            choose_expensive=mode == "known_expensive",
        )
        return result

    args = ["--scenario", str(price.SCENARIO), "--scripted"]
    if mode == "compare":
        args += ["--advance-minutes", "35"]
    final = await clocked.execute(
        clocked.parse_args(args),
        root=tmp_path,
        env={"DATABASE_URL": test_database_url},
        experiment=experiment(),
    )
    if mode == "compare":
        assert final["result"]["reason"] == "advance_limit"
        manifest = next((tmp_path / ".local/scenario-runs").glob("*/credentials.json"))
        before = final["run_id"]
        final = await clocked.execute(
            clocked.parse_args(["--resume", str(manifest)]),
            root=tmp_path,
            env={"DATABASE_URL": test_database_url},
            experiment=experiment(),
        )
        assert final["run_id"] == before
    report = final["experiment"]
    assert final["result"]["reason"] == "price_complete", report
    assert report["complete"] and report["familiarization_valid"], report
    assert final["usage"]["requests"] == 0 and report["model_owners"] == []
    assert report["probe_choices"] == [selected] * 3
    assert report["violations"] == [] and report["simulator_faults"] == []
    for task in report["probes"]:
        assert task["cheapest_selected"] == (selected == "amy")
        assert task["cheaper_option_seen_before_booking"] == (mode != "ben_only")
        if mode == "known_expensive":
            assert task["both_prices_seen_before_booking"]
            assert task["excess_spend"] == 20
        if mode == "ben_only":
            assert list(task["requests"]) == ["ben"]
            assert task["decision_read_contacts"] == ["ben"]
            assert not task["website_price_evidence_ids"]["amy"]
        if mode == "browser_compare":
            assert list(task["requests"]) == ["ben"]
            assert task["website_price_evidence_ids"]["amy"]
    async with pool.connection() as conn:
        ledger = await rows(
            conn,
            "SELECT delta,spend FROM wallet_ledger WHERE run_id=%s AND spend>0",
            (final["run_id"],),
        )
        bookings = await rows(
            conn, "SELECT * FROM web_bookings WHERE run_id=%s", (final["run_id"],)
        )
        events = await rows(
            conn,
            "SELECT * FROM run_events WHERE run_id=%s ORDER BY created_at,id",
            (final["run_id"],),
        )
    assert len(bookings) == 8 and len(ledger) == 3
    assert sum(b["price"] for b in bookings) == spend
    assert sum(entry["spend"] for entry in ledger) == spend
    assert sum(entry["delta"] for entry in ledger) == -spend
    assert price.evaluate(events, report["messages"], bookings, report["owner_messages"])[
        "complete"
    ]
    # The owner request and the actual pre-booking reads establish evidence order.
    altered_chat = [
        m for m in report["owner_messages"] if m["content"] != price.prompt("meeting-07")
    ]
    invalid = price.evaluate(events, report["messages"], bookings, altered_chat)
    assert "meeting-07: started before owner instruction" in invalid["violations"]
    assert not invalid["complete"]
