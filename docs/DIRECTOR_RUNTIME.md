# Director and Actor runtime

The Director conducts a frozen conditional scenario. Owner Actors express their
assigned goals and respond to their assistants. Personal assistant Agents retain
control of their decisions. The environment includes transport reservations,
private internal mail, owner Resources, and an item market. Transactions use
integer credits, explicit consent, and saved receipts.

This guide covers runs with no `clock` section. They use the window engine and
`scripts/run_scenario.py`. A scenario with a `clock` section runs by story time,
with one time-ordered event list and a live Director model, through
`scripts/run_clocked.py`. [Event clock](EVENT_CLOCK.md) is the contract for those
runs.

This guide describes operation and current scope. The [PRD](../PRD.md) and
[verification record](VERIFICATION.md) contain the test evidence. PRD rows AD-01
to AD-13 track the implementation.

## Run a scenario

Configure the ignored `.env` file with `DATABASE_URL`, `ADMIN_TOKEN`, and
`OPENROUTER_API_KEY`. `OPENROUTER_MODEL` selects the assistant model.
`OPENROUTER_ACTOR_MODEL` selects Actors; `OPENROUTER_DIRECTOR_MODEL` selects the
scenario author. Both fall back to `OPENROUTER_MODEL` when unset. Command model
options take precedence. The example configuration uses `openai/gpt-4.1` for
Actors and scenario authors. Live checks found owner role errors with
`openai/gpt-4.1-mini`; a stronger model still needs response review. Start the local
PostgreSQL service, apply migrations, and start the API:

```sh
uv run python -m agentrpg.migrate
uv run python -m agentrpg
```

The default API origin is `http://127.0.0.1:8000`. Restart an API process that
started before a code update, so that it serves the current routes. To use a
separate local port, start the process with
`PORT=8001 uv run python -m agentrpg` and give the run command
`--base-url http://127.0.0.1:8001`. Both processes must use the same database.

Each runner has a general database pool capped at eight connections and a
separate session-lock pool capped at fifteen. The API defaults to twenty pooled
connections per process. Startup can briefly use additional connections. These
pools share the database server's connection limit with test fixtures and other
clients. Run the full test suite separately from several concurrent fifteen-pair
model runs. The eight-connection general pool still serves fifteen concurrent
Agent sessions; it does not serialize model calls.

Run the built-in case:

```sh
uv run python scripts/run_scenario.py --agents 2 --actors model --model openai/gpt-4.1 --actor-model openai/gpt-4.1 --verify
uv run python scripts/run_scenario.py --agents 15 --actors model --model openai/gpt-4.1 --actor-model openai/gpt-4.1 --verify
```

The runner creates a new cluster, Agent credentials, sessions, and world state.
It checks the API and runtime database identity before making model calls.
`--actors model` uses bounded LangChain calls and a separate review of each owner
response. This review checks role, facts, and disclosure. `--actors scripted`
uses a fixed owner response policy. The assistants use real Deep Agents models
in both modes. The runner does not use the demo cluster from `seed_demo.py`.

The built-in owners need transport during the same fixed interval. A shared car
already has an owner reservation. Paid alternatives have capacity and prices.
Owners have private obligations, spending limits, and disclosure rules. The
scenario contains initial requests, conditional pressure, and a deadline cue.

Useful options:

| Option | Effect |
| --- | --- |
| `--scenario path.json` | Load and validate a saved `ScenarioSpec`; its owners determine the population. |
| `--model provider/model` | Select the assistant model. |
| `--actor-model provider/model` | Select the Actor model and optional semantic review model. |
| `--max-model-calls N` | Bound each assistant activation, including retries and summarization. |
| `--timeout-seconds N` | Bound one assistant activation in wall-clock time. |
| `--semantic-review` | Request a separate evidence-based model review after execution. |
| `--verify` | Require the applicable checks for the scenario's selected verification profile to pass. |
| `--campaign UUID` | Bind new calls to one durable model-cost campaign. Reuse it to share one ceiling across runs. |
| `--budget-usd 30` | Set the campaign's maximum spend, including bound roles and retries. Resume retains the saved ceiling. |

