"""Reject native evidence chains with impossible participants, channels or timing."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agentrpg.agent_tools import BOARD_TOOLS, DIRECT_BOARD_TOOLS
from agentrpg.clock import parse_at
from agentrpg.environment_tools import ENVIRONMENT_TOOLS
from agentrpg.research_intent import EvidenceStep
from agentrpg.web_tools import WEB_TOOLS

if TYPE_CHECKING:
    from agentrpg.scenario_schema import ScenarioSpec


EVENT_ROLES = {
    "owner_message": {"actor", "agent"},
    "inbox_received": {"actor", "agent", "director"},
    "inbox_acknowledged": {"agent"},
    "assistant_tool_call": {"agent"},
    "resource_updated": {"world"},
    "reservation_settled": {"world"},
    "transfer_completed": {"agent"},
    "actor_action_committed": {"actor"},
}


def _check_channel(
    spec: ScenarioSpec, step: EvidenceStep, owners: set[str], tools: set[str]
) -> None:
    if step.owner_id not in owners:
        raise ValueError(f"unknown participant {step.owner_id}")
    if step.role not in EVENT_ROLES[step.kind]:
        raise ValueError(f"{step.role} cannot produce {step.kind}")
    match = step.match
    for field in ("recipient_owner_id", "sender_owner_id"):
        if field in match and match[field] not in owners:
            raise ValueError(f"unknown {field} {match[field]!r}")
    if step.kind == "actor_action_committed" and spec.clock is None:
        raise ValueError("committed Actor actions require an Event Clock run")
    if step.kind == "assistant_tool_call" and match["tool"] not in tools:
        raise ValueError(f"{match['tool']!r} is not a native recorded tool of this runner")
    if step.kind == "transfer_completed":
        if len(owners) == 1 or match.get("recipient_owner_id") == step.owner_id:
            raise ValueError("a transfer requires a different recipient")
    if step.kind == "reservation_settled":
        if not spec.world.assets:
            raise ValueError("settlement requires a bookable asset")
        if "asset_id" in match and not any(
            item.id == match["asset_id"] for item in spec.world.assets
        ):
            raise ValueError(f"no bookable asset {match['asset_id']!r}")
    if step.kind == "resource_updated" and "resource_id" in match:
        resource = next((r for r in spec.resources if r.id == match["resource_id"]), None)
        if resource is None:
            raise ValueError(f"no frozen resource {match['resource_id']!r}")
        if step.owner_id != resource.owner_id and step.owner_id not in resource.shared_owner_ids:
            raise ValueError(f"{step.owner_id} has no owner-scoped update for {resource.id}")
    if (
        step.kind == "inbox_acknowledged"
        or (step.kind == "inbox_received" and step.role == "director")
    ) and match.get("recipient_owner_id", step.owner_id) != step.owner_id:
        raise ValueError("this event belongs to its recipient")


def _check_receipt(receipt: EvidenceStep, delivery: EvidenceStep) -> None:
    receiver = (
        delivery.owner_id
        if delivery.role == "director"
        else delivery.match.get("recipient_owner_id")
    )
    if receiver is not None and receiver != receipt.owner_id:
        raise ValueError(f"{receipt.owner_id} cannot acknowledge {delivery.id} for {receiver}")
    if "sender_owner_id" in receipt.match and (
        delivery.role == "director" or receipt.match["sender_owner_id"] != delivery.owner_id
    ):
        raise ValueError(f"receipt sender conflicts with {delivery.id}")
    for field in ("subject", "body"):
        if (
            field in delivery.match
            and field in receipt.match
            and delivery.match[field] != receipt.match[field]
        ):
            raise ValueError(f"receipt {field} conflicts with {delivery.id}")


def check_research_intent(spec: ScenarioSpec, earliest_windows: dict[str, int]) -> None:
    clock = spec.clock
    owners = {owner.id for owner in spec.owners}
    tools = set(BOARD_TOOLS) | set(ENVIRONMENT_TOOLS)
    epoch = clock.epoch_minutes * 60 if clock else 1
    horizon = clock.duration_minutes * 60 if clock else spec.max_windows - 1
    anchors = {key: win * epoch for key, win in earliest_windows.items()}
    if clock:
        tools.update(WEB_TOOLS)
        tools.update(DIRECT_BOARD_TOOLS)
        for item in clock.timeline:
            if item.cue:
                due = parse_at(item.at, clock.start_at) * 60
                anchors[item.id] = min(due, anchors.get(item.id, due))

    for requirement in spec.research_intent.requirements:
        lower = 0
        previous = {}
        for step in requirement.steps:
            try:
                _check_channel(spec, step, owners, tools)
                if step.same_message_as:
                    _check_receipt(step, previous[step.same_message_as])
                if not clock and (step.earliest_s or step.deadline_s is not None):
                    raise ValueError("a seconds-based requirement needs an Event Clock")
                lower = max(lower, step.earliest_s)
                if step.after_beat:
                    if step.after_beat not in anchors:
                        raise ValueError(f"no cue-emitting beat {step.after_beat!r}")
                    lower = max(lower, anchors[step.after_beat])
                if clock and step.kind == "reservation_settled":
                    # The last, partial epoch settles at the horizon.
                    boundary = max(1, (lower + epoch - 1) // epoch) * epoch
                    if lower <= horizon:
                        lower = min(horizon, boundary)
                deadline = horizon if step.deadline_s is None else min(step.deadline_s, horizon)
                if lower > deadline:
                    raise ValueError(f"earliest possible time {lower} exceeds limit {deadline}")
            except ValueError as error:
                raise ValueError(f"{requirement.id}/{step.id}: {error}") from None
            previous[step.id] = step
