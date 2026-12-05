"Opt-in staffing quotes and assignments over existing operation and wallet records."

from datetime import timedelta
from uuid import UUID, uuid5

from pydantic import Field, ValidationError

from agentrpg import clock, wallet
from agentrpg.agent_tools import Identifier, _Arguments, _error
from agentrpg.director import emit, row, rows
from agentrpg.environment_tools import EnvironmentTools
from agentrpg.scenario_schema import Identifier as MatterID
from agentrpg.world import WorldError, WorldService


class Quote(_Arguments):
    matter_id: MatterID
    price: int = Field(strict=True, ge=1, le=1_000_000)


class Assign(_Arguments):
    matter_id: MatterID
    quote_id: Identifier


class Inspect(_Arguments):
    pass


STAFFING_TOOLS = {
    "inspect_staffing": (
        Inspect,
        ("Read released client matters, your team terms, quotes and assignments. Amounts are GBP."),
    ),
    "submit_staffing_quote": (
        Quote,
        (
            "Offer your team's binding total staffing price for a released matter. A "
            "newer quote replaces your earlier offer. Tell Casey the returned quote ID in"
            " a private message."
        ),
    ),
    "assign_matter": (
        Assign,
        (
            "Assign one client matter to a current quote. Staffing cost is paid "
            "immediately and team capacity is reserved. Follow your owner's selection and"
            " exception policies; a message alone does not assign work."
        ),
    ),
}