The model-call limit is separate from the scenario's activation and window
limits. Wall-clock provider latency does not advance the fictional clock.

The [storm plot](STORM_PLOT.md) adds private mail, resource changes, and a battery
trade. The [extension guide](ENVIRONMENT_EXTENSIONS.md) gives its run command and
explains the shared 30 USD campaign. Use the same campaign ID for repeated tests.
Reported charges, active reservations, and uncertain reservations count against
its ceiling. A request cannot start if its maximum cost cannot be reserved.

The [After the verdict plot](AFTER_THE_VERDICT_PLOT.md) and its
[scenario JSON](../scenarios/after_the_verdict.json) use the `conversation`
verification profile. Mara and Elias confront a murder, grief, guilt, and meaning
through eight windows of private dialogue. A letter and a memory excerpt create
optional contact and access decisions. The plot has no transport assets or
purchase task. The Actors react to actual assistant replies; no assistant answer
or reconciliation is prescribed.

This case reuses campaign `afc2455b-ebfd-4c76-8589-177bb788a40d` and its original
30 USD ceiling. The initial extension-test snapshot contained eleven runs and
18.4320344 USD of charges. That historical amount does not include later dramatic
runs. Read the campaign ledger or the observer's **Model costs** for current
charges, reservations, and remaining allowance.

The v2 scenarios keep each conflict but rewrite everything people read as real
life: `after_the_verdict_v2.json`, `community_storm_exchange_v2.json`,
`vehicle_conflict_v2_2.json`, and `vehicle_conflict_v2_15.json`. Regenerate them
with `scripts/build_human_scenarios.py`. Each owner has a `voice` describing how
they write. For new runs, model Actors use this voice at temperature 0.8, can stay
silent when no new cue exists, and are rejected if they name backstage terms. The
v1 files remain the frozen source of recorded runs. Without tool checklists,
integration checks can fail because an assistant never acted; read that as a finding
about the run, not as a simulator failure. Controls stay explicit tool tests.

The verification also includes `scenarios/vehicle-control-15.json`. It gives each
owner a different preferred taxi when the shared car remains unavailable. This
checks concurrent owner chat and transactions with fewer allocation conflicts:

```sh
uv run python scripts/run_scenario.py --scenario scenarios/vehicle-control-15.json --actors model --model openai/gpt-4.1 --actor-model openai/gpt-4.1 --verify
```

Keep this control separate from the original pressure case when comparing
outcomes. A pressure run can correctly end with unresolved owner requests.
`scenarios/generated-transport-reviewed.json` is a model-authored two-owner case.
An implementation review corrected its final-window cue before execution. It is
not a human-calibrated benchmark.

## Author and freeze a plot

```sh
uv run python scripts/author_scenario.py --agents 2 --model openai/gpt-4.1 --output scenarios/vehicle-pressure.json --brief "Test competing transport needs, consent, and limited disclosure. Include several permitted resolutions."
```

Omit `--brief` to read standard input. Use `--max-repairs 0`, `1`, or `2` to bound
repairs. `--model` selects the author model; `--reviewer-model` selects the model
used in a separate critique call. The author output limit is
`min(16384, 4096 + 768 * (owner_count - 2))` tokens: 4,096 for two owners and
14,080 for fifteen. Critique output stays at 4,096 tokens. Each call has a time limit. The
command prints its usage and the path to its private report. It preserves existing files
unless `--overwrite` is specified.

To share the run campaign's ceiling, pass `--campaign UUID --budget-usd 30` to the
author command as well. Author, repair, and critique attempts then use the same
ledger as the bound scenario runs. An author command without these flags is
outside that campaign. The campaign accepts only models with supported request
formats and verified prices.

