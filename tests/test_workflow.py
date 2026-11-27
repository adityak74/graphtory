import asyncio
import uuid

from temporalio import activity
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from graphtory.plan import Node
from graphtory.runner.workflow import TaskWorkflow
from graphtory.templates.bugfix import bugfix_plan

PLAN = bugfix_plan("t1", "Fix bug", "pytest").model_dump_json()


class Stubs:
    def __init__(self, script=None, notify_fails=False):
        self.script = {k: list(v) for k, v in (script or {}).items()}
        self.notify_fails = notify_fails
        self.seen, self.events, self.notes = [], [], []
        self.verified: list[dict] = []  # every verify_approval request
        self.proofs: dict[str, bool] = {}  # user -> does their proof verify (default: yes)

    def acts(self, only=None):
        @activity.defn(name="run_node")
        async def run_node(req: dict) -> dict:
            nid = req["node"]["id"]
            self.seen.append(nid)
            status = self.script[nid].pop(0) if self.script.get(nid) else "pass"
            if status == "cap":
                raise ApplicationError("cap hit", type="CapExceeded", non_retryable=True)
            if status == "boom":
                raise ApplicationError("disk on fire", non_retryable=True)
            return {"status": status, "output": f"out:{nid}"}

        @activity.defn(name="run_verify")
        async def run_verify(req: dict) -> dict:
            return {"status": "pass", "results": []}

        @activity.defn(name="verify_approval")
        async def verify_approval(req: dict) -> bool:
            self.verified.append(req)
            return self.proofs.get(req["user"], True)

        @activity.defn(name="record_event")
        async def record_event(ev: dict) -> None:
            self.events.append(ev)

        @activity.defn(name="notify")
        async def notify(msg: dict) -> None:
            self.notes.append(msg)
            if self.notify_fails:
                raise ApplicationError("smtp down", non_retryable=True)

        return [a for a in (run_node, run_verify, verify_approval, record_event, notify) if only is None or a.__name__ in only]

    def types(self):
        return [e["type"] for e in self.events]


def run(body, script=None, solo=False, notify_fails=False):
    async def main():
        stubs = Stubs(script, notify_fails)
        async with await WorkflowEnvironment.start_time_skipping() as env:
            tq = f"tq-{uuid.uuid4()}"
            async with Worker(env.client, task_queue=tq, workflows=[TaskWorkflow], activities=stubs.acts()):
                h = await env.client.start_workflow(TaskWorkflow.run, args=[PLAN, "alice", solo],
                                                    id=f"wf-{uuid.uuid4()}", task_queue=tq)
                return await body(h, stubs)
    return asyncio.run(main())


async def until(h, pred, tries=200):
    for _ in range(tries):
        s = await h.query(TaskWorkflow.state)
        if pred(s):
            return s
        await asyncio.sleep(0.05)
    raise AssertionError(f"state never matched: {s}")


def waits(stubs, node_id):
    return sum(e["type"] == "gate_waiting" and e["node_id"] == node_id for e in stubs.events)


def gate(name):
    return lambda s: s["waiting_gate"] == name


async def approve_all(h):
    await until(h, gate("plan_gate"))
    await h.signal(TaskWorkflow.approve, args=["plan_gate", "alice"])
    await until(h, gate("team_review"))
    await h.signal(TaskWorkflow.approve, args=["team_review", "bob"])
    await until(h, gate("merge_gate"))
    await h.signal(TaskWorkflow.approve, args=["merge_gate", "bob"])
    return await h.result()


def test_happy_path():
    async def body(h, stubs):
        assert await approve_all(h) == "pass"
        types = stubs.types()
        assert types[0] == "run_started" and types[-1] == "run_finished"
        assert stubs.events[-1]["data"]["status"] == "pass"
        assert [e["seq"] for e in stubs.events] == list(range(1, len(stubs.events) + 1))
        assert types.count("gate_decided") == 3
        assert "verify" not in stubs.seen and "build" in stubs.seen
    run(body)


