from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ApplicationError

with workflow.unsafe.imports_passed_through():
    from graphtory.plan import GATE_KINDS, Edge, Node, Plan

TASK_QUEUE = "graphtory"
SELF_GUARDED = {"team_review", "merge_gate"}
_SHORT = timedelta(seconds=30)
_RETRY3 = RetryPolicy(maximum_attempts=3)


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
        self.requester, self.solo, self.run_id = "", False, ""  # set in run(); defaults guard early signals

    @workflow.run
    async def run(self, plan_json: str, requester: str, solo: bool = False, repo: str = ".",
                  mcp_url: str = "http://127.0.0.1:7801/mcp", build_queue: str = "") -> str:
        plan = Plan.model_validate_json(plan_json)
        self.nodes = {n.id: n for n in plan.nodes}
        self.edges = list(plan.edges)
        self.requester, self.solo = requester, solo
        self.run_id = workflow.info().workflow_id
        visits: dict[str, int] = {}
        self._emit("run_started", None, {"plan": plan_json, "requester": requester})
        nid = plan.nodes[0].id
        while True:
            self.current, node = nid, self.nodes[nid]
            visits[nid] = visits.get(nid, 0) + 1
            self._emit("node_started", nid, {})
            await self._flush()
            output = None
            try:
                if node.kind in GATE_KINDS:
                    status = await self._gate(nid)
                elif node.kind == "verify":
                    res = await workflow.execute_activity(
                        "run_verify", {"run_id": self.run_id, "node": node.model_dump(), "repo": repo},
                        start_to_close_timeout=timedelta(minutes=30), retry_policy=_RETRY3,
                        **({"task_queue": build_queue} if build_queue else {}))  # heavy test suites can run on a build pool
                    status, output = res["status"], res["results"]
                else:
                    status, output = await self._run_node(node, repo, mcp_url, visits[nid])
            except ActivityError as e:  # infra failure: end the run, never follow loop-back edges
                self._emit("node_finished", nid, {"status": "fail", "output": str(e.cause or e)[:500]})
                return await self._finish("fail")
            if self.killed:
                return await self._finish("killed")
            self._emit("node_finished", nid, {"status": status, "output": output})
            # a rejection never rides an `always` edge, so a gate with no `rejected` edge ends the run
            edge = next((e for e in self.edges if e.src == nid and
                         (e.when == status or (e.when == "always" and status != "rejected"))), None)
            if edge is None:
                return await self._finish("pass" if status in ("pass", "approved") else "fail")
            if edge.max_loops is not None:
                key = f"{edge.src}->{edge.dst}:{edge.when}"
                n = self.loops.get(key, 0) + 1
                if n > edge.max_loops:
                    await self._pause(nid, f"loop cap {edge.max_loops} hit on {key}")
                    if self.killed:
                        return await self._finish("killed")
                    n = 0
                self.loops[key] = n
            nid = edge.dst

    async def _run_node(self, node: Node, repo: str, mcp_url: str, visit: int) -> tuple[str, object]:
        while not self.killed:
            try:
                res = await workflow.execute_activity(
                    "run_node", {"run_id": self.run_id, "node": node.model_dump(), "repo": repo,
                                 "mcp_url": mcp_url, "visit": visit},
                    start_to_close_timeout=timedelta(hours=1), retry_policy=_RETRY3)
                return res["status"], res["output"]
            except ActivityError as e:
                if not (isinstance(e.cause, ApplicationError) and e.cause.type == "CapExceeded"):
                    raise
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
                                            start_to_close_timeout=_SHORT, retry_policy=_RETRY3)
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
        return status

    def _emit(self, typ: str, node_id: str | None, data: dict) -> None:
        self.pending.append((typ, node_id, data))

    async def _flush(self) -> None:
        while self.pending:
            typ, node_id, data = self.pending.pop(0)
            self.seq += 1
            ev = {"seq": self.seq, "run_id": self.run_id, "type": typ, "node_id": node_id, "data": data}
            try:
                await workflow.execute_activity("record_event", ev, start_to_close_timeout=_SHORT,
                                                retry_policy=_RETRY3)
            except ActivityError:
                workflow.logger.warning("record_event failed for seq %s", self.seq)

    async def _decide(self, node_id: str, user: str, status: str, reason: str, proof: str) -> None:
        def ignored(why: str) -> None:
            self._emit("gate_ignored", node_id, {"decision": status, "user": user, "reason": why})

        if node_id != self.waiting_gate or self.decision is not None:
            return ignored("not waiting")
        ok = await workflow.execute_activity(
            "verify_approval", {"run_id": self.run_id, "node": node_id, "user": user, "decision": status, "proof": proof,
             "n": self.gate_n.get(node_id, 0)},
            start_to_close_timeout=timedelta(seconds=30), retry_policy=_RETRY3)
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
        ok = await workflow.execute_activity(
            "verify_approval", {"run_id": self.run_id, "node": "-", "user": user, "decision": action, "proof": proof,
             "n": self.pause_n if action == "resume" else 0},
            start_to_close_timeout=timedelta(seconds=30), retry_policy=_RETRY3)
        if not ok:
            self._emit("gate_ignored", self.current, {"decision": action, "user": user, "reason": "bad proof"})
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
            self._emit("gate_ignored", after, {"add_node": "invalid node json"})
            return
        # splicing after a gate or a conditional edge would change routing semantics: refuse
        if after in self.nodes and (self.nodes[after].kind in GATE_KINDS or any(
                e.when != "always" for e in self.edges if e.src == after)):
            self._emit("gate_ignored", after, {"add_node": node.id, "reason": "gate or conditional node"})
            return
        if after not in self.nodes or node.id in self.nodes:
            self._emit("gate_ignored", after, {"add_node": node.id})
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