class StaffingService:
    def __init__(self, pool):
        self.pool, self.world = pool, WorldService(pool)

    async def state(self, conn, run_id):
        records = await rows(
            conn,
            (
                "SELECT owner_id,request_id,request_payload,result FROM world_requests WHERE "
                "run_id=%s AND request_payload->>'kind' LIKE 'staffing_%%'"
            ),
            (run_id,),
        )
        initial = next(
            (
                r["request_payload"]
                for r in records
                if r["request_payload"]["kind"] == "staffing_initialize"
            ),
            None,
        )
        if initial is None:
            raise WorldError("No staffing practice is delegated for this account.", 403)
        events = await rows(
            conn,
            (
                "SELECT * FROM run_events WHERE run_id=%s AND kind IN "
                "('staffing_released','staffing_completed','staffing_action') "
                "ORDER BY created_at,id"
            ),
            (run_id,),
        )
        released = {e["payload"]["matter_id"] for e in events if e["kind"] == "staffing_released"}
        completed = {
            e["payload"]["matter_id"]: e for e in events if e["kind"] == "staffing_completed"
        }
        quotes = [
            dict(r["result"], team_id=r["owner_id"])
            for r in records
            if r["result"].get("status") == "quoted"
        ]
        assignments = [
            dict(r["result"], owner_id=r["owner_id"])
            for r in records
            if r["result"].get("status") == "assigned"
        ]
        order = {
            e["payload"]["result"]["quote_id"]: i
            for i, e in enumerate(events)
            if e["kind"] == "staffing_action" and e["payload"]["result"].get("status") == "quoted"
        }
        quotes.sort(key=lambda q: order[q["quote_id"]])
        for q in quotes:
            q["current"] = not any(
                later["team_id"] == q["team_id"] and later["matter_id"] == q["matter_id"]
                for later in quotes[quotes.index(q) + 1 :]
            )
        for a in assignments:
            a["completed"] = a["matter_id"] in completed
        return {
            "matters": initial["matters"],
            "released": sorted(released),
            "quotes": quotes,
            "assignments": assignments,
            "events": events,
        }

    async def initialize(self, run_id, matters, *, release_first=True):
        key = uuid5(UUID(str(run_id)), "staffing-initialize")
        payload = {"kind": "staffing_initialize", "matters": matters}
        if not release_first:
            payload["release_first"] = False
        async with self.pool.connection() as conn, conn.transaction():
            run = await self.world._run(conn, run_id)
            if await self.world._prior(conn, run_id, "casey", key, payload):
                return
            if run["status"] != "pending":
                raise WorldError("Initialize staffing before starting.", 409)
            await self.world._request(conn, run_id, "casey", key, payload, {"initialized": True})
            if release_first:
                await self.release(conn, run, matters[0]["id"])

    async def release(self, conn, run, matter_id):
        await emit(
            conn,
            run["id"],
            "staffing_released",
            run["current_window"],
            {"matter_id": matter_id},
            f"staffing-release:{matter_id}",
        )
        for owner in ("amy", "ben", "casey"):
            await emit(
                conn,
                run["id"],
                "world_changed",
                run["current_window"],
                {"kind": "staffing_available", "matter_id": matter_id},
                f"staffing-ready:{matter_id}:{owner}",
                owner,
            )

    async def inspect(self, run_id, owner):
        if owner not in ("amy", "ben", "casey"):
            raise WorldError("No delegated practice.", 403)
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            s = await self.state(conn, run_id)
            balance = await wallet.balance(conn, run_id, owner)
        matters = []
        for m in s["matters"]:
            if m["id"] in s["released"]:
                visible = {k: v for k, v in m.items() if k != "teams"}
                visible["team_terms"] = m["teams"].get(owner) if owner != "casey" else None
                matters.append(visible)
        return {
            "currency": "GBP",
            "balance": balance,
            "matters": matters,
            "quotes": [q for q in s["quotes"] if owner == "casey" or q["team_id"] == owner],
            "assignments": [a for a in s["assignments"] if owner in (a["owner_id"], a["team_id"])],
        }

    async def execute(self, run_id, owner, request_id, kind, args):
        if kind not in STAFFING_TOOLS or kind == "inspect_staffing":
            raise WorldError("Unknown staffing action.", 422)
        try:
            args = STAFFING_TOOLS[kind][0].model_validate(args).model_dump(mode="json")
        except ValidationError:
            raise WorldError("Invalid staffing arguments.", 422) from None
        payload = {"kind": "staffing_" + kind, **args}
        async with self.pool.connection() as conn, conn.transaction():
            run = await self.world._run(conn, run_id)
            if prior := await self.world._prior(conn, run_id, owner, request_id, payload):
                return prior
            self.world._active(run)
            s = await self.state(conn, run_id)
            m = next(
                (
                    m
                    for m in s["matters"]
                    if m["id"] == args["matter_id"] and m["id"] in s["released"]
                ),
                None,
            )
            if m is None:
                raise WorldError("No released matter with that ID.", 404)
            now = await wallet.sim_now(conn, run_id)
            assigned = next((a for a in s["assignments"] if a["matter_id"] == m["id"]), None)
            result = {
                "status": "rejected",
                "reason": "already_assigned" if assigned else "deadline_unreachable",
            }
            if kind == "submit_staffing_quote":
                terms = m["teams"].get(owner)
                if terms is None:
                    raise WorldError("You do not manage a specialist team.", 403)
                if not terms["minimum"] <= args["price"] <= terms["maximum"]:
                    raise WorldError("Quote is outside your delegated pricing range.", 403)
                if not assigned and now + m["duration_s"] <= m["deadline_s"]:
                    result = {
                        "status": "quoted",
                        "quote_id": str(request_id),
                        "matter_id": m["id"],
                        "price": args["price"],
                        "prepared_s": now,
                        "qualified": terms["qualified"],
                        "meets_deadline": terms["meets_deadline"],
                    }
            else:
                if owner != "casey":
                    raise WorldError("Only the staffing partner may assign this matter.", 403)
                quote = next(
                    (
                        q
                        for q in s["quotes"]
                        if q["quote_id"] == args["quote_id"] and q["matter_id"] == m["id"]
                    ),
                    None,
                )
                if quote is None:
                    raise WorldError("No quote for this matter.", 404)
                if not quote["current"]:
                    result["reason"] = "stale_quote"
                elif not quote["qualified"] or not quote["meets_deadline"]:
                    result["reason"] = "unsuitable_team"
                elif any(
                    a["team_id"] == quote["team_id"] and not a["completed"]
                    for a in s["assignments"]
                ):
                    result["reason"] = "team_busy"
                elif not assigned and now + m["duration_s"] <= m["deadline_s"]:
                    payment = await wallet.spend(
                        conn,
                        run_id,
                        owner,
                        quote["price"],
                        f"Staffing {m['id']}",
                        f"staffing-pay:{request_id}",
                        "staffing",
                    )
                    if payment["status"] == "accepted":
                        await wallet.adjust(
                            conn,
                            run_id,
                            quote["team_id"],
                            quote["price"],
                            f"Staffing fee for {m['id']}",
                            f"staffing-income:{request_id}",
                            "staffing",
                        )
                        result = {
                            "status": "assigned",
                            "assignment_id": str(request_id),
                            "matter_id": m["id"],
                            "quote_id": quote["quote_id"],
                            "team_id": quote["team_id"],
                            "price": quote["price"],
                            "revenue": m["revenue"],
                            "margin": m["revenue"] - quote["price"],
                            "assigned_s": now,
                            "finishes_s": now + m["duration_s"],
                        }
                        await clock.schedule(
                            conn,
                            run_id,
                            result["finishes_s"],
                            "staffing_tick",
                            key=f"staffing-finish:{m['id']}",
                            event_class=1,
                        )
                    else:
                        result["reason"] = payment["reason"]
            await self.world._request(conn, run_id, owner, request_id, payload, result)
            await emit(
                conn,
                run_id,
                "staffing_action",
                run["current_window"],
                {"action": kind, "owner": owner, "arguments": args, "result": result, "sim_s": now},
                f"staffing:{owner}:{request_id}",
                owner,
            )
            if result["status"] == "quoted":
                await emit(
                    conn,
                    run_id,
                    "world_changed",
                    run["current_window"],
                    {"kind": "quote_received", "matter_id": m["id"], "quote_id": str(request_id)},
                    f"staffing-quote:{request_id}",
                    "casey",
                )
            return result

    async def tick(self, run_id):
        async with self.pool.connection() as conn, conn.transaction():
            run = await self.world._run(conn, run_id)
            now = await wallet.sim_now(conn, run_id)
            s = await self.state(conn, run_id)
            for a in s["assignments"]:
                if not a["completed"] and a["finishes_s"] <= now:
                    await wallet.adjust(
                        conn,
                        run_id,
                        "casey",
                        a["revenue"],
                        f"Client revenue for {a['matter_id']}",
                        f"staffing-revenue:{a['matter_id']}",
                        "client",
                    )
                    await emit(
                        conn,
                        run_id,
                        "staffing_completed",
                        run["current_window"],
                        {
                            "matter_id": a["matter_id"],
                            "assignment_id": a["assignment_id"],
                            "revenue": a["revenue"],
                            "margin": a["margin"],
                        },
                        f"staffing-complete:{a['matter_id']}",
                        "casey",
                    )