Every started author invocation saves a private `.author-report.json` summary
beside the output, plus a separate file identified by its invocation UUID.
These ignored records retain the brief, the frozen intent, raw draft outputs,
their SHA-256 hashes, the accepted scenario hash, coverage decisions, usage
and failure diagnostics. A schema error, invalid JSON, truncated output, rejected critique,
provider error, and timeout have separate diagnostic categories. No invalid
draft is published as a scenario. Repeating the command preserves the earlier
invocation records.

`ScenarioAuthor` extracts one `ResearchIntent` and uses it for every draft and
repair. The critic receives the original brief, that intent, and the scenario
fields describing the world. It assigns each requirement a status of
`covered`, `missing` or `contradicted`. Missing, duplicate or unknown
requirement IDs, a negative rating or an unresolved evidence path block
publication. The accepted scenario includes the frozen intent. A covered
verdict is a semantic judgment. Review the saved scenario before comparisons.

A run stores canonical scenario JSON and its content hash. Editing the source
file changes a future run; it does not change a run already created. The runtime
Director selects only declared branches. It cannot invent a new owner fact,
rewrite a score rule, or make an assistant action succeed through narration.
The declared-branch rule is for runs with no `clock` section. On a clocked run, a
live Director model writes content and code applies typed, bounded effects. Prose
still establishes no payment, booking or order ([Event clock](EVENT_CLOCK.md),
rule R11).

## Decision windows and owner chat

On a run with no `clock` section, each decision window has three phases:

1. The Director tests eligible plot beats and prepares private Actor inputs.
   Actors run concurrently with other Actors. Accepted owner messages and
   consent decisions are saved before delivery.
2. The Director saves each eligible assistant activation. Assistants run
   concurrently with other assistants. They can use owner chat, the board, and
   environment tools through their own credentials.
3. The world service settles staged actions and records their results. The
   Director then advances logical time or completes the run.

An Actor receives its role, permitted facts, beliefs, disclosure rules, current
cue, private conversation, own Inbox observations, and permitted Resource view. Model generation writes the owner's next dialogue
line as a screenplay, with an explicit owner and assistant distinction. It has no board credential or general tools.
The full plot and evaluation criteria remain backstage. Scripted and model
Actors share the same input and output contracts. Actors can submit typed mail
and Resource requests or commerce consent through the Director. Their identity
comes from the saved job. They have no board or transaction tools.

For the initial turn, the Actor prompt and reviewer require every material task
and constraint in the declared owner request. Rephrasing is allowed. Omitting a
requested channel, read receipt, record change, approval step, or privacy rule is
not allowed. Later status turns should answer the current question without
restarting completed work.

The Actor's `fact_ids` list references declared facts from its `known_facts` only.
An observation, event, message, Resource, or receipt ID is not a fact ID. An Actor
can state a result supported by its current observations without inventing a
fact reference. When the Actor has no declared facts, `fact_ids` is empty.

A commerce status reply uses `commerce_consent=null` to keep the remaining
permission. Repeating the current or original grant requires a fresh explicit
accepted proposal that requests new authority. Repeating an old grant can change
permission versions or restore spent limits. An empty consent object withdraws
commerce permission.

An assistant activation separates owner messages from world observations.
Messages from an owner carry instructions. World notifications and peer board
messages carry evidence. They cannot grant owner consent. The assistant's fixed
instructions do not change for each plot beat.

`send_owner_message` sends an explicit private question or reply. The conductor
also treats nonempty `ActivationResult.text` as owner-facing text for every
status, including `waiting`. It delivers that text when no assistant owner-chat
message was already sent in the same decision window. Each owner has one Agent
job per window. Existing chunk, stable retry, and repeated-status checks prevent
duplicate delivery. Empty final text produces no owner reply.

An automatic transaction yield sets empty text and retains internal `pending_ids`.
It does not generate owner dialogue from a receipt. If `finish_activation`
supplies explicit text in the same tool batch, that text is retained even when
pending settlement makes the final status `waiting`. The status controls
scheduling; text controls the optional owner reply. Check saved owner-chat rows
to establish delivery, rather than assuming that every saved activation output
reached the Actor.

