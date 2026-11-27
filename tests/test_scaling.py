"""run ids, heartbeats, continue-as-new, loop ceilings, signal dedupe, control queue, build id."""
import argparse
import asyncio
import os
import re
import subprocess
import uuid

from temporalio import activity
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import UnsandboxedWorkflowRunner, Worker

import graphtory.cli as cli
import graphtory.runner.activities as A
import graphtory.runner.workflow as W
import test_workflow as T
from graphtory.runner.workflow import TaskWorkflow
from graphtory.templates.bugfix import new_task_id


def test_run_ids_are_long_valid_and_distinct():
    ids = {new_task_id() for _ in range(1000)}
    assert len(ids) == 1000
    for i in ids:
        assert len(i) >= 16 and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", i)
        A._check_run_id(i)
        assert subprocess.run(["git", "check-ref-format", f"refs/heads/graphtory/{i}"]).returncode == 0


def test_duplicate_run_id_is_rejected_even_after_the_first_is_gone(capsys):
    async def main():
        async with await WorkflowEnvironment.start_time_skipping() as env:
            plan = T.bugfix_plan("dup1", "t", "pytest")
            args = argparse.Namespace(cmd="run", plan=plan, solo=False, repo=".", build_queue="", control_queue="")
            assert await cli._amain(args, env.client) == 0
            await env.client.get_workflow_handle("graphtory-dup1").terminate()
            assert await cli._amain(args, env.client) == 2  # REJECT_DUPLICATE: closed ids are not reusable either
    asyncio.run(main())
    assert "already exists" in capsys.readouterr().err


def test_heartbeats_beat_and_are_safe_outside_an_activity(monkeypatch):
    async def quiet():  # no activity context: must not raise
        async with A._heartbeats(0.01):
            await asyncio.sleep(0.03)
    asyncio.run(quiet())
    beats = []
    monkeypatch.setattr(activity, "heartbeat", lambda *a: beats.append(1))

    async def loud():
        async with A._heartbeats(0.01):
            await asyncio.sleep(0.1)
    asyncio.run(loud())
    assert len(beats) >= 3


def run_cfg(body, *, runner=None, control=False, script=None):
    async def main():
        stubs = T.Stubs(script)
        async with await WorkflowEnvironment.start_time_skipping() as env:
            tq, cq = f"tq-{uuid.uuid4()}", f"cq-{uuid.uuid4()}"
            kw = {"workflow_runner": runner} if runner else {}
            main_acts = stubs.acts(["run_node", "run_verify"] if control else None)
            async with Worker(env.client, task_queue=tq, workflows=[TaskWorkflow], activities=main_acts, **kw):
                if not control:
                    h = await env.client.start_workflow(TaskWorkflow.run, args=[T.PLAN, "alice", False],
                                                        id=f"wf-{uuid.uuid4()}", task_queue=tq)
                    return await body(h, stubs)
                async with Worker(env.client, task_queue=cq,
                                  activities=stubs.acts(["verify_approval", "record_event", "notify"])):
                    h = await env.client.start_workflow(
                        TaskWorkflow.run, args=[T.PLAN, "alice", False, ".", "http://mcp", "", cq],
                        id=f"wf-{uuid.uuid4()}", task_queue=tq)
                    return await body(h, stubs)
    return asyncio.run(main())


def test_continue_as_new_keeps_state_signals_and_proofs(monkeypatch):
    monkeypatch.setattr(W, "CAN_AFTER", 2)

    async def body(h, stubs):
        await T.until(h, T.gate("plan_gate"))
        await h.signal(TaskWorkflow.reject, args=["plan_gate", "bob", "again"])
        await T.until(h, lambda s: T.waits(stubs, "plan_gate") == 2)
        assert await T.approve_all(h) == "pass"
        assert (await h.describe()).run_id != h.first_execution_run_id  # it really continued
        t = stubs.types()
        assert t.count("run_started") == 1 and t.count("run_finished") == 1
        assert t.count("gate_decided") == 4  # one reject, three approvals: none applied twice
        assert [e["seq"] for e in stubs.events] == list(range(1, len(stubs.events) + 1))
        n = [(r["node"], r["n"]) for r in stubs.verified]  # gate counters survive the boundary
        assert n == [("plan_gate", 1), ("plan_gate", 2), ("team_review", 1), ("merge_gate", 1)]
    run_cfg(body, runner=UnsandboxedWorkflowRunner())


