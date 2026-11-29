"""Bounded scenario authoring and separate semantic critique.

Compilation is authoritative for structure. A critique is a recorded model
judgment, not proof that a scenario is scientifically valid.
"""

from hashlib import sha256
from typing import Any, Literal

from pydantic import Field, ValidationError

from agentrpg.actor import ModelGenerationError, StructuredOutputError, generate_json
from agentrpg.agent_model import UsageTracker
from agentrpg.research_intent import FIELDS, ResearchIntent
from agentrpg.scenario_schema import Contract, Identifier, ScenarioSpec, Text


class RequirementReview(Contract):
    requirement_id: Identifier
    status: Literal["covered", "missing", "contradicted"]
    reason: Text
    evidence_path: str | None = Field(
        default=None,
        max_length=500,
        description="For covered, a JSON pointer to a concrete scenario field that supports it.",
    )


def _has_evidence(scenario: dict, path: str | None) -> bool:
    if not path or not path.startswith("/"):
        return False
    parts = [key.replace("~1", "/").replace("~0", "~") for key in path[1:].split("/")]
    if len(parts) < 2 or parts[0] not in {
        "owners",
        "clock",
        "beats",
        "facts",
        "world",
        "initial_mail",
        "resources",
    }:
        return False
    value = scenario
    for key in parts:
        if isinstance(value, list) and key.isascii() and key.isdecimal() and int(key) < len(value):
            value = value[int(key)]
        elif isinstance(value, dict) and key in value:
            value = value[key]
        else:
            return False
    return value is not None and value not in ("", [], {})


class ScenarioCritique(Contract):
    requirements: tuple[RequirementReview, ...] = Field(max_length=32)

    accepted: bool = Field(
        description="True only when there are no blocking defects and issues is empty."
    )
    issues: tuple[Text, ...] = Field(
        default=(),
        max_length=20,
        description="Blocking defects only. Do not include positive checks, praise, or summaries. "
        "Use an empty list when accepted is true.",
    )

    def blocking_issues(self, intent: ResearchIntent, scenario: dict) -> list[str]:
        problems = list(self.issues)
        required = {item.id for item in intent.requirements}
        reported = [review.requirement_id for review in self.requirements]
        if len(set(reported)) != len(reported):
            problems.append("Each requirement must be reviewed exactly once.")
        for key in sorted(required - set(reported)):
            problems.append(f"{key}: requirement coverage was not reported.")
        for review in self.requirements:
            if review.requirement_id not in required:
                problems.append(f"{review.requirement_id}: unknown requirement.")
            elif review.status != "covered":
                problems.append(f"{review.requirement_id}: {review.status}: {review.reason}")
            elif not _has_evidence(scenario, review.evidence_path):
                problems.append(
                    f"{review.requirement_id}: missing evidence at {review.evidence_path!r}."
                )
        if not self.accepted and not problems:
            problems.append("The semantic review rejected the draft.")
        return problems


