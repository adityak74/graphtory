"""A captured approval, rejection or resume proof is dead at the next visit; a fresh one still works."""
import hmac

from temporalio import activity

import test_workflow as T
from graphtory.runner.activities import approval_proof
from graphtory.runner.workflow import TaskWorkflow

TOK = {"alice": "ta", "bob": "tb"}
ORIG = T.Stubs.acts


def signed_acts(self):
    @activity.defn(name="verify_approval")
    async def verify(req):
        t = TOK.get(req["user"])
        return bool(t) and hmac.compare_digest(
            approval_proof(t, req["run_id"], req["node"], req["decision"], req.get("n", 0)), req.get("proof", ""))
    return [a for a in ORIG(self) if a.__temporal_activity_definition.name != "verify_approval"] + [verify]


def ignored(stubs):
    return [e["data"].get("reason") for e in stubs.events if e["type"] == "gate_ignored"]


def test_a_captured_rejection_does_not_replay_at_the_next_visit(monkeypatch):
    monkeypatch.setattr(T.Stubs, "acts", signed_acts)

    async def body(h, stubs):
        rid = h.id
        s = await T.until(h, T.gate("plan_gate"))
        await h.signal(TaskWorkflow.approve, args=["plan_gate", "alice", approval_proof("ta", rid, "plan_gate", "approved", s["gate_n"]["plan_gate"])])
        s = await T.until(h, T.gate("team_review"))
        captured = approval_proof("tb", rid, "team_review", "rejected", s["gate_n"]["team_review"])  # visit 1
        await h.signal(TaskWorkflow.reject, args=["team_review", "bob", "needs tests", captured])
        s = await T.until(h, lambda s: T.waits(stubs, "team_review") == 2)
        await h.signal(TaskWorkflow.reject, args=["team_review", "bob", "ATTACKER", captured])  # replayed at visit 2
        await T.until(h, lambda s: "bad proof" in ignored(stubs))
        assert (await h.query(TaskWorkflow.state))["waiting_gate"] == "team_review"  # still open, replay did nothing
        fresh = approval_proof("tb", rid, "team_review", "approved", s["gate_n"]["team_review"])
        await h.signal(TaskWorkflow.approve, args=["team_review", "bob", fresh])  # a fresh proof for this visit works
        await T.until(h, T.gate("merge_gate"))
        await h.signal(TaskWorkflow.kill, args=["alice", approval_proof("ta", rid, "-", "kill")])
        assert await h.result() == "killed"
    T.run(body)


def test_a_captured_resume_does_not_work_at_the_next_pause(monkeypatch):
    monkeypatch.setattr(T.Stubs, "acts", signed_acts)

    async def body(h, stubs):
        rid = h.id
        s = await T.until(h, T.gate("plan_gate"))
        await h.signal(TaskWorkflow.approve, args=["plan_gate", "alice", approval_proof("ta", rid, "plan_gate", "approved", 1)])
        s = await T.until(h, lambda s: s["paused"])
        first = approval_proof("ta", rid, "-", "resume", s["pause_n"])
        await h.signal(TaskWorkflow.resume, args=["alice", first])
        await T.until(h, lambda s: s["paused"] and s["pause_n"] == 2)  # second cap pause
        await h.signal(TaskWorkflow.resume, args=["alice", first])  # replay of the first resume
        await T.until(h, lambda s: "bad proof" in ignored(stubs))
        assert (await h.query(TaskWorkflow.state))["paused"]
        await h.signal(TaskWorkflow.kill, args=["alice", approval_proof("ta", rid, "-", "kill")])
        assert await h.result() == "killed"
    T.run(body, script={"build": ["cap", "cap"]})