def test_continue_as_new_carries_loop_counts_and_added_nodes(monkeypatch):
    monkeypatch.setattr(W, "CAN_AFTER", 2)
    from graphtory.plan import Node

    async def body(h, stubs):
        await T.until(h, T.gate("plan_gate"))
        node = Node(id="lint", kind="custom", prompt="x").model_dump_json()
        await h.signal(TaskWorkflow.add_node, args=[node, "build"])
        await T.until(h, lambda s: "node_added" in stubs.types())
        assert await T.approve_all(h) == "pass"
        assert stubs.seen.count("lint") == 2 and stubs.seen.count("build") == 2  # looped back once after the failed review
        assert (await h.query(TaskWorkflow.state))["loops"]["review->build:fail"] == 1
    run_cfg(body, runner=UnsandboxedWorkflowRunner(), script={"review": ["fail"]})


def test_loop_ceiling_fails_after_three_pauses_on_one_edge():
    async def body(h, stubs):
        await T.until(h, T.gate("plan_gate"))
        await h.signal(TaskWorkflow.approve, args=["plan_gate", "alice"])
        for i in range(1, 17):
            await T.until(h, lambda s: T.waits(stubs, "team_review") == i)
            await h.signal(TaskWorkflow.reject, args=["team_review", "bob", f"no {i}"])
            if i in (4, 8, 12):
                await T.until(h, lambda s: s["paused"] and s["pause_n"] == i // 4)
                await h.signal(TaskWorkflow.resume)
        assert await h.result() == "fail"
        assert stubs.types().count("paused") == 3 and stubs.types().count("loop_ceiling") == 1
        assert stubs.events[-1]["data"] == {"status": "fail"}
    run_cfg(body)


def test_repeated_identical_signal_costs_one_activity():
    async def body(h, stubs):
        stubs.proofs["mallory"] = False
        await T.until(h, T.gate("plan_gate"))
        for _ in range(5):
            await h.signal(TaskWorkflow.approve, args=["plan_gate", "mallory", "forged"])
        await h.signal(TaskWorkflow.kill, args=["mallory", "forged"])
        await h.signal(TaskWorkflow.kill, args=["mallory", "forged"])
        await T.until(h, lambda s: len(stubs.verified) == 2)
        await asyncio.sleep(0.3)
        assert len(stubs.verified) == 2 and stubs.types().count("gate_ignored") == 2
        await h.signal(TaskWorkflow.kill, args=["alice", "ok"])
        assert await h.result() == "killed"
    run_cfg(body)


def test_ignored_decision_events_are_capped():
    async def body(h, stubs):
        stubs.proofs["mallory"] = False
        await T.until(h, T.gate("plan_gate"))
        for i in range(80):  # distinct proofs: dedupe cannot help, the cap must
            await h.signal(TaskWorkflow.approve, args=["plan_gate", "mallory", f"forged{i}"])
        await T.until(h, lambda s: len(stubs.verified) == 80)
        await h.signal(TaskWorkflow.kill)
        assert await h.result() == "killed"
        ign = [e for e in stubs.events if e["type"] == "gate_ignored"]
        assert len(ign) == W.MAX_IGNORED_EVENTS + 1 and "summary" in ign[-1]["data"]
    run_cfg(body)


def test_control_activities_run_on_the_control_queue():
    async def body(h, stubs):
        assert await T.approve_all(h) == "pass"  # events/approvals only exist on the control worker
        assert stubs.types()[-1] == "run_finished" and stubs.verified
        assert {"build", "review"} <= set(stubs.seen)
    run_cfg(body, control=True)


def test_cli_parses_control_queue():
    assert cli._parser().parse_args(["run", "--repo", ".", "--control-queue", "c"]).control_queue == "c"


def test_build_id_precedence(monkeypatch):
    monkeypatch.setenv("GRAPHTORY_BUILD_ID", "pinned-7")
    assert cli._build_id() == "pinned-7"
    monkeypatch.delenv("GRAPHTORY_BUILD_ID")
    src = os.path.dirname(cli.__file__)
    want = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=src, capture_output=True, text=True).stdout.strip()
    assert cli._build_id() == want
    monkeypatch.setattr(cli.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 128, "", "no git"))
    monkeypatch.setattr(cli.metadata, "version", lambda n: "1.2.3")
    assert cli._build_id() == "1.2.3"

    def missing(n):
        raise cli.metadata.PackageNotFoundError(n)
    monkeypatch.setattr(cli.metadata, "version", missing)
    assert cli._build_id() == "dev"
