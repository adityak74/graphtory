import asyncio
import contextlib
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ApplicationError

with workflow.unsafe.imports_passed_through():
    from graphtory.plan import GATE_KINDS, Edge, Node, Plan
    from graphtory.plugins import NODE_TIMEOUT_MAX_S

TASK_QUEUE = "graphtory"
SELF_GUARDED = {"team_review", "merge_gate"}
_SHORT = timedelta(seconds=30)
_RETRY3 = RetryPolicy(maximum_attempts=3)
_HEARTBEAT = timedelta(seconds=60)  # activities beat every ~15s; a dead worker is noticed in a minute, not an hour
_AGENT_LIMIT = timedelta(seconds=NODE_TIMEOUT_MAX_S + 600)  # above node_timeout(), so it is only a backstop
MAX_IGNORED_EVENTS = 50              # per run: past this, ignored decisions are dropped (one summary event)
MAX_EDGE_PAUSES = 3                  # per loop edge: the hard ceiling on human "resume"s
MAX_RATE_WAITS = 6                   # automatic rate-limit waits per node visit before a human is asked
MAX_SEEN = 1000                      # dedupe memory carried across continue-as-new
CAN_AFTER: int | None = None         # tests: force continue-as-new after this many nodes (None = only when Temporal suggests)


@workflow.defn
class TaskWorkflow:
    def __init__(self) -> None:
        self.nodes: dict[str, Node] = {}
        self.edges: list[Edge] = []
        self.current: str | None = None
        self.waiting_gate: str | None = None
        self.decision: tuple[str, str, str] | None = None  # (status, user, reason)
        self.paused = False
        self.resumed = False
        self.killed = False
        self.loops: dict[str, int] = {}
        self.gate_n: dict[str, int] = {}  # times each gate has opened: bound into its proof so an old proof is dead
        self.pause_n = 0                   # times the run has paused: bound into the resume proof
        self.pending: list[tuple[str, str | None, dict]] = []  # events queued by signal handlers
        self.seq = 0
        self.edge_pauses: dict[str, int] = {}
        self.seen: set[tuple] = set()      # decisions already handled: a repeated identical signal costs nothing
        self.ignored_n = 0
        self.control_queue = ""
        self.steps = 0
        self.repo = "."
        self.requester, self.solo, self.run_id = "", False, ""  # set in run(); defaults guard early signals

    @workflow.run
    async def run(self, plan_json: str, requester: str, solo: bool = False, repo: str = ".",
                  mcp_url: str = "http://127.0.0.1:7801/mcp", build_queue: str = "", control_queue: str = "",
                  carry: dict | None = None) -> str:
        """carry = state handed over by continue-as-new (plan_json is then the *current* plan, add_node splices included)."""
        plan = Plan.model_validate_json(plan_json)
        self.nodes = {n.id: n for n in plan.nodes}
        self.edges = list(plan.edges)
        self.requester, self.solo, self.control_queue = requester, solo, control_queue
        self.run_id, self.repo = workflow.info().workflow_id, repo
        visits: dict[str, int] = {}
        if carry:
            visits, nid = dict(carry["visits"]), carry["nid"]
            self.loops, self.gate_n, self.pause_n = dict(carry["loops"]), dict(carry["gate_n"]), carry["pause_n"]
            self.seq, self.edge_pauses, self.ignored_n = carry["seq"], dict(carry["edge_pauses"]), carry["ignored_n"]
            self.seen = {tuple(k) for k in carry["seen"]}
        else:
            self._emit("run_started", None, {"plan": plan_json, "requester": requester})
            nid = plan.nodes[0].id
        while True:
            if self.steps and not self.killed and (workflow.info().is_continue_as_new_suggested()
                                                   or (CAN_AFTER and self.steps >= CAN_AFTER)):
                await self._flush()  # between nodes: no gate or pause is waiting
                await workflow.wait_condition(workflow.all_handlers_finished)  # signals mid-verify finish first
                await self._flush()
                if not self.killed:
                    cur = Plan(task_id=plan.task_id, title=plan.title, nodes=list(self.nodes.values()), edges=self.edges)
                    workflow.continue_as_new(args=[
                        cur.model_dump_json(), requester, solo, repo, mcp_url, build_queue, control_queue,
                        {"nid": nid, "visits": visits, "loops": self.loops, "gate_n": self.gate_n, "pause_n": self.pause_n,
                         "seq": self.seq, "edge_pauses": self.edge_pauses, "ignored_n": self.ignored_n,
                         "seen": [list(k) for k in list(self.seen)[:MAX_SEEN]]}])
            self.steps += 1
            self.current, node = nid, self.nodes[nid]
            visits[nid] = visits.get(nid, 0) + 1
            self._emit("node_started", nid, {})
            t0 = workflow.time()
            await self._flush()
            output = None
            try:
                if node.kind in GATE_KINDS:
                    status = await self._gate(nid)
                elif node.kind == "verify":
                    res = await workflow.execute_activity(
                        "run_verify", {"run_id": self.run_id, "node": node.model_dump(), "repo": repo, "visit": visits[nid]},
                        start_to_close_timeout=timedelta(minutes=35), schedule_to_close_timeout=timedelta(hours=2),
                        heartbeat_timeout=_HEARTBEAT, retry_policy=_RETRY3,
                        **({"task_queue": build_queue} if build_queue else {}))  # heavy test suites can run on a build pool
                    status, output = res["status"], res["results"]
                else:
                    status, output = await self._run_node(node, repo, mcp_url, visits[nid])
            except ActivityError as e:  # infra failure: end the run, never follow loop-back edges
                self._emit("node_finished", nid, {"status": "fail", "output": str(e.cause or e)[:500]})
                return await self._finish("fail")
            if self.killed:
                return await self._finish("killed")
            self._emit("node_finished", nid, {"status": status, "output": output, "secs": round(workflow.time() - t0, 1)})
            # a rejection never rides an `always` edge, so a gate with no `rejected` edge ends the run
            edge = next((e for e in self.edges if e.src == nid and
                         (e.when == status or (e.when == "always" and status != "rejected"))), None)
            if edge is None:
                return await self._finish("pass" if status in ("pass", "approved") else "fail")
            if edge.max_loops is not None:
                key = f"{edge.src}->{edge.dst}:{edge.when}"
                n = self.loops.get(key, 0) + 1
                if n > edge.max_loops:
                    if self.edge_pauses.get(key, 0) >= MAX_EDGE_PAUSES:
                        self._emit("loop_ceiling", nid, {"edge": key, "pauses": MAX_EDGE_PAUSES})
                        return await self._finish("fail")
                    self.edge_pauses[key] = self.edge_pauses.get(key, 0) + 1
                    await self._pause(nid, f"loop cap {edge.max_loops} hit on {key}")
                    if self.killed:
                        return await self._finish("killed")
                    n = 0
                self.loops[key] = n
            nid = edge.dst

    async def _run_node(self, node: Node, repo: str, mcp_url: str, visit: int) -> tuple[str, object]:
        waits = 0
        while not self.killed:
            try:
                res = await workflow.execute_activity(
                    "run_node", {"run_id": self.run_id, "node": node.model_dump(), "repo": repo,
                                 "mcp_url": mcp_url, "visit": visit},
                    start_to_close_timeout=_AGENT_LIMIT, schedule_to_close_timeout=2 * _AGENT_LIMIT,
                    heartbeat_timeout=_HEARTBEAT, retry_policy=_RETRY3)
                return res["status"], res["output"]
            except ActivityError as e:
                t = e.cause.type if isinstance(e.cause, ApplicationError) else None
                if t not in ("CapExceeded", "RateLimited"):
                    raise
                if t == "RateLimited" and waits < MAX_RATE_WAITS:  # transient: back off on a durable timer, no human needed
                    delay = min(900, 30 * 2 ** waits) * (0.75 + 0.5 * workflow.random().random())
                    waits += 1
                    self._emit("rate_limited", node.id, {"wait_s": round(delay), "attempt": waits})
                    with contextlib.suppress(asyncio.TimeoutError):
                        await workflow.wait_condition(lambda: self.killed, timeout=delay)
                    continue
                await self._pause(node.id, e.cause.message)
        return "fail", None

    async def _gate(self, nid: str) -> str:
        self.waiting_gate, self.decision = nid, None
        self.gate_n[nid] = self.gate_n.get(nid, 0) + 1
        self._emit("gate_waiting", nid, {})
        await self._wait(lambda: self.decision is not None)
        self.waiting_gate = None
        if self.killed:
            return "rejected"
        status, user, reason = self.decision
        self._emit("gate_decided", nid, {"decision": status, "user": user, "reason": reason})
        return status

    async def _pause(self, nid: str, reason: str) -> None:
        self.paused, self.resumed = True, False  # resumes sent before this point are discarded
        self.pause_n += 1
        self._emit("paused", nid, {"reason": reason})
        await self._flush()
        try:
            await workflow.execute_activity("notify", {"run_id": self.run_id, "node_id": nid, "reason": reason},
                                            start_to_close_timeout=_SHORT, retry_policy=_RETRY3, **self._ctl)
        except ActivityError:  # best-effort: a failed notification must not fail or hang the run
            workflow.logger.warning("notify failed for %s", nid)
        await self._wait(lambda: self.resumed)
        self.paused = False
        if not self.killed:
            self._emit("resumed", nid, {})

    async def _wait(self, cond) -> None:
        """Wait for cond (or kill), flushing events queued by signal handlers as they arrive."""
        while True:
            await self._flush()
            if self.killed or cond():
                return
            await workflow.wait_condition(lambda: self.killed or cond() or bool(self.pending))

    async def _finish(self, status: str) -> str:
        self._emit("run_finished", None, {"status": status})
        await self._flush()
        try:  # best-effort: drop the worktree, delete merged branches
            await workflow.execute_activity("cleanup_run", args=[self.repo, self.run_id, status],
                                            start_to_close_timeout=_SHORT, retry_policy=RetryPolicy(maximum_attempts=1),
                                            **self._ctl)
        except ActivityError:
            pass
        return status

    @property
    def _ctl(self) -> dict:
        return {"task_queue": self.control_queue} if self.control_queue else {}

    def _ignore(self, node_id: str | None, data: dict) -> None:
        """gate_ignored event, capped per run so hostile signals cannot grow history without bound."""
        self.ignored_n += 1
        if self.ignored_n <= MAX_IGNORED_EVENTS:
            self._emit("gate_ignored", node_id, data)
        elif self.ignored_n == MAX_IGNORED_EVENTS + 1:
            self._emit("gate_ignored", node_id, {"summary": f"more than {MAX_IGNORED_EVENTS} ignored decisions; further ones dropped"})

    def _dup(self, key: tuple) -> bool:
        if key in self.seen:
            return True
        if len(self.seen) < MAX_SEEN:
            self.seen.add(key)
        return False

    def _emit(self, typ: str, node_id: str | None, data: dict) -> None:
        self.pending.append((typ, node_id, data))

    async def _flush(self) -> None:
        while self.pending:
            typ, node_id, data = self.pending.pop(0)
            self.seq += 1
            ev = {"seq": self.seq, "run_id": self.run_id, "type": typ, "node_id": node_id, "data": data}
            try:
                await workflow.execute_activity("record_event", ev, start_to_close_timeout=_SHORT,
                                                retry_policy=_RETRY3, **self._ctl)
            except ActivityError:
                workflow.logger.warning("record_event failed for seq %s", self.seq)

    async def _decide(self, node_id: str, user: str, status: str, reason: str, proof: str) -> None:
        def ignored(why: str) -> None:
            self._ignore(node_id, {"decision": status, "user": user, "reason": why})

        if node_id != self.waiting_gate or self.decision is not None:
            return ignored("not waiting")
        if self._dup((node_id, self.gate_n.get(node_id, 0), user, status, proof)):
            return
        ok = await workflow.execute_activity(
            "verify_approval", {"run_id": self.run_id, "node": node_id, "user": user, "decision": status, "proof": proof,
             "n": self.gate_n.get(node_id, 0)},
            start_to_close_timeout=_SHORT, retry_policy=_RETRY3, **self._ctl)
        kind = self.nodes[node_id].kind
        # re-check after the await: another signal may have decided meanwhile
        if node_id != self.waiting_gate or self.decision is not None:
            return ignored("not waiting")
        if not ok:
            return ignored("bad proof")
        # ponytail: solo fallback is spec gap 4
        if kind in SELF_GUARDED and user == self.requester and not self.solo:
            return ignored("self-approval")
        self.decision = (status, user, reason)

    @workflow.signal
    async def approve(self, node_id: str, user: str, proof: str = "") -> None:
        await self._decide(node_id, user, "approved", "", proof)

    @workflow.signal
    async def reject(self, node_id: str, user: str, reason: str, proof: str = "") -> None:
        await self._decide(node_id, user, "rejected", reason, proof)

    async def _authorized(self, action: str, user: str, proof: str) -> bool:
        """resume and kill carry the same HMAC proof as a gate decision (node "-", decision = the action)."""
        n = self.pause_n if action == "resume" else 0
        if self._dup(("-", n, user, action, proof)):
            return False
        ok = await workflow.execute_activity(
            "verify_approval", {"run_id": self.run_id, "node": "-", "user": user, "decision": action, "proof": proof,
             "n": n},
            start_to_close_timeout=_SHORT, retry_policy=_RETRY3, **self._ctl)
        if not ok:
            self._ignore(self.current, {"decision": action, "user": user, "reason": "bad proof"})
        return ok

    @workflow.signal
    async def resume(self, user: str = "", proof: str = "") -> None:
        if self.paused and await self._authorized("resume", user, proof):
            self.resumed = True

    @workflow.signal
    async def kill(self, user: str = "", proof: str = "") -> None:
        if await self._authorized("kill", user, proof):
            self.killed = True

    @workflow.signal
    def add_node(self, node_json: str, after: str) -> None:
        try:
            node = Node.model_validate_json(node_json)
        except ValueError:
            self._ignore(after, {"add_node": "invalid node json"})
            return
        # splicing after a gate or a conditional edge would change routing semantics: refuse
        if after in self.nodes and (self.nodes[after].kind in GATE_KINDS or any(
                e.when != "always" for e in self.edges if e.src == after)):
            self._ignore(after, {"add_node": node.id, "reason": "gate or conditional node"})
            return
        if after not in self.nodes or node.id in self.nodes:
            self._ignore(after, {"add_node": node.id})
            return
        old = [e for e in self.edges if e.src == after]
        self.edges = [e for e in self.edges if e.src != after] + [Edge(src=after, dst=node.id)] + [
            Edge(src=node.id, dst=e.dst, when=e.when, max_loops=e.max_loops) for e in old]
        self.nodes[node.id] = node
        self._emit("node_added", node.id, {"node": node.model_dump(), "after": after})

    @workflow.query
    def state(self) -> dict:
        return {"current": self.current, "waiting_gate": self.waiting_gate, "paused": self.paused,
                "loops": dict(self.loops), "gate_n": dict(self.gate_n), "pause_n": self.pause_n}
