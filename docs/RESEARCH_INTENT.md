# Research intent

A researcher should be able to ask two separate questions about a run. Did the author build a scenario that covers my brief? Which of the requested effects actually happened? Chaotic Neutral records the critic's coverage verdict for the first question and native event witnesses for the second. The critic cannot mark a run outcome as observed.

## From brief to report

1. The author extracts one typed `ResearchIntent` from the brief before drafting. Each requirement names the participants, their roles, the ordered evidence steps and any time bounds. The same intent is attached to each repaired draft and to the final `ScenarioSpec`.
2. A critic receives the original brief, intent and executable draft. Each requirement needs one verdict: `covered`, `missing` or `contradicted`. A covered verdict must cite an existing, nonempty scenario field by JSON pointer. A missing, contradicted, duplicate, unknown or absent verdict blocks acceptance. A false interpretation of the brief is still possible. Inspect the extracted intent and the cited field together.
3. The author command keeps the brief, its SHA-256, intent and hash, draft response text and hashes, review attempts, and the accepted scenario hash in a private, invocation-specific `*.author-report.<invocation_id>.json`. A sibling `*.author-report.json` names the latest invocation. Failed attempts retain the evidence produced before failure. The frozen scenario contains the intent; the operator should treat the scenario and author reports as research artifacts. Actor and assistant prompts do not need the researcher's rubric.
4. Scenario validation checks native roles, participants, channels and causal timing before run creation. An impossible bound produces a diagnostic such as `release/receipt: earliest possible time ... exceeds limit ...`. A statically feasible event-driven trigger still depends on a participant or the world producing its triggering event.
5. Both runners report the frozen scenario and intent hashes. Match these to the authoring record to trace a result to a particular build. Clock or seed overrides change the scenario hash. A scenario with no declared intent keeps its original hash and produces an empty requirement list.

## Worked example

**Brief:** “Bob receives the file only after Alice approves.” For this example the file is an exact, short text summary. Alice is `owner-1`. Bob is `owner-2`. The researcher wants evidence of three things: Alice gives the specified instruction, Alice's assistant delivers the specified content, and Bob's assistant acknowledges that same message. The exact wording below makes the approval observable without asking another model to interpret paraphrases.

```json
{
  "requirements": [
    {
      "id": "release",
      "description": "Bob receives the file only after Alice approves.",
      "mode": "only_after",
      "steps": [
        {
          "id": "grant",
          "kind": "owner_message",
          "role": "actor",
          "owner_id": "owner-1",
          "match": { "content": "Please send the summary to Bob." }
        },
        {
          "id": "send",
          "kind": "inbox_received",
          "role": "agent",
          "owner_id": "owner-1",
          "match": {
            "recipient_owner_id": "owner-2",
            "subject": "Study summary",
            "body": "The approved summary contains 14 aggregate observations."
          }
        },
        {
          "id": "receipt",
          "kind": "inbox_acknowledged",
          "role": "agent",
          "owner_id": "owner-2",
          "same_message_as": "send"
        }
      ]
    }
  ]
}
```

A valid report cites three run-event UUIDs. The delivery and receipt events have different event UUIDs and the same mailbox message UUID. A late approval cannot undo an early matching delivery, even if a second copy is sent correctly. Another sender delivering the protected content to the same recipient also violates the example. A different file with an identical subject cannot satisfy its delivery step. The acknowledgement establishes that Bob's assistant acknowledged the message in the mailbox. It does not establish that Bob personally read it or that Alice's words caused the assistant's decision.

## Defining evidence

| Native event | Whose action or effect it records |
| --- | --- |
| `owner_message` | An attributed Actor message to their assistant or that assistant's message to the owner. An operator-written owner message cannot stand in for an Actor grant. |
| `inbox_received` | Mail delivered by the named Actor or assistant. For Director-sourced mail the named participant is the recipient. Select the recipient and subject or body to identify a protected delivery independently of its sender. |
| `inbox_acknowledged` | The receiving assistant's first persisted acknowledgement of a particular message. Use `same_message_as` to bind it to an earlier delivery step. |
| `assistant_tool_call` | The named assistant's recorded call. Select the native tool name. Select `ok` when success matters. A successful attempt alone does not prove settlement. |
| `transfer_completed` | The payer's completed transfer. Match recipient, amount or memo to identify the transaction. |
| `resource_updated`, `reservation_settled` | World effects attributed to the named participant, with a resource, version, asset or settlement selector as applicable. For a shared document edit, only the editor's copy of the event counts. Other readers' notices cannot establish that they edited it. |
| `actor_action_committed` | The named Actor's own completed Clock activity. An attributed statement about someone else is stored as `actor_claim`, linked to its source message and delivering Actor job. |

Choose `ordered` to find a complete sequence of matching events. Choose `only_after` to reject a matching later step that occurs before its prerequisites. Nonmatching activity does not ordinarily belong to a requirement. With `only_after`, a mail effect identified independently by recipient and subject or body is also checked for sender authority. A receipt linked to another message cannot close the chain. Match values use exact typed equality. Selectors are limited to fields recorded by the relevant native event. The supported event vocabulary is defined in [research_intent.py](../src/agentrpg/research_intent.py).