def test_self_approval_ignored():
    async def body(h, stubs):
        await until(h, gate("plan_gate"))
        await h.signal(TaskWorkflow.approve, args=["plan_gate", "alice"])
        await until(h, gate("team_review"))
        await h.signal(TaskWorkflow.approve, args=["team_review", "alice"])
        await until(h, lambda s: "gate_ignored" in stubs.types())
        assert (await h.query(TaskWorkflow.state))["waiting_gate"] == "team_review"
        await h.signal(TaskWorkflow.kill)
        assert await h.result() == "killed"
    run(body)

    async def solo(h, stubs):
        await until(h, gate("plan_gate"))
        await h.signal(TaskWorkflow.approve, args=["plan_gate", "alice"])
        await until(h, gate("team_review"))
        await h.signal(TaskWorkflow.approve, args=["team_review", "alice"])
        await until(h, gate("merge_gate"))
        await h.signal(TaskWorkflow.approve, args=["merge_gate", "alice"])
        assert await h.result() == "pass"
        assert "gate_ignored" not in stubs.types()
    run(solo, solo=True)


def test_stray_signal_ignored():
    async def body(h, stubs):
        before = await until(h, gate("plan_gate"))
        await h.signal(TaskWorkflow.approve, args=["merge_gate", "bob"])
        await until(h, lambda s: "gate_ignored" in stubs.types())
        assert await h.query(TaskWorkflow.state) == before
        await h.signal(TaskWorkflow.kill)
        assert await h.result() == "killed"
    run(body)


async def loop_cap_body(h, stubs):
        await until(h, gate("plan_gate"))
        await h.signal(TaskWorkflow.resume)  # stray resume: ignored, must not satisfy the later pause
        await h.signal(TaskWorkflow.approve, args=["plan_gate", "alice"])
        for i in range(1, 5):
            await until(h, lambda s: waits(stubs, "team_review") == i)
            await h.signal(TaskWorkflow.reject, args=["team_review", "bob", f"no {i}"])
        s = await until(h, lambda s: s["paused"] and stubs.notes)
        assert s["loops"]["team_review->build:rejected"] == 3
        assert len(stubs.notes) == 1
        await h.signal(TaskWorkflow.resume)
        s = await until(h, gate("team_review"))
        assert not s["paused"] and s["loops"]["team_review->build:rejected"] == 0
        await h.signal(TaskWorkflow.approve, args=["team_review", "bob"])
        await until(h, gate("merge_gate"))
        await h.signal(TaskWorkflow.approve, args=["merge_gate", "bob"])
        assert await h.result() == "pass"
        assert len(stubs.notes) == 1 and "resumed" in stubs.types()


def test_loop_cap_pauses():
    run(loop_cap_body)


def test_notify_failure_is_best_effort():
    run(loop_cap_body, notify_fails=True)


def test_activity_failure_fails_run():
    async def body(h, stubs):
        assert await h.result() == "fail"
        fin = [e for e in stubs.events if e["type"] == "node_finished" and e["node_id"] == "context"]
        assert fin[-1]["data"]["status"] == "fail" and "disk on fire" in fin[-1]["data"]["output"]
        assert stubs.events[-1]["type"] == "run_finished" and stubs.events[-1]["data"] == {"status": "fail"}
        assert "plan_gate" not in [e["node_id"] for e in stubs.events]
    run(body, script={"context": ["boom"]})


def test_add_node_runs_it():
    async def body(h, stubs):
        await until(h, gate("plan_gate"))
        node = Node(id="lint", kind="custom", prompt="lint it").model_dump_json()
        await h.signal(TaskWorkflow.add_node, args=[node, "build"])
        await until(h, lambda s: "node_added" in stubs.types())
        assert await approve_all(h) == "pass"
        i = stubs.seen.index("lint")
        assert stubs.seen[i - 1] == "build" and stubs.seen[i + 1] == "review"
    run(body)


def test_add_node_after_gate_refused():
    async def body(h, stubs):
        await until(h, gate("plan_gate"))
        node = Node(id="lint", kind="custom", prompt="lint it").model_dump_json()
        await h.signal(TaskWorkflow.add_node, args=[node, "plan_gate"])
        await until(h, lambda s: "gate_ignored" in stubs.types())
        assert await approve_all(h) == "pass"
        assert "lint" not in stubs.seen and "node_added" not in stubs.types()
        assert stubs.seen.index("build") > 0
    run(body)