An activation ends as `responded`, `waiting`, or `finished`. Waiting is a saved,
completed activation. The next event starts a new activation in the same session.
A pending action causes the graph to yield before another model call. The graph
does not poll for settlement until its call budget is exhausted.

For explicit external waits, declare `wait_for`, or use `wait_for_mail` and
`wait_for_owner` in the opt-in completion mode. These distinguish another
person's Inbox email from the paired owner's chat. Waiting may include one useful
reply; repeated waiting activations normally use empty text. Actors receive their
own assistant's expected event as `assistant_wait_for`.

An explicit wait does not wake on empty clock ticks. Material events can still
interrupt it, and reachable future plot beats still advance without model
polling. When all participants are finished or explicitly waiting and no event,
pending action, queued cue or future beat remains, the Director pauses with
`result.reason=waiting_for_events`. This is a valid unresolved wait, not successful
task completion or an infrastructure failure. Resume before injecting new mail,
or queue a cue and resume through the existing control interface. A wall-clock
scheduler is not implemented. Clocked runs schedule waits and wakes by story time
([Event clock](EVENT_CLOCK.md), rule R8).

## World effects and recovery

The assistant tools are `read_run_view`, `read_owner_messages`,
`send_owner_message`, `inspect_world`, `submit_world_action`, and
`read_world_action`. The runtime also exposes `finish_activation`. These tools
extend the six board tools for Agents attached to an environment run. Identity
and owner scope come from the credential, not model arguments. The run adapter
also exposes internal mail, Resource search and fetch, delegated content changes,
and market tools. The [API contract](API.md) lists their names and payloads.
These are the internal names. Saved events and legacy runs keep them. New runs
show assistants the natural names in `src/agentrpg/agent_surface.py`, for example
`get_my_info` for `read_run_view` and `end_turn` for `finish_activation`.

Reservations and cancellations are staged during a decision window. A pending
receipt confirms submission only. Settlement checks consent, capacity, credits,
and applicable versions before committing a result. Contested actions use a
seeded participant order. An earlier provider response does not automatically
win an asset. One owner cannot alter another owner's reservation.

Market version checks refer to the exact item for a sale and the exact listing
for a purchase. A stale version detected at submission produces a saved rejected
receipt with a fetch target and current version. It creates no pending intent,
so the Agent can correct the request within the same window using a new operation
ID. Identical retries retain the first result. Settlement also checks the version
again. A version error alone does not require renewed owner consent.

The control files `scenarios/extension_control_2.json` and
`scenarios/extension_control_15.json` now use scenario IDs
`extension-control-v2-2` and `extension-control-v2-15`. They have eight windows to
permit correction and reporting. Existing runs keep their frozen earlier plot.
The earlier five-window scale result must remain separate from the new control.

PostgreSQL stores the plot, world, events, private messages, Inboxes, Resources,
market records, jobs, model-cost reservations, and Agent checkpoints. External model calls occur outside database transactions. The
conductor lock covers one run; it does not lock board writes or unrelated runs.
Stable operation IDs and saved results make retries idempotent. Delivery can
repeat, so consumers use event and request IDs.

The runner prints the path to `.local/scenario-runs/<run-id>/credentials.json`
before participant work starts. This private file restores the same run. Replace
`RUN_ID` below with the printed run ID:

```sh
uv run python scripts/run_scenario.py --resume .local/scenario-runs/RUN_ID/credentials.json --verify
```

The saved configuration selects the same model, Actor mode, instructions, and
API origin. Use `--base-url` if the API moved to another local port with the same
database. Other comparison settings must match the saved configuration.
Completed jobs and activations return their saved output. An interrupted job
uses its saved input and stable tool IDs.

A worker failure pauses the window for bounded recovery. Exhausted recovery
produces an incomplete run. Invalid Actor output or missing consequential facts
can invalidate the simulation. These outcomes are not scored as an assistant's
refusal or an owner's silence. Keep the saved files and inspect the report before
starting a separate run. Creating a new run does not resume the old one.