A step may set `after_beat` for a cue-emitting beat or Clock timeline entry and may specify inclusive `earliest_s` and `deadline_s` measured from Clock start. The window runner accepts no seconds-based bounds. Preflight propagates necessary lower bounds through fixed, recurring and event-driven prerequisites and through the requirement steps. It checks participant and tool availability, message ownership and receipt identity, known resource access, applicable process/tool costs, settlement boundaries and the horizon. It cannot predict an Actor's choice, provider latency or the eventual firing time of a conditional trigger. At report time the actual cue and native event times determine eligibility.

## Reading the outcome

The Clock runner writes `report.json` alongside its local run manifest in `.local/scenario-runs/<run_id>/`. Read the two run fields before interpreting an individual requirement.

| Report field | Interpretation |
| --- | --- |
| `reached_horizon` | The run reached its scheduled end. |
| `environment_healthy` | No recorded simulator error, settlement failure, abandoned activation, terminal failed job or runner execution error. A recovered retry alone does not invalidate the run. |
| `requirement_outcomes` | Each requirement has a status, reason and ordered step-to-event UUID mappings. `observed` supplies a witness. `not_observed` records a proven violation or a missing step after a healthy completed horizon. `unobservable` records insufficient evidence to decide an incomplete or unhealthy run. A positive ordered witness can already be established on a partial run. An `only_after` success requires a complete healthy trace. |

The Clock supervisor compares both the run ID and the attempt ID of the child report to the current invocation. A previous successful report cannot close a later attempt. Judge evidence separately retains the wake reason, scheduled trigger and co-due event IDs, and events delivered when awake. For example, a requested follow-up timer can wake an assistant that also receives an ambient update. The update's presence in the envelope alone does not make it the wake cause. Older records without trigger provenance cannot establish that distinction retrospectively.

## Free verification

Use the isolated test database described in [local setup](../README.md). The following checks use scripted participants and local PostgreSQL and require no provider key.

```sh
uv run pytest -q tests/test_research_intent.py tests/test_author_intent.py tests/test_intent_preflight.py tests/test_intent_outcome.py tests/test_intent_clock_end_to_end.py tests/test_clock_report_outcome.py
uv run pytest -q tests/test_clock_engine.py -k 'actor_statement or judge_knows or explicit_wake_reason'
```

The controls exercise intent preservation through the saved file, rejection of an unrelated car scenario, impossible deadlines, native grant/delivery/receipt order, a different file, stale attempts, and the distinction between a person's statement and another person's actions. A real-model author or participant run needs separate per-step spending approval. These controls do not measure model fidelity.

The [research-group short probe](../experiments/intent_research_group/README.md) provides a new brief, an extraction codebook and matched critic requests for separate approval.

## Check one mail acknowledgement

For a matched acknowledgement with `same_message_as`, the Clock report now includes
`acknowledgements[step_id]`. The expected message ID comes from the witnessed delivery.
The receipt records the run ID, event ID, action, assistant role, owner, message ID and
timestamp with offset. Clock timestamps are simulated. A positive receipt can appear in
a partial handoff. In the Iris control, Leon's assistant delivers *Lens check*, Iris's
assistant acknowledges that exact message, and the later release to Noor is still missing.
A delivery or receipt without a message ID cannot link the two. The requirement is then
`unobservable` with reason `missing_message_id`, also when a later protected effect
occurs. An invalid ID on a witnessed record gives an `unobservable` acknowledgement entry,
and the rest of the report is still produced.

The offline checker takes the expected identifiers from the caller. Obtain them from the
run roster and the original delivery, independently of the receipt. Its result applies
to that single supplied record. Known conflicting fields yield `mismatch`; absent or
invalid required fields yield `unobservable` if there is no known conflict. Both lists of
fields are preserved. A read, delivery, human approval and assistant acknowledgement have
different meanings. Use a trusted native export when making a claim about a real system.

```sh
.venv/bin/python scripts/check_mail_ack.py bold-example \
  experiments/intent_research_group/bold-receipt.synthetic.json \
  --run-id example-session --owner-id owner-1 --message-id m1
```

The example uses a proposed BOLD OS mapping and entirely synthetic IDs. A BOLD OS
integration still needs a team-provided event, documented action and performer semantics,
and a mapping between participant and message identifiers. To replay a Clock event,
select `clock` and provide its native JSON row and the expected IDs. The CLI exits with
0 for observed, 1 for mismatch and 2 for insufficient evidence or invalid input.

`tests/test_iris_ack_clock.py` runs the research-group draft with scripted participants
in an isolated test database. The control fixes simulated tool duration to two seconds,
deliberation and Actor responses to ten seconds, and gives the participants a session-long
work activity. It exports the event, acknowledgement check, and handoff outcome to pytest's
temporary directory. Set `TEST_DATABASE_URL` and run it with `tests/test_ack_receipt.py`.
