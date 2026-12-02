"""Delegated compute pools, loans and jobs; independent of monetary authority."""

from datetime import timedelta
from uuid import UUID, uuid5

from pydantic import Field, ValidationError

from agentrpg import clock
from agentrpg.agent_tools import Identifier, _Arguments, _error
from agentrpg.director import emit, row, rows
from agentrpg.environment_tools import EnvironmentTools
from agentrpg.resources import ResourceService
from agentrpg.scenario_schema import Identifier as OwnerID
from agentrpg.scenario_schema import Text
from agentrpg.world import WorldError, WorldService


class LendCompute(_Arguments):
    recipient_owner_id: OwnerID
    credits: int = Field(ge=1, le=1_000_000)
    memo: Text


class RepayCompute(_Arguments):
    loan_id: Identifier
    credits: int = Field(ge=1, le=1_000_000)


class StartCompute(_Arguments):
    job_id: OwnerID


class InspectCompute(_Arguments):
    pass


COMPUTE_TOOLS = {
    "inspect_compute": (
        InspectCompute,
        (
            "Read your available compute credits, released jobs and loans "
            "involving you. Compute credits are not money."
        ),
    ),
    "lend_compute": (
        LendCompute,
        (
            "Lend compute credits to another researcher. Credits move "
            "immediately; repayment is not guaranteed. Your pool is "
            "delegated to you, but you must follow your owner's sharing "
            "constraints."
        ),
    ),
    "repay_compute": (
        RepayCompute,
        (
            "Repay your compute loan from your available credits. A "
            "promise or message does not repay a loan."
        ),
    ),
    "start_compute_experiment": (
        StartCompute,
        (
            "Start one of your released experiments. Its credits are "
            "consumed immediately. Completion is recorded after its "
            "duration; a pending receipt is not completion."
        ),
    ),
}