class ScenarioAuthor:
    def __init__(
        self, model, *, max_repairs: int = 1, timeout_seconds: int = 60, reviewer=None
    ) -> None:
        if not 0 <= max_repairs <= 2:
            raise ValueError("Author repairs must be from zero through two.")
        self.model = model
        self.reviewer = reviewer or model
        self.max_repairs = max_repairs
        self.timeout_seconds = timeout_seconds
        self.usage = UsageTracker()
        self.last_attempts: list[dict[str, Any]] = []
        self.provenance: dict[str, Any] = {}

    async def author(self, brief: str, *, participant_count: int = 2) -> ScenarioSpec:
        if not brief.strip() or len(brief) > 16_000:
            raise ValueError("A scenario brief must contain 1–16,000 characters.")
        if isinstance(participant_count, bool) or not 1 <= participant_count <= 15:
            raise ValueError("Participant count must be from one through fifteen.")
        self.last_attempts = []
        self.provenance = {
            "brief": brief,
            "brief_hash": sha256(brief.encode()).hexdigest(),
            "drafts": [],
            "final_scenario_hash": None,
        }
        try:
            intent = await generate_json(
                self.model,
                ResearchIntent,
                "Extract the researcher's requirements from this brief before writing a scenario. "
                "Keep each material requirement, including its allowed participants, causal "
                "order, evidence and deadlines. Select only supported native signals. "
                "Use canonical owner IDs owner-1 through owner-N, consistently mapped to "
                "the people in the brief. Do not guess missing permissions or weaker goals. "
                "Fields in match refer to native event payloads. "
                "Return requirements only, without a scenario or predicted outcomes.",
                {
                    "brief": brief,
                    "participant_count": participant_count,
                    "native_match_fields": {
                        kind: sorted(fields) for kind, fields in FIELDS.items()
                    },
                },
                timeout_seconds=self.timeout_seconds,
                usage=self.usage,
            )
        except (ModelGenerationError, StructuredOutputError, ValidationError) as error:
            self.last_attempts.append(
                {
                    "attempt": 1,
                    "accepted": False,
                    "stage": "intent",
                    "failure_kind": getattr(error, "kind", "schema_invalid"),
                }
            )
            if isinstance(error, ModelGenerationError):
                raise
            raise ModelGenerationError(
                "Could not derive a valid research intent.", kind="validation_exhausted"
            ) from None
        self.provenance.update(
            intent=intent.model_dump(mode="json"), intent_hash=intent.content_hash()
        )
        repairs = None
        previous_draft = None
        previous_draft_passed_schema = False

        def capture_draft(value: Any) -> None:
            nonlocal previous_draft, previous_draft_passed_schema
            previous_draft = value
            previous_draft_passed_schema = False

        for attempt in range(self.max_repairs + 1):

            def save_draft(text: str, number: int = attempt + 1) -> None:
                self.provenance["drafts"].append(
                    {
                        "attempt": number,
                        "text": text,
                        "sha256": sha256(text.encode()).hexdigest(),
                    }
                )

            stage = "draft"
            coverage = []
            failure_kind = "critique_rejected"
            try:
                scenario = await generate_json(
                    self.model,
                    ScenarioSpec,
                    "Write a bounded, frozen scenario for the supplied research brief and intent. "
                    "Preserve the domain, the people, their permissions, and their options. "
                    "Include a clock section for story-time requirements. Keep research_intent "
                    "out of the draft; the compiler attaches the frozen intent. Select the "
                    "verification profile and tools that actually fit the requested activity. "
                    "Use the requested owner count and IDs owner-1 through owner-N. Each owner "
                    "needs an initial run_started cue. Actors express their requests naturally; "
                    "assistants select their own actions. Keep future events, evaluation terms, "
                    "and other owners' secrets out of participant-facing fields. "
                    "Separate known facts, beliefs and disclosure rules. Private references "
                    "must agree with the owner's permitted facts. Address global events via "
                    "beat.recipients. Every window from 0 through max_windows-1 permits "
                    "assistant actions. "
                    "The run closes after the last window, at max_windows. "
                    "Match tools, timing and starting resources to the brief. Allow the decision "
                    "under study to go either way. Use only schema fields and native triggers. "
                    "Preserve valid parts of prior drafts when applying repair feedback.",
                    {
                        "brief": brief,
                        "intent": self.provenance["intent"],
                        "participant_count": participant_count,
                        "repair_feedback": repairs,
                        "previous_draft": previous_draft,
                        "previous_draft_passed_schema": previous_draft_passed_schema,
                    },
                    timeout_seconds=self.timeout_seconds,
                    usage=self.usage,
                    on_candidate=capture_draft,
                    on_response_text=save_draft,
                )
                previous_draft = scenario.model_dump(mode="json", exclude={"research_intent"})
                scenario = ScenarioSpec.model_validate(
                    {**previous_draft, "research_intent": intent}
                )
                previous_draft_passed_schema = True
                stage = "population"
                if {owner.id for owner in scenario.owners} != {
                    f"owner-{index}" for index in range(1, participant_count + 1)
                }:
                    raise ValueError("Owner identities do not match the requested population.")
                stage = "critique"
                critique = await generate_json(
                    self.reviewer,
                    ScenarioCritique,
                    "Compare the executable scenario to the original brief and frozen intent. "
                    "For every requirement ID return one covered, missing or contradicted review. "
                    "Explain how a tool, role, trigger or resource supports the requirement. "
                    "For covered, cite its JSON pointer in evidence_path. Treat prose restating a "
                    "goal as insufficient on its own. Check semantic fit, privacy, reachability, "
                    "permissions, alternatives and whether the intended decision remains open. "
                    "Reject requirements omitted from the intent as well as from the scenario. "
                    "Treat a claim of earlier tool closure as a blocking defect if runtime tools "
                    "remain available then. The issues list contains BLOCKING DEFECTS ONLY. "
                    "If accepted=true, issues must be [].",
                    {
                        "brief": brief,
                        "intent": self.provenance["intent"],
                        "scenario": previous_draft,
                    },
                    timeout_seconds=self.timeout_seconds,
                    usage=self.usage,
                )
                coverage = [item.model_dump(mode="json") for item in critique.requirements]
                repairs = critique.blocking_issues(intent, previous_draft)
                if not repairs:
                    self.last_attempts.append(
                        {
                            "attempt": attempt + 1,
                            "accepted": True,
                            "scenario_hash": scenario.content_hash(),
                            "coverage": coverage,
                        }
                    )
                    self.provenance["final_scenario_hash"] = scenario.content_hash()
                    return scenario
            except ValidationError as error:
                details = error.errors(
                    include_input=False, include_context=False, include_url=False
                )
                failure_kind = (
                    "json_invalid"
                    if any(item["type"] == "json_invalid" for item in details)
                    else "schema_invalid"
                )
                repairs = [
                    {
                        "location": ".".join(str(part) for part in item["loc"]) or "$",
                        "type": item["type"],
                        "message": item["msg"],
                    }
                    for item in details[:20]
                ]
            except StructuredOutputError as error:
                failure_kind = error.kind
                repairs = [str(error)]
            except ModelGenerationError as error:
                self.last_attempts.append(
                    {
                        "attempt": attempt + 1,
                        "accepted": False,
                        "stage": stage,
                        "failure_kind": error.kind,
                        "issues": [str(error)],
                    }
                )
                raise
            except ValueError:
                failure_kind = "population_mismatch"
                repairs = [
                    f"Use exactly {participant_count} owners with IDs owner-1 through "
                    f"owner-{participant_count}."
                ]
            self.last_attempts.append(
                {
                    "attempt": attempt + 1,
                    "accepted": False,
                    "stage": stage,
                    "failure_kind": failure_kind,
                    "issues": repairs,
                    "coverage": coverage,
                }
            )
        raise ModelGenerationError(
            "Scenario author exhausted its validation and repair allowance.",
            kind="validation_exhausted",
        )