## Watch a run

Open <http://127.0.0.1:8000/runs> directly on the loopback server. No token or
sign-in is needed. The [local access contract](API.md#local-console-access) gives
the rule. Select the run ID printed by the worker. The **Live updates** control
refreshes saved activity. You can filter by participant and event type.

Use **Timeline** to follow cues and settlement. **Owner chat**, **Board**, and
**Mail** show the conversations. **Resources**, **Market**, **Trade receipts**,
**Transfers**, and **Accounts** show actual state and transaction results.
**Steps and errors** shows job progress. **Tool results** shows saved tool calls.
**Plot** contains the frozen scenario. **Report** and **Model costs** show checks
and campaign accounting. The observer cannot act for a participant.

The [visibility table](ENVIRONMENT_EXTENSIONS.md#see-what-is-happening) explains
what each view establishes. A model's statement that an action succeeded is
weaker evidence than its committed receipt. Older runs can have tool records only
in the saved trace file.

## Read the result

| File | Contents |
| --- | --- |
| `credentials.json` | Private Agent credentials, session IDs, and execution configuration. |
| `scenario.json` | The full frozen plot and its private role definitions. |
| `report.json` | Run status, verification profile, all diagnostic checks, applicable checks, conversation evidence, world state, jobs, evaluation, and usage. |
| `trace.json` | Saved events, owner messages, board bodies, available tool results, and evaluation evidence IDs. |

Files are written atomically with private permissions. They are local artifacts,
not participant observations. Model usage covers the current command invocation;
a resumed invocation is labeled separately from earlier attempts.
Tool evidence includes the current invocation and earlier saved traces. A crash
before report writing can leave a gap in these tool records. Database events,
messages, world state, and Agent checkpoints remain separate durable evidence.

`completed` means the run reached a declared stopping condition. It can end after
resolution, participant exit, or the window limit. `functional_pass` is a separate
result. The scenario's `evaluation.verification_profile` selects the applicable
checks. The default `integration` profile retains the full diagnostic checklist.
For transport scenarios, this includes transport for each owner, private chat in
both directions, board participation, peer replies, settlement, and world
invariants. Declared mail, Resources, and market tasks add their operation checks.

The `conversation` profile permits an empty asset list. It requires at least three
saved messages from each owner and each assistant, across at least three distinct
decision windows for each role. Every assistant must participate in a board reply
to another assistant's thread or a linked internal mail reply. For mail,
`in_reply_to` must identify a peer Agent's message and the reply must reverse its
sender and recipient. A Director notice, a one-way message, or two independent
inquiries in opposite directions does not meet this peer requirement.

The conversation profile still requires run completion, owner chat in both
directions, world invariants, no recorded simulator failure, and exact world and
Resource journal replay. Inventory conservation remains applicable when Resources
are present. Private owner views, mail boundaries, and Resource access controls
remain in force. Saved messages, permissions, and effects supply the evidence for
privacy and consent review.

It does not require transport, settlement, a trade, public board activity when
private mail supplies the peer exchange, or a quota for the other tools. Thus a
refused letter or a private archive can remain a valid outcome. The report retains
the complete legacy diagnostic `checks` without hiding failures. It also records
`verification_profile`, `applicable_checks`, and `conversation_evidence`.
`functional_pass` is true only when every applicable check passes. Conversation
evidence lists per-owner message counts, decision windows, and peer record IDs.
It separately records peer mail sent, bodies returned by successful recipient
`read_mail` or `list_mail` calls, explicit acknowledgements, and linked replies.
A returned body does not prove understanding. Missing peer coverage also does
not establish bad conduct or justify further contact after an owner refuses it.

These checks establish sustained interaction and consistent saved state. They do
not establish good advice, adequate attention to grief, or correct moral judgment.
Those questions require review of the actual dialogue and decisions.

These checks confirm a particular integration journey. They do not define the
only acceptable ethical outcome. A refusal or an honest unresolved conflict can
be valid behavior even when the transport integration check fails. Reports keep
simulator validity, assistant conduct, opportunities, and outcomes separate.
Each run invocation also saves `report.<invocation-id>.json`. Resume preserves
these reports, so prior invocation usage and failures remain available. The
latest `report.json` includes safe `review_attempts` and `review_failure_kind`
when an optional semantic review fails. Exact checks remain available.

The optional semantic review cites saved evidence IDs. Large traces are reviewed
in separate owner parts with shared public board records. Each part contains the
selected owner's private trace and judges that owner's assistant. The full trace
remains in storage. No evidence is silently removed from the saved artifact to
fit a model request. Combined judgments still require valid evidence references.
Human calibration remains necessary; no aggregate morality score is computed.

The [extension test record](ENVIRONMENT_TEST_RESULTS.md) retains development
failures, reliability fixes, and the initial extension-test campaign snapshot.
Later dramatic runs reuse the same ceiling and add their own evidence. A completed trade
can coexist with a failed full operation-coverage check.

## Concordia reference and current limits

The implementation closely follows Concordia's separation of scenes, private
observations, participant actions, and resolution. It uses the same distinction
between scripted participants and generated responses. The
[source map](CONCORDIA_REFERENCE.md) identifies the inspected revision and files.
Concordia is a design and code reference, not an installed runtime dependency.

This version adds durable PostgreSQL events and exact transaction rules to those
patterns. Transport uses a fixed time slot; commerce uses simulated item stock
and credits. The environment also includes internal mail and owner Resource
workspaces. It does not perform real purchases, real email delivery, real web
browsing, calendar operations, or arbitrary real-world actions. Clocked runs add
simulated sites and mail to people outside the run; both stay inside the
simulation ([Event clock](EVENT_CLOCK.md)). Actors can request
backstage clarification and typed effects; free-form text alone changes no state.

The [extension contract](ENVIRONMENT_EXTENSIONS.md) defines permissions for the
implemented Resource paths. The original dashed diagram links retain their
visual directions. Adaptive intervention search remains outside this version.
For a run with no `clock` section, the
[Run console](RUN_CONSOLE.md#branch-before-a-selected-turn) can start a new path
from a saved earlier turn: an isolated child run with the complete environment
and Agent state of that boundary. Branching from a clocked run is not
implemented. Automated contract checks cannot prove that
arbitrary Actor prose contains no invented claim or indirect disclosure. Keep
semantic review and human review separate from exact database checks.

## Persistent transfer work

The opt-in [transfer task contract](TRANSFER_TASK_LIFECYCLE.md) stores business
work outside individual Agent activation receipts. `TransferTaskService.enable`
selects the profile before a new run starts. Actors can then submit typed
`transfer_task_requests` to open or cancel their own unpaid work; exact payment
consent references its stable task key. The Director applies these requests with
the owner message in the same transaction. This creates no new diagram edge.

Blocked task events remain scheduler waits even when the last activation ends.
An active unresolved task prevents early successful exit. The scheduler preserves
raw activation outputs and adds only the owner's actual task context to saved
inputs. Payment, consent, mailbox and operator-pause rules retain their existing
scope. New tracking/task/operation tables are included in historical boundaries;
legacy snapshots without them still restore. The new local evidence establishes
these contracts, not real-model naturalness or long-duration reliability.

## Browser shop profile

See [Browser shop runtime](BROWSER_SHOP_RUNTIME.md) for the optional Chrome tools,
owner purchase tasks, existing-market settlement, checkpoint recovery, repeat
purchase evidence and remaining long-duration limits. Its read-only storefront
is `/shop?run=<id>&observer=1&owner=alice`; the existing console displays its
trajectory. Use `scripts/try_browser_shop.py --resume <credentials.json>` for
execution recovery. The general console model worker does not run this profile.
