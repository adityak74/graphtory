"""Kill the worker mid-gate and mid-pause, start a fresh one, and check the run finishes with no decision applied twice."""
import asyncio
import uuid

from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

import test_workflow as T
from graphtory.runner.workflow import TaskWorkflow


def run_with_restart(script, at, then):
    """at(h, stubs) runs on the first worker; the worker is then stopped and replaced; then(h, stubs) runs on the second."""
    async def main():
        stubs = T.Stubs(script)
        async with await WorkflowEnvironment.start_time_skipping() as env:
            tq = f"tq-{uuid.uuid4()}"
            async with Worker(env.client, task_queue=tq, workflows=[TaskWorkflow], activities=stubs.acts(), max_cached_workflows=0):
                h = await env.client.start_workflow(TaskWorkflow.run, args=[T.PLAN, "alice", False],
                                                    id=f"wf-{uuid.uuid4()}", task_queue=tq)
                await at(h, stubs)
            seen_before = list(stubs.seen)  # first worker is gone: nothing runs while the gate or pause waits
            await asyncio.sleep(0.2)
            assert stubs.seen == seen_before
            async with Worker(env.client, task_queue=tq, workflows=[TaskWorkflow], activities=stubs.acts(), max_cached_workflows=0):
                return await then(h, stubs)
    return asyncio.run(main())


def count(stubs, typ, node=None):
    return sum(e["type"] == typ and (node is None or e["node_id"] == node) for e in stubs.events)


def test_worker_killed_while_a_gate_waits_then_the_run_finishes_with_one_decision():
    async def at(h, stubs):
        await T.until(h, T.gate("plan_gate"))

    async def then(h, stubs):
        s = await T.until(h, T.gate("plan_gate"))  # state survives the new worker (replayed)
        assert s["gate_n"]["plan_gate"] == 1       # the gate did not reopen
        assert await T.approve_all(h) == "pass"
        assert count(stubs, "gate_decided", "plan_gate") == 1
        assert count(stubs, "gate_waiting", "plan_gate") == 1
        assert count(stubs, "run_finished") == 1
    run_with_restart(None, at, then)


def test_worker_killed_while_paused_then_resume_works_once():
    async def at(h, stubs):
        await T.until(h, T.gate("plan_gate"))
        await h.signal(TaskWorkflow.approve, args=["plan_gate", "alice"])
        await T.until(h, lambda s: s["paused"] and stubs.notes)

    async def then(h, stubs):
        s = await T.until(h, lambda s: s["paused"])
        assert s["pause_n"] == 1 and len(stubs.notes) == 1  # not re-notified after the restart
        await h.signal(TaskWorkflow.resume)
        await T.until(h, T.gate("team_review"))
        await h.signal(TaskWorkflow.approve, args=["team_review", "bob"])
        await T.until(h, T.gate("merge_gate"))
        await h.signal(TaskWorkflow.approve, args=["merge_gate", "bob"])
        assert await h.result() == "pass"
        assert count(stubs, "resumed") == 1 and count(stubs, "paused") == 1
        assert stubs.seen.count("build") == 2  # built once, capped, built again after resume
    run_with_restart({"build": ["cap"]}, at, then)