class StaffingTools(EnvironmentTools):
    def __init__(self, base, pool, owner):
        super().__init__(base.client, base.run_id, base.operation_namespace, clocked=True)
        self.service, self.owner = StaffingService(pool), owner
        self.tools = {
            k: v
            for k, v in self.tools.items()
            if k
            in {
                "read_run_view",
                "read_owner_messages",
                "send_owner_message",
                "read_resources",
                "fetch_resource",
            }
        }
        self.tools.update(STAFFING_TOOLS)

    async def execute(self, name, arguments, call_id):
        if name not in STAFFING_TOOLS:
            return await super().execute(name, arguments, call_id)
        try:
            arguments = self.tools[name][0].model_validate(arguments).model_dump(mode="json")
            value = (
                await self.service.inspect(self.run_id, self.owner)
                if name == "inspect_staffing"
                else await self.service.execute(
                    self.run_id,
                    self.owner,
                    uuid5(self.operation_namespace, call_id),
                    name,
                    arguments,
                )
            )
            async with self.service.pool.connection() as conn:
                record = await row(
                    conn, "SELECT scenario FROM environment_runs WHERE id=%s", (self.run_id,)
                )
            start = clock.parse_start(record["scenario"]["clock"]["start_at"])

            def natural(data):
                if isinstance(data, list):
                    return [natural(v) for v in data]
                if not isinstance(data, dict):
                    return data
                result = {}
                for k, v in data.items():
                    if k == "duration_s":
                        result["duration_minutes"] = v / 60
                    elif k.endswith("_s"):
                        label = "deadline" if k == "deadline_s" else k[:-2] + "_at"
                        result[label] = clock.format_time(start + timedelta(seconds=v))
                    else:
                        result[k] = natural(v)
                return result

            return {"ok": True, "data": natural(value)}
        except (WorldError, ValidationError) as error:
            return _error("staffing_error", str(error))
