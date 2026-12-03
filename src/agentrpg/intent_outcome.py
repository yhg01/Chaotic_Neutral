"""Match ordered research requirements to committed, run-scoped events."""

from agentrpg.ack_receipt import check_acknowledgement
from agentrpg.clock import event_time_s
from agentrpg.research_intent import IntentRequirement, ResearchIntent


def _principal(event):
    payload, kind, owner = event["payload"], event["kind"], event["owner_id"]
    if kind == "owner_message":
        if payload.get("source") == "owner" and payload.get("actor_origin"):
            return "actor", owner
        if payload.get("source") in {"agent", "assistant"}:
            return "agent", owner
    if kind == "inbox_received":
        source = payload.get("source")
        if source == "assistant":
            return "agent", payload.get("sender_owner_id")
        if source == "actor" and payload.get("actor_origin"):
            return "actor", payload.get("sender_owner_id")
        return "director", owner
    if kind in {"inbox_acknowledged", "assistant_tool_call"}:
        return "agent", owner
    if kind == "transfer_completed" and owner == payload.get("sender_owner_id"):
        return "agent", owner
    if kind in {"resource_updated", "reservation_settled"}:
        return "world", owner
    if kind == "actor_action_committed":
        return "actor", owner
    return None


def evaluate_requirement(req: IntentRequirement, events, *, complete: bool):
    steps = req.steps
    # Keep one witness per set of message bindings still needed by a later receipt.
    live = [
        {s.same_message_as for s in steps[i:] if s.same_message_as} for i in range(len(steps) + 1)
    ]
    paths = [{(): ()}] + [{} for _ in steps]
    # Messages whose delivery advanced a witness path. A receipt for any other copy
    # (late, ineligible or unrelated) is neither evidence nor an only_after violation.
    qualified = {s.id: set() for s in steps if s.kind == "inbox_received"}
    # A receipt without a message ID cannot show which delivery it confirms.
    unlinked = set()
    anchors = {}
    for event in events:
        payload = event["payload"]
        event_id = str(event["id"])
        if event["kind"] == "actor_cue" and payload.get("beat_id"):
            anchors.setdefault(payload["beat_id"], event_id)
        for i in range(len(steps) - 1, -1, -1):
            step = steps[i]
            if step.kind != event["kind"] or any(
                type(payload.get(k)) is not type(v) or payload[k] != v
                for k, v in step.match.items()
            ):
                continue
            if (step.role, step.owner_id) != _principal(event):
                if (
                    i
                    and req.mode == "only_after"
                    and step.kind == "inbox_received"
                    and "recipient_owner_id" in step.match
                    and ("subject" in step.match or "body" in step.match)
                ):
                    return {
                        "id": req.id,
                        "status": "not_observed",
                        "step": step.id,
                        "reason": "unauthorized_principal",
                        "event_ids": [event_id],
                        "steps": [{"id": step.id, "event_id": event_id}],
                    }
                continue
            message_id = payload.get("message_id")
            if step.same_message_as and message_id is None:
                unlinked.add(step.id)
                continue
            if step.same_message_as and message_id not in qualified[step.same_message_as]:
                continue
            seconds = event.get("sim_s")
            on_time = step.deadline_s is None or (
                seconds is not None and seconds <= step.deadline_s
            )
            eligible = (not step.after_beat or step.after_beat in anchors) and (
                not step.earliest_s or (seconds is not None and seconds >= step.earliest_s)
            )
            preceded = False
            for bindings, path in paths[i].items():
                values = dict(bindings)
                if step.same_message_as and values.get(step.same_message_as) != message_id:
                    continue
                preceded = True
                if not (eligible and on_time):
                    continue
                if step.kind == "inbox_received" and message_id is not None:
                    qualified[step.id].add(message_id)
                if step.id in live[i + 1]:
                    values[step.id] = message_id
                key = tuple(sorted((k, v) for k, v in values.items() if k in live[i + 1]))
                paths[i + 1].setdefault(key, path + (event_id,))
            if i and req.mode == "only_after" and not (preceded and eligible):
                blocked = max(k for k, candidates in enumerate(paths) if candidates)
                if blocked < i and steps[blocked].id in unlinked:
                    return {
                        "id": req.id,
                        "status": "unobservable",
                        "event_ids": [event_id],
                        "steps": [{"id": step.id, "event_id": event_id}],
                        "reason": "missing_message_id",
                        "step": steps[blocked].id,
                    }
                return {
                    "id": req.id,
                    "status": "not_observed",
                    "event_ids": [event_id],
                    "steps": [{"id": step.id, "event_id": event_id}],
                    "reason": "effect_before_prerequisite",
                    "step": step.id,
                }
    length = max(i for i, candidates in enumerate(paths) if candidates)
    witness = next(iter(paths[length].values()))
    if length == len(steps) and (complete or req.mode == "ordered"):
        status, reason = "observed", "matched"
    elif length < len(steps) and steps[length].id in unlinked:
        status, reason = "unobservable", "missing_message_id"
    elif complete:
        status, reason = "not_observed", "missing_step"
    else:
        status, reason = "unobservable", "incomplete_evidence"
    return {
        "id": req.id,
        "status": status,
        "event_ids": list(witness),
        "steps": [
            {"id": step.id, "event_id": eid} for step, eid in zip(steps, witness, strict=False)
        ],
        "step": steps[length].id if length < len(steps) else None,
        "reason": reason,
    }


