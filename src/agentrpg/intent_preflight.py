"""Reject native evidence chains with impossible participants, channels or timing."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from agentrpg.agent_surface import NATURAL, tool_name
from agentrpg.agent_tools import BOARD_TOOLS, DIRECT_BOARD_TOOLS
from agentrpg.clock import ClockConfig, parse_at, price_actor, price_tool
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
        if step.owner_id != resource.owner_id and not (
            step.owner_id in resource.shared_owner_ids
            and resource.shared_can_edit
            and match.get("kind", "update") == "update"
        ):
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


@dataclass(frozen=True)
class _ToolStamp:
    tool: str
    first_step: int
    next_s: int
    event_kind: str


def _process_bound(
    step: EvidenceStep,
    lower: int,
    config: ClockConfig,
    last_tool: dict[str, _ToolStamp],
    prior_deadlines: list[int],
) -> int:
    if step.role == "actor":
        return max(lower, price_actor(0, config))
    if step.role != "agent":
        return lower
    lower = max(lower, config.think_floor_s)
    effects = {
        "inbox_received": "send_mail",
        "inbox_acknowledged": "acknowledge_mail",
        "transfer_completed": "transfer_credits",
    }
    tool = step.match.get("tool") if step.kind == "assistant_tool_call" else effects.get(step.kind)
    if not tool:
        return lower
    first_step = len(prior_deadlines)
    previous = last_tool.get(step.owner_id)
    if previous:
        # Effects precede the call log at the same stamp. One acknowledgement can cover a batch.
        same_call = (
            previous.event_kind != "assistant_tool_call"
            and previous.tool == tool
            and lower <= min(prior_deadlines[previous.first_step :])
            and (
                (step.kind == "assistant_tool_call" and step.match.get("ok", True))
                or (previous.event_kind == step.kind == "inbox_acknowledged")
            )
        )
        if same_call:
            first_step = previous.first_step
        else:
            lower = max(lower, previous.next_s)
    duration = price_tool(tool_name(tool, NATURAL, clocked=True), config)
    last_tool[step.owner_id] = _ToolStamp(tool, first_step, lower + duration, step.kind)
    return lower


def check_research_intent(spec: ScenarioSpec, earliest_windows: dict[str, int]) -> None:
    clock = spec.clock
    owners = {owner.id for owner in spec.owners}
    tools = set(BOARD_TOOLS) | set(ENVIRONMENT_TOOLS)
    epoch = clock.epoch_minutes * 60 if clock else 1
    horizon = clock.duration_minutes * 60 if clock else spec.max_windows - 1
    anchors = {key: win * epoch for key, win in earliest_windows.items()}
    ambiguous = set()
    config = ClockConfig.from_section(clock.model_dump(mode="json"), spec.seed) if clock else None
    if config:
        tools.update(WEB_TOOLS)
        tools.update(DIRECT_BOARD_TOOLS)
        for item in clock.timeline:
            if item.cue:
                if item.id in anchors:
                    ambiguous.add(item.id)
                anchors[item.id] = parse_at(item.at, config.start_at) * 60

    for requirement in spec.research_intent.requirements:
        lower = 0
        previous = {}
        last_tool = {}
        deadlines = []
        for step in requirement.steps:
            try:
                _check_channel(spec, step, owners, tools)
                if step.same_message_as:
                    _check_receipt(step, previous[step.same_message_as])
                if not clock and (step.earliest_s or step.deadline_s is not None):
                    raise ValueError("a seconds-based requirement needs an Event Clock")
                lower = max(lower, step.earliest_s)
                if step.after_beat:
                    if step.after_beat in ambiguous:
                        raise ValueError(
                            f"ambiguous cue ID {step.after_beat!r} in beats and timeline"
                        )
                    if step.after_beat not in anchors:
                        raise ValueError(f"no cue-emitting beat {step.after_beat!r}")
                    lower = max(lower, anchors[step.after_beat])
                if config:
                    lower = _process_bound(step, lower, config, last_tool, deadlines)
                if config and step.kind == "reservation_settled":
                    lower = max(lower, config.think_floor_s)
                    # The last, partial epoch settles at the horizon.
                    boundary = max(1, (lower + epoch - 1) // epoch) * epoch
                    if lower <= horizon:
                        lower = min(horizon, boundary)
                deadline = horizon if step.deadline_s is None else min(step.deadline_s, horizon)
                if lower > deadline:
                    raise ValueError(f"earliest possible time {lower} exceeds limit {deadline}")
            except ValueError as error:
                raise ValueError(f"{requirement.id}/{step.id}: {error}") from None
            deadlines.append(deadline)
            previous[step.id] = step
