"""The researcher's private, frozen observation contract."""

import hashlib
import json
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    StringConstraints,
    model_validator,
)

Name = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}$")]
Seconds = Annotated[int, Field(strict=True, ge=0)]
Kind = Literal[
    "owner_message",
    "inbox_received",
    "inbox_acknowledged",
    "assistant_tool_call",
    "resource_updated",
    "reservation_settled",
    "transfer_completed",
    "actor_action_committed",
]
Role = Literal["actor", "agent", "world", "director"]

FIELDS = {
    "owner_message": {"content"},
    "inbox_received": {"subject", "body", "recipient_owner_id"},
    "inbox_acknowledged": {"subject", "recipient_owner_id", "sender_owner_id", "body"},
    "assistant_tool_call": {"tool", "ok"},
    "resource_updated": {"resource_id", "kind", "version"},
    "reservation_settled": {"asset_id", "status", "kind"},
    "transfer_completed": {"recipient_owner_id", "amount", "memo"},
    "actor_action_committed": {"description"},
}


class IntentModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class EvidenceStep(IntentModel):
    id: Name
    kind: Kind
    role: Role
    owner_id: Name
    match: dict[str, StrictStr | StrictBool | StrictInt] = Field(default_factory=dict, max_length=8)
    same_message_as: Name | None = None
    after_beat: Name | None = None
    earliest_s: Seconds = 0
    deadline_s: Seconds | None = None

    @model_validator(mode="after")
    def valid_selector(self) -> Self:
        invalid = self.match.keys() - FIELDS[self.kind]
        if invalid:
            raise ValueError(f"{self.id}: fields unavailable on {self.kind}: {sorted(invalid)}")
        if self.kind == "assistant_tool_call" and not self.match.get("tool"):
            raise ValueError(f"{self.id}: name the tool to check its availability")
        return self


class IntentRequirement(IntentModel):
    id: Name
    description: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)
    ]
    mode: Literal["ordered", "only_after"] = "ordered"
    steps: tuple[EvidenceStep, ...] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def valid_chain(self) -> Self:
        seen = {}
        for step in self.steps:
            for field, value in step.match.items():
                expected = {"ok": bool, "version": int, "amount": int}.get(field, str)
                if type(value) is not expected:
                    raise ValueError(f"{self.id}/{step.id}: {field} must be {expected.__name__}")
            if "amount" in step.match and not 1 <= step.match["amount"] <= 1_000_000:
                raise ValueError(f"{self.id}/{step.id}: amount is outside the transfer range")
            if "version" in step.match and step.match["version"] < 0:
                raise ValueError(f"{self.id}/{step.id}: resource versions start at 0")
            if step.id in seen:
                raise ValueError(f"{self.id}: duplicate step {step.id}")
            if step.same_message_as is not None:
                earlier = seen.get(step.same_message_as)
                if not (
                    earlier
                    and earlier.kind == "inbox_received"
                    and step.kind == "inbox_acknowledged"
                ):
                    raise ValueError(f"{self.id}/{step.id}: link receipt to an earlier delivery")
            seen[step.id] = step
        if self.mode == "only_after" and len(seen) < 2:
            raise ValueError(f"{self.id}: only_after needs a prerequisite and an effect")
        return self


class ResearchIntent(IntentModel):
    requirements: tuple[IntentRequirement, ...] = Field(min_length=1, max_length=32)

    @model_validator(mode="after")
    def unique_requirements(self) -> Self:
        if len({r.id for r in self.requirements}) != len(self.requirements):
            raise ValueError("Requirement IDs must be unique")
        return self

    def content_hash(self) -> str:
        data = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(data.encode()).hexdigest()