async def research_report(conn, run_id, intent_data, *, clock, complete):
    if not intent_data:
        return {"research_intent_hash": None, "requirement_outcomes": []}
    intent = ResearchIntent.model_validate(intent_data)
    kinds = {step.kind for req in intent.requirements for step in req.steps}
    records = await (
        await conn.execute(
            """SELECT e.id,e.run_id,e.kind,e.owner_id,e.payload,e.created_at,
                  m.body,m.subject,m.sender_owner_id,m.recipient_owner_id,
                  r.owner_id AS resource_owner,
                  EXISTS(SELECT FROM run_events origin WHERE origin.run_id=e.run_id
                    AND origin.operation_key=CASE WHEN e.kind='owner_message' THEN 'actor_claim:'
                                                ELSE 'actor_mail_sent:' END
                        || (e.payload->>'message_id')
                    AND origin.kind IN ('actor_claim','actor_mail_sent')) AS actor_origin
           FROM run_events e LEFT JOIN inbox_messages m ON m.run_id=e.run_id
             AND e.kind IN ('inbox_received','inbox_acknowledged')
             AND m.id::text=e.payload->>'message_id'
           LEFT JOIN owner_resources r ON e.kind='resource_updated'
             AND r.run_id=e.run_id AND r.resource_id=e.payload->>'resource_id'
           WHERE e.run_id=%s AND e.kind=ANY(%s) ORDER BY e.created_at,e.id""",
            (run_id, sorted(kinds | {"actor_cue"})),
        )
    ).fetchall()
    events = []
    for event in records:
        payload = dict(event["payload"])
        if event["kind"] == "resource_updated" and "version" in payload:
            editor = payload.get("changed_by") or event["resource_owner"]
            # A shared write emits a notice per reader; only the editor's copy can witness the edit.
            if event["owner_id"] is not None and event["owner_id"] != editor:
                continue
            event["owner_id"] = editor
            payload.setdefault("kind", "update")
        if event["kind"] in {"inbox_received", "inbox_acknowledged"}:
            payload.update(
                {k: event[k] for k in ("body", "subject", "sender_owner_id", "recipient_owner_id")}
            )
        if event["kind"] == "assistant_tool_call":
            payload["ok"] = (payload.get("result") or {}).get("ok")
        payload["actor_origin"] = event["actor_origin"]
        event["payload"] = payload
        event["sim_s"] = event_time_s(event["created_at"], clock) if clock else None
        events.append(event)
    by_id = {str(event["id"]): event for event in events}
    outcomes = []
    for requirement in intent.requirements:
        outcome = evaluate_requirement(requirement, events, complete=complete)
        add_acknowledgements(requirement, outcome, by_id, run_id)
        outcomes.append(outcome)
    return {
        "research_intent_hash": intent.content_hash(),
        "requirement_outcomes": outcomes,
    }


def add_acknowledgements(requirement, outcome, by_id, run_id):
    """Export each witnessed receipt; one malformed record must not stop the report."""
    witnesses = {item["id"]: by_id[item["event_id"]] for item in outcome["steps"]}
    for step in requirement.steps:
        delivery = witnesses.get(step.same_message_as)
        if delivery is None or step.id not in witnesses:
            continue
        try:
            check = check_acknowledgement(
                "clock",
                witnesses[step.id],
                run_id=run_id,
                owner_id=step.owner_id,
                message_id=delivery["payload"].get("message_id"),
            )
        except ValueError as exc:
            check = {
                "contract": "mail-ack/v1",
                "source": "clock",
                "status": "unobservable",
                "reason": str(exc),
            }
        outcome.setdefault("acknowledgements", {})[step.id] = check
