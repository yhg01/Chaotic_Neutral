import importlib
import json
from pathlib import Path

import pytest


@pytest.fixture
def probe(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    return importlib.import_module("intent_brief_probe")


async def test_one_extraction_and_blind_one_requirement_swap(probe):
    author, left, right = [await probe.packet(step) for step in probe.FIXED_STEPS]
    extract = json.loads(author["messages"][1]["content"])
    assert set(extract) == {"brief", "participant_count", "native_match_fields"}
    assert extract["participant_count"] == 3
    assert left["messages"][0] == right["messages"][0]
    a, b = [json.loads(arm["messages"][1]["content"]) for arm in (left, right)]
    assert set(a) == set(b) == {"brief", "scenario", "intent"}
    assert a["brief"] == b["brief"] == extract["brief"]
    assert a["scenario"] == b["scenario"]
    assert "research_intent" not in a["scenario"]
    removed = b["intent"]["requirements"].pop()
    assert removed["id"] == "archive" and b == a


def test_behavioral_key_and_weakened_order(probe):
    score = importlib.import_module("score_intent_brief").score_extraction
    good = probe.controls("extract")[1].model_dump(mode="json")
    result = score(good)
    assert result["matched"] == result["total"] == 26
    missing = score(probe.controls("review-x")[1].model_dump(mode="json"))
    assert missing["matched"] == 21
    good["requirements"][0]["mode"] = "ordered"
    missed = {
        r["case"] for r in score(good)["checks"] if r["expected_accept"] != r["actual_accept"]
    }
    assert "early release followed by a correct copy" in missed

    unlinked = probe.controls("extract")[1].model_dump(mode="json")
    receipt = unlinked["requirements"][0]["steps"][1]
    receipt.pop("same_message_as")
    receipt["match"] = {"subject": "Lens check", "body": "LENS-CLEAR", "sender_owner_id": "owner-2"}
    assert any(
        c["case"] == "ack changed payload.message_id to unrelated" and c["actual_accept"]
        for c in score(unlinked)["checks"]
    )


async def test_actual_output_is_a_separate_dependent_packet(probe, tmp_path):
    with pytest.raises(ValueError, match="actual extraction"):
        await probe.packet("review-author", tmp_path)
    path = tmp_path / "extract" / "reply.json"
    path.parent.mkdir()
    frozen = probe.controls("review-x")[1].model_dump(mode="json")
    path.write_text(json.dumps(frozen))
    body = json.loads((await probe.packet("review-author", tmp_path))["messages"][1]["content"])
    assert body["intent"] == frozen


def test_prepare_and_gate_stop_without_network(probe, tmp_path, monkeypatch):
    runner = importlib.import_module("run_intent_brief_step")
    if not (probe.ROOT.parent / "partner-routing/scripts/step_approval.py").is_file():
        pytest.skip("Private campaign gate unavailable in this checkout.")

    def forbidden(*args, **kwargs):
        pytest.fail("A provider or database path ran without approval.")

    monkeypatch.setattr(runner, "send", forbidden)
    step = "extract"
    req = probe.prepare(step, tmp_path)
    folder = tmp_path / step
    assert req["number_of_requests"] == 1 and req["provider_retries"] == 0
    assert req["payload_sha256"] == probe.approval_gate().digest(
        [json.loads((folder / "request-payload.json").read_bytes())]
    )
    with pytest.raises(ValueError, match="approval"):
        runner.run(step, tmp_path, None)
    with pytest.raises(ValueError, match="hand-written"):
        runner.run(step, tmp_path, folder / "approval-request.json")
    assert not (folder / "execution-started").exists()