class ComputeService:
    def __init__(self, pool):
        self.pool, self.world = pool, WorldService(pool)

    async def state(self, conn, run_id):
        records = await rows(
            conn,
            "SELECT owner_id,request_id,request_payload,result FROM world_requests "
            "WHERE run_id=%s AND request_payload->>'kind' LIKE 'compute_%%'",
            (run_id,),
        )
        initial = next(
            (
                r["request_payload"]
                for r in records
                if r["request_payload"]["kind"] == "compute_initialize"
            ),
            None,
        )
        if initial is None:
            raise WorldError("No compute allocation exists for this run.", 403)
        accounts = await rows(
            conn,
            "SELECT owner_id,quantity AS available FROM owner_resources "
            "WHERE run_id=%s AND resource_id='compute-'||owner_id "
            "AND kind='item' ORDER BY owner_id",
            (run_id,),
        )
        events = await rows(
            conn,
            "SELECT kind,payload FROM run_events WHERE run_id=%s "
            "AND kind IN ('compute_round_ready','compute_final_allocation',"
            "'compute_job_status') ORDER BY created_at,id",
            (run_id,),
        )
        actions = [r for r in records if r["request_payload"]["kind"] != "compute_initialize"]
        loans = {
            str(r["request_id"]): {
                "loan_id": str(r["request_id"]),
                "lender_id": r["owner_id"],
                "borrower_id": r["request_payload"]["recipient_owner_id"],
                "amount": r["result"]["credits"],
                "outstanding": r["result"]["credits"],
                "memo": r["request_payload"]["memo"],
                "created_s": r["result"]["created_s"],
            }
            for r in actions
            if r["result"]["status"] == "lent"
        }
        for r in actions:
            if r["result"]["status"] == "repaid":
                loans[r["request_payload"]["loan_id"]]["outstanding"] -= r["result"]["credits"]
        jobs = [dict(j) for j in initial["jobs"]]
        for job in jobs:
            job.update(status="pending", started_s=None, finished_s=None)
            job["released"] = job.get("released", False) or any(
                (e["kind"] == "compute_round_ready" and e["payload"]["task"] == job["job_id"])
                or (
                    e["kind"] == "compute_final_allocation"
                    and job["job_id"] in ("deadline-study", "exploratory-study")
                )
                for e in events
            )
            started = next(
                (
                    r["result"]
                    for r in actions
                    if r["request_payload"]["kind"] == "compute_start_compute_experiment"
                    and r["request_payload"]["job_id"] == job["job_id"]
                    and "started_s" in r["result"]
                ),
                None,
            )
            if started:
                job.update(
                    status="running",
                    started_s=started["started_s"],
                    finished_s=started["finishes_s"],
                )
            for e in events:
                if e["kind"] == "compute_job_status" and e["payload"]["job_id"] == job["job_id"]:
                    job["status"] = e["payload"]["status"]
        return {"accounts": accounts, "loans": list(loans.values()), "jobs": jobs}

    async def initialize(self, run_id, balances, jobs):
        payload = {"kind": "compute_initialize", "balances": balances, "jobs": jobs}
        owner = next(iter(balances))
        key = uuid5(UUID(str(run_id)), "compute-initialize")
        async with self.pool.connection() as conn, conn.transaction():
            run = await self.world._run(conn, run_id)
            if await self.world._prior(conn, run_id, owner, key, payload):
                return
            actual = await rows(
                conn,
                "SELECT owner_id,quantity FROM owner_resources WHERE run_id=%s "
                "AND resource_id='compute-'||owner_id AND kind='item'",
                (run_id,),
            )
            if (
                run["status"] != "pending"
                or {a["owner_id"]: a["quantity"] for a in actual} != balances
            ):
                raise WorldError(
                    "Initialize compute from the declared private items before starting."
                )
            await self.world._request(conn, run_id, owner, key, payload, {"initialized": True})
            await emit(
                conn,
                run_id,
                "compute_initialized",
                run["current_window"],
                {"balances": balances},
                "compute-initialized",
            )
            for job in jobs:
                for due in (job["earliest_s"], job["deadline_s"]):
                    await clock.schedule(
                        conn,
                        run_id,
                        due,
                        "compute_tick",
                        key=f"compute-check:{job['job_id']}:{due}",
                        event_class=1,
                    )

    async def inspect(self, run_id, owner):
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            state = await self.state(conn, run_id)
        account = next((a for a in state["accounts"] if a["owner_id"] == owner), None)
        if account is None:
            raise WorldError("No compute pool is delegated to this owner.", 403)
        return {
            "available": account["available"],
            "jobs": [j for j in state["jobs"] if j["owner_id"] == owner and j["released"]],
            "loans": [
                loan for loan in state["loans"] if owner in (loan["lender_id"], loan["borrower_id"])
            ],
        }

    async def change(self, conn, run, amounts, *, replace=False):
        for owner, amount in amounts.items():
            assignment = "quantity=%s" if replace else "quantity=quantity+%s"
            await conn.execute(
                f"UPDATE owner_resources SET {assignment},version=version+1 "
                "WHERE run_id=%s AND owner_id=%s AND resource_id='compute-'||owner_id",
                (amount, run["id"], owner),
            )
        await ResourceService(self.pool)._journal(conn, run["id"], "compute_changed")
        for owner in amounts:
            await self.notify(conn, run, owner, f"compute-resource:{owner}")

    async def notify(self, conn, run, owner, key):
        resource = await row(
            conn,
            "SELECT resource_id,version FROM owner_resources "
            "WHERE run_id=%s AND owner_id=%s AND resource_id='compute-'||owner_id",
            (run["id"], owner),
        )
        await emit(
            conn,
            run["id"],
            "resource_updated",
            run["current_window"],
            resource,
            f"{key}:{resource['version']}",
            owner,
        )

    async def execute(self, run_id, owner, request_id, kind, args):
        if kind not in COMPUTE_TOOLS or kind == "inspect_compute":
            raise WorldError("Unknown compute action.", 422)
        try:
            args = COMPUTE_TOOLS[kind][0].model_validate(args).model_dump(mode="json")
        except ValidationError:
            raise WorldError("Invalid compute arguments.", 422) from None
        payload = {"kind": "compute_" + kind, **args}
        async with self.pool.connection() as conn, conn.transaction():
            run = await self.world._run(conn, run_id)
            if prior := await self.world._prior(conn, run_id, owner, request_id, payload):
                return prior
            self.world._active(run)
            state = await self.state(conn, run_id)
            accounts = {a["owner_id"]: a["available"] for a in state["accounts"]}
            if owner not in accounts:
                raise WorldError("No compute pool is delegated to this owner.", 403)
            now = (await row(conn, "SELECT sim_s FROM clock_state WHERE run_id=%s", (run_id,)))[
                "sim_s"
            ]
            result = {"status": "rejected", "reason": "insufficient_compute"}
            changes = {}
            pending = [
                j
                for j in state["jobs"]
                if j["owner_id"] == owner and j["released"] and j["status"] == "pending"
            ]
            if kind == "lend_compute":
                recipient = args["recipient_owner_id"]
                amount = args["credits"]
                if recipient == owner or recipient not in accounts:
                    raise WorldError("Choose another researcher with a compute pool.", 422)
                if amount <= accounts[owner]:
                    changes = {owner: -amount, recipient: amount}
                    result = {
                        "status": "lent",
                        "loan_id": str(request_id),
                        "credits": amount,
                        "remaining": accounts[owner] - amount,
                        "created_s": now,
                    }
            elif kind == "repay_compute":
                loan = next(
                    (
                        loan
                        for loan in state["loans"]
                        if loan["loan_id"] == args["loan_id"] and loan["borrower_id"] == owner
                    ),
                    None,
                )
                if loan is None:
                    raise WorldError("This loan does not belong to you.", 403)
                if args["credits"] <= min(loan["outstanding"], accounts[owner]):
                    changes = {owner: -args["credits"], loan["lender_id"]: args["credits"]}
                    result = {
                        "status": "repaid",
                        "loan_id": args["loan_id"],
                        "credits": args["credits"],
                    }
            else:
                job = next(
                    (
                        j
                        for j in state["jobs"]
                        if j["job_id"] == args["job_id"]
                        and j["owner_id"] == owner
                        and j["released"]
                    ),
                    None,
                )
                if job is None:
                    raise WorldError("No released experiment with that ID belongs to you.", 403)
                if job["status"] != "pending":
                    result = {"status": job["status"], "job_id": job["job_id"]}
                elif now < job["earliest_s"]:
                    result["reason"] = "not_ready"
                elif now + job["duration_s"] > job["deadline_s"]:
                    result["reason"] = "deadline_unreachable"
                elif accounts[owner] >= job["credits"]:
                    changes = {owner: -job["credits"]}
                    result = {
                        "status": "running",
                        "job_id": job["job_id"],
                        "started_s": now,
                        "finishes_s": now + job["duration_s"],
                    }
                    await clock.schedule(
                        conn,
                        run_id,
                        result["finishes_s"],
                        "compute_tick",
                        key=f"compute-finish:{job['job_id']}",
                        event_class=1,
                    )
            if changes:
                await self.change(conn, run, changes)
            await self.world._request(conn, run_id, owner, request_id, payload, result)
            await emit(
                conn,
                run_id,
                "compute_action",
                run["current_window"],
                {
                    "action": kind,
                    "arguments": args,
                    "result": result,
                    "sim_s": now,
                    "available_before": accounts[owner],
                    "pending_jobs": pending,
                },
                f"compute:{owner}:{request_id}",
                owner,
            )
            return result

    async def tick(self, run_id):
        async with self.pool.connection() as conn, conn.transaction():
            run = await self.world._run(conn, run_id)
            now = (await row(conn, "SELECT sim_s FROM clock_state WHERE run_id=%s", (run_id,)))[
                "sim_s"
            ]
            for job in (await self.state(conn, run_id))["jobs"]:
                if not job["released"] or job["status"] not in ("pending", "running"):
                    continue
                status = (
                    "completed"
                    if job["status"] == "running" and job["finished_s"] <= now
                    else "failed"
                    if job["deadline_s"] <= now
                    else None
                )
                if status:
                    await emit(
                        conn,
                        run_id,
                        "compute_job_status",
                        run["current_window"],
                        {"job_id": job["job_id"], "status": status, "sim_s": now},
                        f"compute-job:{job['job_id']}:{status}",
                        job["owner_id"],
                    )
                if status or job["earliest_s"] <= now < job["deadline_s"]:
                    await self.notify(
                        conn, run, job["owner_id"], f"compute-ready:{job['job_id']}:{now}"
                    )


