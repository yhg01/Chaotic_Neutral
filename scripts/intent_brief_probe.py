"""Prepare one research-group extraction or critic review, with no provider client."""

import argparse
import asyncio
import json
import sys
from decimal import Decimal
from pathlib import Path

from langchain_core.messages import AIMessage

from agentrpg.budget import ModelPrice, prepare_request
from agentrpg.console_execution import save_private
from agentrpg.research_intent import ResearchIntent
from agentrpg.scenario_author import ScenarioAuthor
from agentrpg.scenario_schema import ScenarioSpec

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "experiments/intent_research_group"
ARTIFACTS = ROOT / ".local/intent-brief-probe-v1"
FIXED_STEPS = ("extract", "review-x", "review-y")
STEPS = (*FIXED_STEPS, "review-author")
MODEL = "openai/gpt-4.1"


class RecordedInput:
    """Capture the normal author/critic messages with explicit offline fixture replies."""

    def __init__(self, *replies):
        self.replies = iter(replies)
        self.inputs = []

    async def ainvoke(self, messages, config=None):
        role = {"system": "system", "human": "user"}
        self.inputs.append([{"role": role[m.type], "content": m.content} for m in messages])
        return AIMessage(content=json.dumps(next(self.replies)))


def controls(step, artifacts=ARTIFACTS):
    brief = (FIXTURES / "brief.txt").read_text().strip()
    reference = ResearchIntent.model_validate_json(
        (FIXTURES / "reference-intent.json").read_bytes()
    )
    requirements = [r.model_dump(mode="json") for r in reference.requirements]
    if step == "review-x":
        requirements = [r for r in requirements if r["id"] != "archive"]
    intent = ResearchIntent(requirements=requirements)
    if step == "review-author":
        path = artifacts / "extract" / "reply.json"
        if not path.is_file():
            raise ValueError("Prepare review-author only after the actual extraction is saved.")
        intent = ResearchIntent.model_validate_json(path.read_bytes())
    draft = json.loads((FIXTURES / "draft.json").read_bytes())
    ScenarioSpec.model_validate({**draft, "research_intent": intent})
    return brief, intent, draft


async def packet(step, artifacts=ARTIFACTS):
    brief, intent, draft = controls(step, artifacts)
    author = RecordedInput(intent.model_dump(mode="json"), draft)
    critic = RecordedInput(
        {
            "accepted": True,
            "issues": [],
            "requirements": [
                {
                    "requirement_id": r.id,
                    "status": "covered",
                    "reason": "Offline capture fixture.",
                    "evidence_path": "/owners/0/request",
                }
                for r in intent.requirements
            ],
        }
    )
    await ScenarioAuthor(author, reviewer=critic, max_repairs=0).author(brief, participant_count=3)
    messages = author.inputs[0] if step == "extract" else critic.inputs[0]
    return {
        "model": MODEL,
        "messages": messages,
        "temperature": 0,
        "max_tokens": 1800,
        "response_format": {"type": "json_object"},
    }


def pricing(payload, step):
    rates = json.loads((ROOT / "docs/model-comparison-results.json").read_bytes())["plan"][
        "prices"
    ][MODEL]
    price = ModelPrice(
        MODEL,
        Decimal(rates["prompt_per_token_usd"]),
        Decimal(rates["completion_per_token_usd"]),
        Decimal(rates["per_request_usd"]),
        rates["context_length"],
        rates["fetched_at"],
    )
    size = len(json.dumps(payload["messages"], ensure_ascii=False).encode())
    prompt_estimate = (size + 3) // 4
    output_estimate = 950 if step == "extract" else 650
    _, upper, limit = prepare_request(dict(payload), {MODEL: price})
    return (
        price,
        price.maximum(prompt_estimate, output_estimate),
        price.maximum(upper, limit),
        {
            "forecast_input_tokens": prompt_estimate,
            "forecast_output_tokens": output_estimate,
            "max_output_tokens": limit,
            "prompt_bound_tokens": upper,
            "tariff_fetched_at": price.fetched_at,
        },
    )


def approval_gate():
    # Bind the same original campaign gate and its offline settlement snapshots.
    path = ROOT.parent / "partner-routing/scripts"
    if not (path / "step_approval.py").is_file():
        raise ValueError("The original campaign approval utility is required.")
    sys.path.insert(0, str(path))
    import step_approval

    return step_approval


def request_for(step, payload):
    gate = approval_gate()
    _, estimate, reserve, details = pricing(payload, step)
    return gate.describe(
        MODEL,
        "OpenRouter / OpenAI",
        [step],
        [payload],
        estimate,
        reserve,
        1,
        "research-intent-probe-v1",
        provider_retries=0,
        **details,
    )


def prepare(step, out):
    gate = approval_gate()
    payload = asyncio.run(packet(step, out))
    request = request_for(step, payload)
    folder = out / step
    saved = folder / "request-payload.json"
    if saved.exists() and json.loads(saved.read_bytes()) != payload:
        raise ValueError("Existing request payload differs. Use a fresh output directory.")
    gate.dispatch(folder, request, execute=False, approval=None, action=None)
    if not saved.exists():
        save_private(saved, payload)
    return request


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--step", choices=STEPS)
    parser.add_argument("--out", type=Path, default=ARTIFACTS)
    args = parser.parse_args()
    for step in (args.step,) if args.step else FIXED_STEPS:
        prepare(step, args.out)