def test_kill():
    async def body(h, stubs):
        await until(h, gate("plan_gate"))
        await h.signal(TaskWorkflow.kill)
        assert await h.result() == "killed"
        assert stubs.events[-1] == {**stubs.events[-1], "type": "run_finished", "data": {"status": "killed"}}
    run(body)


def test_cap_exceeded_pauses_and_resumes():
    async def body(h, stubs):
        s = await until(h, lambda s: s["paused"] and stubs.notes)
        assert s["current"] == "proposal" and len(stubs.notes) == 1
        await h.signal(TaskWorkflow.resume)
        assert await approve_all(h) == "pass"
        assert stubs.seen.count("proposal") == 2 and len(stubs.notes) == 1
        assert "paused" in stubs.types() and "resumed" in stubs.types()
    run(body, script={"proposal": ["cap"]})


def test_reject_plan_gate_returns_to_proposal():
    async def body(h, stubs):
        await until(h, gate("plan_gate"))
        await h.signal(TaskWorkflow.reject, args=["plan_gate", "bob", "nope"])
        await until(h, lambda s: waits(stubs, "plan_gate") == 2)
        assert stubs.seen.count("proposal") == 2 and "build" not in stubs.seen
        assert await approve_all(h) == "pass"
    run(body)


def test_failed_review_loops_to_build_not_forward():
    async def body(h, stubs):
        assert await approve_all(h) == "pass"
        assert stubs.seen.count("build") == 2 and stubs.seen.count("review") == 2
        assert stubs.seen.index("adversarial_review") > len(stubs.seen) - 1 - stubs.seen[::-1].index("review")
    run(body, script={"review": ["fail"]})


def test_failed_adversarial_review_loops_to_build_not_pr():
    async def body(h, stubs):
        assert await approve_all(h) == "pass"
        assert stubs.seen.count("build") == 2 and stubs.seen.count("adversarial_review") == 2
        assert stubs.seen.index("pr") > len(stubs.seen) - 1 - stubs.seen[::-1].index("adversarial_review")
    run(body, script={"adversarial_review": ["fail"]})


def test_bad_proof_is_ignored_and_gate_stays_open():
    async def body(h, stubs):
        stubs.proofs["mallory"] = False
        await until(h, gate("plan_gate"))
        await h.signal(TaskWorkflow.approve, args=["plan_gate", "mallory", "forged"])
        await until(h, lambda s: any(e["type"] == "gate_ignored" and e["data"].get("reason") == "bad proof" for e in stubs.events))
        assert (await h.query(TaskWorkflow.state))["waiting_gate"] == "plan_gate"
        assert await approve_all(h) == "pass"
    run(body)


def test_kill_needs_a_valid_proof_when_authentication_is_on():
    async def body(h, stubs):
        stubs.proofs["mallory"] = False
        await until(h, gate("plan_gate"))
        await h.signal(TaskWorkflow.kill, args=["mallory", "forged"])
        await until(h, lambda s: "gate_ignored" in stubs.types())
        assert (await h.query(TaskWorkflow.state))["waiting_gate"] == "plan_gate"  # still alive
        await h.signal(TaskWorkflow.kill, args=["alice", "good"])
        assert await h.result() == "killed"
    run(body)


def test_resume_needs_a_valid_proof_when_authentication_is_on():
    async def body(h, stubs):
        stubs.proofs["mallory"] = False
        await until(h, gate("plan_gate"))
        await h.signal(TaskWorkflow.approve, args=["plan_gate", "alice"])
        await until(h, lambda s: s["paused"])
        await h.signal(TaskWorkflow.resume, args=["mallory", "forged"])
        await until(h, lambda s: "gate_ignored" in stubs.types())
        assert (await h.query(TaskWorkflow.state))["paused"]                      # forged resume did nothing
        await h.signal(TaskWorkflow.resume, args=["alice", "good"])
        await until(h, gate("team_review"))
        await h.signal(TaskWorkflow.kill)                                         # unsigned still works when stubs say yes
        assert await h.result() == "killed"
    run(body, script={"build": ["cap"]})