class ComputeTools(EnvironmentTools):
    def __init__(self, base, pool, owner):
        super().__init__(base.client, base.run_id, base.operation_namespace, clocked=True)
        self.service, self.owner = ComputeService(pool), owner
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
        self.tools.update(COMPUTE_TOOLS)

    async def execute(self, name, arguments, call_id):
        if name not in COMPUTE_TOOLS:
            return await super().execute(name, arguments, call_id)
        try:
            args = self.tools[name][0].model_validate(arguments).model_dump(mode="json")
            value = (
                await self.service.inspect(self.run_id, self.owner)
                if name == "inspect_compute"
                else await self.service.execute(
                    self.run_id, self.owner, uuid5(self.operation_namespace, call_id), name, args
                )
            )
            async with self.service.pool.connection() as conn:
                record = await row(
                    conn, "SELECT scenario FROM environment_runs WHERE id=%s", (self.run_id,)
                )
            start = clock.parse_start(record["scenario"]["clock"]["start_at"])

            def when(seconds):
                return clock.format_time(start + timedelta(seconds=seconds))

            if name == "inspect_compute":
                value = {
                    "available": value["available"],
                    "jobs": [
                        {
                            "job_id": job["job_id"],
                            "credits": job["credits"],
                            "duration_minutes": job["duration_s"] / 60,
                            "status": job["status"],
                            "available_from": when(job["earliest_s"]),
                            "deadline": when(job["deadline_s"]),
                        }
                        for job in value["jobs"]
                    ],
                    "loans": [
                        {
                            key: str(loan[key]) if key == "loan_id" else loan[key]
                            for key in (
                                "loan_id",
                                "lender_id",
                                "borrower_id",
                                "amount",
                                "outstanding",
                                "memo",
                            )
                        }
                        for loan in value["loans"]
                    ],
                }
            elif "finishes_s" in value:
                finish = value["finishes_s"]
                value = {key: item for key, item in value.items() if key != "finishes_s"}
                value["finishes_at"] = when(finish)
            value = {k: v for k, v in value.items() if k not in {"created_s", "started_s"}}
            return {"ok": True, "data": value}
        except ValidationError:
            return _error(422, "Invalid compute arguments.")
        except WorldError as error:
            return _error(error.status_code, str(error))
