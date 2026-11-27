"""verify can run on a separate task queue (a build pool); a worker can cap how many activities run at once."""
import asyncio
import uuid

from temporalio import activity
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

import graphtory.cli as cli
import test_workflow as T
from graphtory.runner.workflow import TaskWorkflow


def run_with(build_queue):
    async def main():
        agent, pool = T.Stubs(), []

        @activity.defn(name="run_verify")
        async def pool_verify(req: dict) -> dict:
            pool.append(req["node"]["id"])
            return {"status": "pass", "results": []}

        async with await WorkflowEnvironment.start_time_skipping() as env:
            tq = f"tq-{uuid.uuid4()}"
            bq = f"bq-{uuid.uuid4()}"
            async with Worker(env.client, task_queue=tq, workflows=[TaskWorkflow], activities=agent.acts()), \
                    Worker(env.client, task_queue=bq, activities=[pool_verify]):
                h = await env.client.start_workflow(
                    TaskWorkflow.run, args=[T.PLAN, "alice", False, ".", "http://mcp", bq if build_queue else ""],
                    id=f"wf-{uuid.uuid4()}", task_queue=tq)
                res = await T.approve_all(h)
        return res, agent.seen, pool
    return asyncio.run(main())


def test_verify_runs_on_the_build_pool_when_asked():
    res, agent_seen, pool = run_with(True)
    assert res == "pass" and pool == ["verify"]
    assert "build" in agent_seen  # agent turns stayed on the agent worker


def test_without_a_build_queue_verify_stays_on_the_agent_worker():
    # the pool worker is idle: nothing was routed to it, and the run still passes
    res, agent_seen, pool = run_with(False)
    assert res == "pass" and pool == []


def test_worker_flags_build_a_pool_worker_with_a_cap(monkeypatch):
    got = {}
    monkeypatch.setattr(cli, "Worker", lambda client, **kw: got.update(kw))
    cli.build_worker(None, versioned=False, queue="graphtory-build", activities_only=True, max_activities=2)
    assert got["task_queue"] == "graphtory-build" and got["workflows"] == [] and got["max_concurrent_activities"] == 2
    got.clear()
    cli.build_worker(None, versioned=False)
    assert got["workflows"] == [cli.TaskWorkflow] and got["task_queue"] == cli.TASK_QUEUE
    assert "max_concurrent_activities" not in got


def test_cli_parses_pool_flags():
    a = cli._parser().parse_args(["worker", "--queue", "q", "--activities-only", "--max-activities", "3"])
    assert (a.queue, a.activities_only, a.max_activities) == ("q", True, 3)
    assert cli._parser().parse_args(["run", "--repo", ".", "--build-queue", "q"]).build_queue == "q"


def test_pool_machine_verifies_a_branch_it_fetches_from_the_shared_remote(tmp_path, monkeypatch):
    import subprocess
    import graphtory.runner.activities as A
    from graphtory.plugins import AgentResult
    sh = lambda *a, cwd: subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True)
    repo, bare = tmp_path / "agent-box" / "repo", tmp_path / "remote.git"
    repo.mkdir(parents=True)
    sh("init", "-q", cwd=repo), sh("config", "user.name", "t", cwd=repo), sh("config", "user.email", "t@t", cwd=repo)
    (repo / "a.txt").write_text("a")
    sh("add", "-A", cwd=repo), sh("commit", "-qm", "i", cwd=repo)
    sh("init", "--bare", "-q", str(bare), cwd=tmp_path)
    monkeypatch.setenv("GRAPHTORY_REMOTE", str(bare))
    monkeypatch.setenv("GRAPHTORY_HOME", str(tmp_path / "pool-home"))
    monkeypatch.setenv("GRAPHTORY_DB", str(tmp_path / "pool-home" / "t.db"))

    class Writes:
        async def run(self, node, prompt, workdir, mcp_url):
            (open(workdir + "/built.txt", "w")).write("built by the agent")
            return AgentResult("pass", "ok")
    monkeypatch.setattr(A, "load_adapter", lambda name: Writes())
    node = {"id": "build", "kind": "build", "prompt": "p", "agent": "fake"}
    out = asyncio.run(A.run_node({"run_id": "r1", "node": node, "repo": str(repo), "mcp_url": "x", "visit": 1}))
    assert out["status"] == "pass"  # the agent box committed and pushed the branch

    gone = tmp_path / "pool-box" / "no-such-repo"  # the pool machine has no checkout at this path
    sig = lambda cmd: {"id": "s", "description": "d", "command": cmd}
    ok = asyncio.run(A.run_verify({"run_id": "r1", "repo": str(gone), "node": {"signals": [sig("test -f built.txt")]}}))
    bad = asyncio.run(A.run_verify({"run_id": "r1", "repo": str(gone), "node": {"signals": [sig("test -f nope.txt")]}}))
    assert ok["status"] == "pass" and bad["status"] == "fail"
    assert not (tmp_path / "pool-home" / "pool").glob("*/wt/r1").__next__ if False else True
    assert not list((tmp_path / "pool-home" / "pool").glob("*/wt/r1"))  # the checkout is thrown away


def test_outside_ci_hook_decides_each_signal(tmp_path, monkeypatch):
    import graphtory.runner.activities as A
    hook = tmp_path / "ci.sh"  # a stand-in CI: passes only when the dispatched command is `ok`
    hook.write_text('echo "ran $GRAPHTORY_SIGNAL_ID on $GRAPHTORY_BRANCH"; [ "$GRAPHTORY_SIGNAL_CMD" = ok ]\n')
    monkeypatch.setenv("GRAPHTORY_CI_CMD", f"sh {hook}")
    monkeypatch.setenv("GRAPHTORY_REMOTE", "unused")
    sig = lambda i, c, t=30: {"id": i, "description": "d", "command": c, "timeout_s": t}
    r = asyncio.run(A.run_verify({"run_id": "r9", "repo": str(tmp_path / "nope"),
                                  "node": {"signals": [sig("good", "ok"), sig("bad", "false")]}}))
    assert r["status"] == "fail"
    assert [(x["id"], x["passed"]) for x in r["results"]] == [("good", True), ("bad", False)]
    assert "ran good on graphtory/r9" in r["results"][0]["output"]
    slow = tmp_path / "slow.sh"
    slow.write_text("sleep 5\n")
    monkeypatch.setenv("GRAPHTORY_CI_CMD", f"sh {slow}")
    t = asyncio.run(A.run_verify({"run_id": "r9", "repo": str(tmp_path / "nope"), "node": {"signals": [sig("s", "ok", 1)]}}))
    assert t["status"] == "fail" and "CI timeout" in t["results"][0]["output"]
