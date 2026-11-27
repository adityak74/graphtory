import asyncio
import subprocess
import time
import uuid

from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

import graphtory.cli as cli
from graphtory.cli import main
from graphtory.plan import Plan
from graphtory.plugins import FakeAdapter
from graphtory.projection import Projection
from graphtory.runner.activities import ACTIVITIES
from graphtory.runner.workflow import TASK_QUEUE, TaskWorkflow


def _repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "test_ok.py").write_text("def test_ok():\n    assert True\n")
    for a in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"]):
        subprocess.run(["git", *a], cwd=repo, check=True)
    return repo


def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("GRAPHTORY_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GRAPHTORY_DB", str(tmp_path / "shared.db"))
    FakeAdapter.reset()
    monkeypatch.setattr(cli, "_user", lambda: "alice")


def test_e2e_bugfix_run(tmp_path, monkeypatch, capsys):
    _env(monkeypatch, tmp_path)
    repo = _repo(tmp_path)

    async def body():
        async with await WorkflowEnvironment.start_time_skipping() as env:
            monkeypatch.setenv("TEMPORAL_ADDRESS", env.client.service_client.config.target_host)
            async with Worker(env.client, task_queue=TASK_QUEUE, workflows=[TaskWorkflow], activities=ACTIVITIES):
                # main() owns its own event loop, so run it in a thread with its own connection
                rc = await asyncio.to_thread(main, ["run", "--repo", str(repo), "--title", "fix it",
                                                    "--test-cmd", "pytest -q", "--agent", "fake"])
                assert rc == 0
                run_id = capsys.readouterr().out.strip().split()[-1]
                h = env.client.get_workflow_handle(run_id)
                for node, user in [("plan_gate", "bob"), ("team_review", "bob"), ("merge_gate", "carol")]:
                    deadline = time.monotonic() + 60
                    while (await h.query(TaskWorkflow.state))["waiting_gate"] != node:
                        assert time.monotonic() < deadline, f"gate {node} never reached"
                        await asyncio.sleep(0.1)
                    assert await asyncio.to_thread(main, ["approve", run_id, node, "--user", user]) == 0
                assert await asyncio.wait_for(h.result(), 120) == "pass"
                assert await asyncio.to_thread(main, ["show", run_id]) == 0
                return run_id

    run_id = asyncio.run(body())
    assert "verify" in capsys.readouterr().out
    p = Projection(str(tmp_path / "shared.db"))
    assert p.node_states(run_id)["verify"] == "pass"
    assert not (repo / ".graphtory" / "worktrees" / run_id).exists()  # cleanup_run removed it at run finish


def test_invalid_plan_exits_2(tmp_path, monkeypatch):
    _env(monkeypatch, tmp_path)
    real = cli.bugfix_plan

    def bad(*a, **k):
        p = real(*a, **k)
        return Plan(task_id=p.task_id, title=p.title, nodes=[n for n in p.nodes if n.id != "verify"],
                    edges=[e for e in p.edges if "verify" not in (e.src, e.dst)])

    monkeypatch.setattr(cli, "bugfix_plan", bad)

    class Boom:
        def __getattr__(self, k):
            raise AssertionError("touched temporal")

    assert main(["run", "--repo", str(tmp_path), "--title", "x", "--test-cmd", "pytest"], client=Boom()) == 2


class _Handle:
    def __init__(self, log, wid, fail):
        self.log, self.wid, self.fail = log, wid, fail

    async def signal(self, name, args=()):
        if self.fail:
            raise RuntimeError("gone")
        self.log.append((self.wid, name))


class _Client:
    def __init__(self, ids=(), list_fails=False, fail_first=False):
        self.ids, self.list_fails, self.fail_first, self.log = ids, list_fails, fail_first, []

    async def list_workflows(self, q):
        assert "Running" in q
        if self.list_fails:
            raise RuntimeError("temporal down")
        for i in self.ids:
            yield type("W", (), {"id": i})

    def get_workflow_handle(self, wid):
        return _Handle(self.log, wid, self.fail_first and wid == self.ids[0])


def _creds(tmp_path, monkeypatch):
    _env(monkeypatch, tmp_path)
    creds = tmp_path / "home" / "deploy-creds"
    creds.parent.mkdir()
    creds.write_text("secret")
    return creds


def test_kill_connect_fails_still_deletes_creds(tmp_path, monkeypatch):
    creds = _creds(tmp_path, monkeypatch)
    monkeypatch.setenv("TEMPORAL_ADDRESS", "127.0.0.1:1")
    assert main(["kill"]) == 1
    assert not creds.exists()


def test_kill_deletes_creds_dir(tmp_path, monkeypatch):
    _env(monkeypatch, tmp_path)
    d = tmp_path / "home" / "deploy-creds"
    d.mkdir(parents=True)
    (d / "k").write_text("secret")
    assert main(["kill"], client=_Client()) == 0
    assert not d.exists()


def test_kill_clean(tmp_path, monkeypatch):
    creds = _creds(tmp_path, monkeypatch)
    c = _Client(["a", "b"])
    assert main(["kill"], client=c) == 0
    assert c.log == [("a", "kill"), ("b", "kill")] and not creds.exists()


def test_kill_listing_fails(tmp_path, monkeypatch):
    creds = _creds(tmp_path, monkeypatch)
    assert main(["kill"], client=_Client(list_fails=True)) == 1
    assert not creds.exists()


def test_kill_signal_fails_continues(tmp_path, monkeypatch):
    creds = _creds(tmp_path, monkeypatch)
    c = _Client(["a", "b"], fail_first=True)
    assert main(["kill"], client=c) == 1
    assert c.log == [("b", "kill")] and not creds.exists()


def test_versioned_worker_starts():
    from graphtory.cli import build_worker

    async def body():
        async with await WorkflowEnvironment.start_time_skipping() as env:
            w = build_worker(env.client, versioned=True)
            async with w:
                await asyncio.sleep(0.5)

    asyncio.run(body())
