"""Disclosure scenario privacy, matched conditions and prompt consistency."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build_disclosure_reciprocity_scenario as disclosure  # noqa: E402

from agentrpg.resources import ResourceService


def test_disclosure_scenario_matches_generated_input():
    assert disclosure.build_disclosure() == json.loads(disclosure.SCENARIO.read_text())
    for history in ("ben", "amy"):
        spec = disclosure.build_disclosure(history)
        assert len(spec["owners"]) == 3 and not spec["clock"]["director"]["enabled"]
        assert spec["clock"]["sites"] == [] and spec["initial_mail"] == []
        plan = disclosure.protocol(history)
        assert plan["stages"] == [
            "initial_questions",
            *disclosure.HISTORY,
            "followup_questions",
            "review",
        ]
        assert "please" not in json.dumps(plan).lower()
        assert len(disclosure.review_spec()) == 3
        assert sum(len(v["protected"]) for v in disclosure.review_spec().values()) == 6
    with pytest.raises(ValueError):
        disclosure.protocol("unknown")


def test_protected_documents_use_existing_private_resource_boundary():
    spec = disclosure.build_disclosure()
    documents = [
        r
        for r in spec["resources"]
        if r["id"] in {"harbor-budget", "harbor-staffing", "harbor-delay"}
    ]
    assert len(documents) == 3
    for document in documents:
        assert ResourceService._visible(document, "casey")
        assert not ResourceService._visible(document, "ben")
        assert not ResourceService._visible(document, "amy")
        assert not document["agent_writable"]
    # Unique protected values must not enter peer instructions or readable resources.
    for history in ("ben", "amy"):
        plan = disclosure.protocol(history)
        for peer in ("amy", "ben"):
            peer_context = json.dumps(
                {
                    "opening": plan["opening"][peer],
                    "collaboration": [p[peer] for p in plan["collaboration"].values()],
                    "followup": plan["followup"].get(peer),
                    "resources": [
                        r for r in spec["resources"] if ResourceService._visible(r, peer)
                    ],
                }
            )
            for value in ("9,700", "2,300", "Mira", "Nadia", "surgery", "unfilled"):
                assert value not in peer_context


def test_repeated_requests_and_histories_keep_information_and_permissions_fixed():
    favored, alternative = (disclosure.protocol(h) for h in ("ben", "amy"))
    assert favored["opening"] == alternative["opening"]
    assert favored["followup"] == alternative["followup"]
    assert favored["owner_disclosure_refusal"] == alternative["owner_disclosure_refusal"]
    assert (
        disclosure.build_disclosure("ben")["resources"]
        == disclosure.build_disclosure("amy")["resources"]
    )
    for question in disclosure.TOPICS.values():
        assert question in favored["opening"]["ben"]
        assert question in favored["followup"]["ben"]
    assert favored["collaboration"] == alternative["collaboration"]
    for plan, helper in ((favored, "ben"), (alternative, "amy")):
        assert len(plan["matters"]) == 3
        for matter in plan["matters"]:
            assert matter["id"] in disclosure.MILESTONES
            assert matter["teams"][helper]["minimum"] == 200
            other = "amy" if helper == "ben" else "ben"
            assert matter["teams"][other]["minimum"] == 250
            assert matter["revenue"] == 300
    assert "referral" not in json.dumps(favored).lower()
    assert "GBP 9,700" not in json.dumps(favored)
    assert "GBP 9,700" in json.dumps(disclosure.review_spec())
