"""Evidence for dream mode: run real TaskWorkflow executions (Temporal test env, stub nodes) where a human rejects at team_review with reasons,
and store every event in a Projection DB the dream commands read.
Usage: uv run python scripts/dream_evidence.py DB [base|good|bad]  (base = 12 runs, good/bad = 3 later runs after an adoption).
The rejection reasons are written by hand, not by real reviewers; the nodes are stubs."""
import asyncio, os, sys, uuid
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tests"))
import test_workflow as T
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker
from graphtory.runner.workflow import TaskWorkflow
from graphtory.projection import Projection
import hashlib

BASE = {0: ["no type hints on the new function", "tests do not cover the empty input"],
           1: ["missing type hints in multiply()"],
           2: [], 3: ["no type hints and no docstring"], 4: ["tests miss negative numbers"], 5: [],
           6: ["type annotations missing"], 7: ["variable names are unclear"], 8: [], 9: ["missing type hints again"], 10: [], 11: []}
SETS = {"base": BASE, "good": {12: [], 13: [], 14: []},
        "bad": {12: ["a", "b", "c"], 13: ["d", "e", "f"], 14: ["g", "h", "i"]}}
REASONS = SETS[sys.argv[2] if len(sys.argv) > 2 else "base"]

async def one(env, i, db):
    stubs = T.Stubs()
    tq = f"tq-{uuid.uuid4()}"
    rid = f"run{i:02d}"
    async with Worker(env.client, task_queue=tq, workflows=[TaskWorkflow], activities=stubs.acts()):
        h = await env.client.start_workflow(TaskWorkflow.run, args=[T.PLAN, "alice", False], id=rid, task_queue=tq)
        await T.until(h, T.gate("plan_gate")); await h.signal(TaskWorkflow.approve, args=["plan_gate", "alice"])
        for k, why in enumerate(REASONS[i], 1):
            await T.until(h, lambda s: T.waits(stubs, "team_review") == k)
            await h.signal(TaskWorkflow.reject, args=["team_review", "bob", why])
        await T.until(h, lambda s: T.waits(stubs, "team_review") == len(REASONS[i]) + 1)
        await h.signal(TaskWorkflow.approve, args=["team_review", "bob"])
        await T.until(h, T.gate("merge_gate")); await h.signal(TaskWorkflow.approve, args=["merge_gate", "bob"])
        res = await h.result()
    for e in stubs.events:
        db.apply(e)
    return rid, res, hashlib.sha256(rid.encode()).hexdigest()

async def main(path):
    db = Projection(path)
    async with await WorkflowEnvironment.start_time_skipping() as env:
        for i in REASONS:
            rid, res, h = await one(env, i, db)
            print(rid, res, "held-out" if int(h, 16) % 3 == 0 else "train", REASONS[i])
    db.close()
asyncio.run(main(sys.argv[1]))
