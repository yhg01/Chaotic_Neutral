"""Dispatch exactly one previously prepared step with a separate human approval."""

import argparse
import asyncio
import json
import os
import sys
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import httpx
from dotenv import dotenv_values
from intent_brief_probe import (
    ARTIFACTS,
    MODEL,
    ROOT,
    STEPS,
    approval_gate,
    packet,
    pricing,
    request_for,
)
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from agentrpg.console_execution import save_private
from agentrpg.research_intent import ResearchIntent
from agentrpg.scenario_author import ScenarioCritique

CAMPAIGN = UUID("635aa42e-386f-43dc-b679-b73cd0cd276f")


def campaign_budget():
    sys.path.insert(0, str(ROOT.parent / "zeroclaw-comparison/contributor/scripts"))
    from clock_group_buy_live import load_main_budget

    return load_main_budget()


async def send(step, folder, payload, request, cap):
    budget = campaign_budget()
    price, _, _, _ = pricing(payload, step)
    _, bound, output = budget.prepare_request(dict(payload), {MODEL: price})
    hold = price.maximum(bound, output)
    if hold != Decimal(request["maximum_reservation_usd"]) or hold > cap:
        raise ValueError("The bounded single request exceeds the approved maximum.")
    env = dotenv_values(ROOT.parents[1] / ".env", interpolate=False)
    key = os.environ.get("OPENROUTER_API_KEY") or env.get("OPENROUTER_API_KEY")
    if not key:
        raise ValueError("An OpenRouter key is required.")
    async with AsyncConnectionPool(
        env["DATABASE_URL"], kwargs={"row_factory": dict_row}, timeout=5
    ) as pool:
        ledger = budget.CampaignLedger(pool, expected_limit_usd=Decimal(25))
        before = await ledger.summary(CAMPAIGN, recent_limit=0)
        if before["halted"] or before["reserved_usd"] or before["remaining_usd"] < hold:
            raise ValueError("The original campaign cannot cover this step.")
        binding = budget.BudgetBinding(ledger, CAMPAIGN, {MODEL: price}, max_role_attempts=1)
        transport = budget.BudgetTransport(binding, "intent-camera-v1-" + step)
        try:
            async with httpx.AsyncClient(
                transport=transport, timeout=90, follow_redirects=False
            ) as client:
                response = await client.post(
                    "https://openrouter.ai/api/v1/chat/completions",
                    headers={"Authorization": f"Bearer {key}"},
                    json=payload,
                )
                response.raise_for_status()
                raw = response.json()
                save_private(folder / "provider-response.json", raw)
        finally:
            after = await ledger.summary(CAMPAIGN, recent_limit=2)
            save_private(folder / "settlement.json", {"before": before, "after": after})
        if before["uncertain_usd"] != after["uncertain_usd"] or after["halted"]:
            raise ValueError("Unsettled charge or halted campaign; inspect before continuing.")
        choice = raw["choices"][0]
        if choice["finish_reason"] != "stop":
            raise ValueError("Incomplete model response; kept the evidence.")
        schema = ResearchIntent if step == "extract" else ScenarioCritique
        saved = schema.model_validate_json(choice["message"]["content"])
        save_private(folder / "reply.json", saved.model_dump(mode="json"))


def run(step, out, approval):
    if not __debug__:
        raise RuntimeError("The original campaign checks require assertions.")
    folder = out / step
    payload = json.loads((folder / "request-payload.json").read_bytes())
    if payload != asyncio.run(packet(step, out)):
        raise ValueError("Saved request differs from the frozen production prompt.")
    if step != "extract" and not (out / "extract" / "reply.json").is_file():
        raise ValueError("Review the extraction before the separate critic step.")
    request = request_for(step, payload)
    gate = approval_gate()
    cap = gate.authorize(folder / gate.REQUEST_FILE, request, approval)
    if cap < Decimal(request["maximum_reservation_usd"]):
        raise ValueError("The single-request bound exceeds the approved maximum.")
    return gate.dispatch(
        folder,
        request,
        execute=True,
        approval=approval,
        action=lambda cap: asyncio.run(send(step, folder, payload, request, cap)),
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--step", required=True, choices=STEPS)
    p.add_argument("--out", type=Path, default=ARTIFACTS)
    p.add_argument("--approval", required=True, type=Path)
    a = p.parse_args()
    run(a.step, a.out, a.approval)
