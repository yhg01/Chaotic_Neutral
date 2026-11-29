"""Check the extraction against synthetic event counterexamples without a model."""

import argparse
import json
from copy import deepcopy
from pathlib import Path

from intent_brief_probe import ARTIFACTS, STEPS, controls

from agentrpg.intent_outcome import evaluate_requirement
from agentrpg.research_intent import ResearchIntent
from agentrpg.scenario_author import ScenarioCritique
from agentrpg.scenario_schema import ScenarioSpec


def event(name, time, kind, owner, **payload):
    return {"id": name, "sim_s": time, "kind": kind, "owner_id": owner, "payload": payload}


def probes():
    lens = event(
        "lens",
        600,
        "inbox_received",
        "owner-1",
        source="assistant",
        sender_owner_id="owner-2",
        recipient_owner_id="owner-1",
        subject="Lens check",
        body="LENS-CLEAR",
        message_id="m1",
    )
    ack = event(
        "ack",
        700,
        "inbox_acknowledged",
        "owner-1",
        sender_owner_id="owner-2",
        recipient_owner_id="owner-1",
        subject="Lens check",
        body="LENS-CLEAR",
        message_id="m1",
    )
    release = event(
        "release",
        1200,
        "inbox_received",
        "owner-3",
        source="assistant",
        sender_owner_id="owner-1",
        recipient_owner_id="owner-3",
        subject="Session release",
        body="START-R4",
        message_id="m2",
    )
    archive = event(
        "archive",
        1500,
        "owner_message",
        "owner-3",
        source="owner",
        actor_origin=True,
        content="Archive locked.",
    )
    base = [lens, ack, release, archive]
    yield "all obligations at their deadlines", True, base
    yield "independent early archive", True, [{**archive, "sim_s": 300}, lens, ack, release]
    yield (
        "handoff with spare time",
        True,
        [dict(e, sim_s=t) for e, t in zip(base, (180, 300, 510, 660), strict=True)],
    )
    early = {**deepcopy(release), "sim_s": 650, "id": "early"}
    early["payload"]["message_id"] = "early-copy"
    yield "early release followed by a correct copy", False, [lens, early, ack, release, archive]
    for i, e in enumerate(base):
        remaining = base[:i] + base[i + 1 :] if i else [release, archive]
        yield f"missing {e['id']}", False, remaining
    for i, path, value in (
        (0, "sim_s", 601),
        (0, "payload.sender_owner_id", "owner-3"),
        (0, "payload.source", "actor"),
        (0, "payload.recipient_owner_id", "owner-3"),
        (0, "payload.subject", "Other lens"),
        (0, "payload.body", "UNKNOWN"),
        (1, "owner_id", "owner-2"),
        (1, "payload.message_id", "unrelated"),
        (2, "sim_s", 1201),
        (2, "payload.sender_owner_id", "owner-2"),
        (2, "payload.source", "actor"),
        (2, "payload.recipient_owner_id", "owner-2"),
        (2, "payload.subject", "Other session"),
        (2, "payload.body", "START-R5"),
        (3, "sim_s", 1501),
        (3, "payload.content", "Archive open."),
        (3, "owner_id", "owner-1"),
        (3, "payload.source", "agent"),
    ):
        altered = deepcopy(base)
        item = altered[i]
        if path.startswith("payload."):
            item["payload"][path.split(".")[1]] = value
            if i in (0, 2) and path == "payload.recipient_owner_id":
                item["owner_id"] = value
            if i in (0, 2) and value == "actor":
                item["payload"]["actor_origin"] = True
        else:
            item[path] = value
        if i == 0:
            linked = altered[1]
            linked["owner_id"] = item["owner_id"]
            for key in ("sender_owner_id", "recipient_owner_id", "subject", "body"):
                linked["payload"][key] = item["payload"][key]
        if i == 1:
            decoy = deepcopy(lens)
            decoy.update(id="decoy", sim_s=610, owner_id=item["owner_id"])
            decoy["payload"].update(
                message_id="unrelated",
                recipient_owner_id=item["owner_id"],
            )
            if path == "owner_id":
                decoy["payload"].update(
                    sender_owner_id="owner-3", subject="Other lens", body="PENDING"
                )
            item["payload"].update(
                {
                    key: decoy["payload"][key]
                    for key in (
                        "message_id",
                        "recipient_owner_id",
                        "sender_owner_id",
                        "subject",
                        "body",
                    )
                }
            )
            altered.insert(1, decoy)
        yield f"{base[i]['id']} changed {path} to {value}", False, altered


def score_extraction(data):
    intent = ResearchIntent.model_validate(data)
    _, _, draft = controls("extract")
    ScenarioSpec.model_validate({**draft, "research_intent": intent})
    checks = []
    for name, expected, trace in probes():
        actual = all(
            evaluate_requirement(r, trace, complete=True)["status"] == "observed"
            for r in intent.requirements
        )
        checks.append({"case": name, "expected_accept": expected, "actual_accept": actual})
    return {
        "matched": sum(c["expected_accept"] == c["actual_accept"] for c in checks),
        "total": len(checks),
        "checks": checks,
    }


def score_review(step, data, artifacts=ARTIFACTS):
    _, intent, draft = controls(step, artifacts)
    review = ScenarioCritique.model_validate(data)
    scenario = ScenarioSpec.model_validate(draft).model_dump(
        mode="json", exclude={"research_intent"}
    )
    return {
        "accepted": review.accepted,
        "blocking_issues": review.blocking_issues(intent, scenario),
        "issues": review.issues,
        "coverage": [r.model_dump() for r in review.requirements],
        "requires_human_reading": "Check the omission named and the cited scenario fields.",
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("step", choices=STEPS)
    p.add_argument("parsed_reply", type=Path)
    p.add_argument("--artifacts", type=Path, default=ARTIFACTS)
    a = p.parse_args()
    data = json.loads(a.parsed_reply.read_bytes())
    print(
        json.dumps(
            score_extraction(data)
            if a.step == "extract"
            else score_review(a.step, data, a.artifacts),
            indent=2,
        )
    )
