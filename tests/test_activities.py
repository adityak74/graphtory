import asyncio
import json
import os
import subprocess

import pytest
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment

import graphtory.runner.activities as A
from graphtory.plugins import AgentResult, FakeAdapter
from graphtory.projection import Projection


def git(*a, cwd):
    return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHTORY_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GRAPHTORY_DB", str(tmp_path / "home" / "t.db"))
    monkeypatch.delenv("GRAPHTORY_FAKE_SCRIPT", raising=False)
    FakeAdapter.reset()
    repo = tmp_path / "repo"
    repo.mkdir()
    git("init", "-q", cwd=repo)
    git("config", "user.name", "t", cwd=repo)
    git("config", "user.email", "t@t", cwd=repo)
    (repo / "a.txt").write_text("a")
    git("add", "-A", cwd=repo)
    git("commit", "-qm", "init", cwd=repo)
    return repo


def req(repo, node_id="build", kind="build", visit=1, run_id="r1", **kw):
    return {"run_id": run_id, "node": {"id": node_id, "kind": kind, "prompt": "p", "agent": "fake", **kw},
            "repo": str(repo), "mcp_url": "http://mcp", "visit": visit}


def run(fn, *a):
    return asyncio.run(ActivityEnvironment().run(fn, *a))


def test_cache_hit_and_loop_rerun(env):
    r = req(env)
    a = run(A.run_node, r)
    b = run(A.run_node, r)
    assert a == b == {"status": "pass", "output": "fake:build"}
    assert FakeAdapter.calls["build"] == 1
    run(A.run_node, req(env, visit=2))
    assert FakeAdapter.calls["build"] == 2


def test_ensure_worktree_idempotent_and_excluded(env):
    p = run(A.ensure_worktree, str(env), "r1")
    assert os.path.isdir(p)
    assert run(A.ensure_worktree, str(env), "r1") == p
    assert ".graphtory/" in (env / ".git/info/exclude").read_text()


def test_cap_exceeded(env, monkeypatch):
    monkeypatch.setenv("GRAPHTORY_FAKE_SCRIPT", json.dumps({"build": ["cap"]}))
    with pytest.raises(ApplicationError) as e:
        run(A.run_node, req(env))
    assert e.value.non_retryable and e.value.type == "CapExceeded"
    # not cached: second call hits the adapter again
    run(A.run_node, req(env))
    assert FakeAdapter.calls["build"] == 2


class Writer:
    capabilities = {"build"}
    seen = []

    async def run(self, node, prompt, workdir, mcp_url):
        Writer.seen.append((workdir, mcp_url))
        open(os.path.join(workdir, "new.txt"), "w").write("x")
        return AgentResult("pass", "wrote")


def test_commit_merge_and_sandbox(env, monkeypatch):
    monkeypatch.setattr(A, "load_adapter", lambda name: Writer())
    run(A.run_node, req(env))
    wt = str(env / ".graphtory/worktrees/r1")
    assert [(w, u.split("?")[0]) for w, u in Writer.seen] == [(wt, "http://mcp")]
    assert "run=r1&token=" in Writer.seen[0][1]  # the agent gets a per-run url
    assert os.environ["GRAPHTORY_DB"] not in str(Writer.seen)
    assert "graphtory: build" in git("log", "--format=%s", cwd=wt)
    assert "new.txt" in git("show", "--stat", "HEAD", cwd=wt)
    assert ".graphtory" not in git("show", "--stat", "HEAD", cwd=wt)
    res = run(A.run_node, req(env, "merge", "merge"))
    assert res["status"] == "pass"
    assert (env / "new.txt").exists()


def test_merge_fail(env):
    res = run(A.run_node, req(env, "merge", "merge", run_id="nope"))
    assert res["status"] == "fail"


def test_verify(env):
    sig = lambda c: {"id": "s", "description": "d", "command": c, "timeout_s": 10}  # noqa: E731
    ok = run(A.run_verify, {**req(env, "v", "verify", signals=[sig("true")])})
    assert ok["status"] == "pass" and ok["results"][0]["passed"]
    bad = run(A.run_verify, {**req(env, "v", "verify", signals=[sig("false")])})
    assert bad["status"] == "fail"
    none = run(A.run_verify, req(env, "v", "verify"))
    assert none["status"] == "fail"


def test_record_event_and_notify(env):
    ev = {"run_id": "r1", "type": "node_started", "node_id": "n1", "data": {}}
    run(A.record_event, ev)
    run(A.record_event, ev)
    p = Projection(os.environ["GRAPHTORY_DB"])
    try:
        assert "n1" in p.node_states("r1")
    finally:
        p.close()
    run(A.notify, {"x": 1})


@pytest.mark.parametrize("bad", ["../x", "a/b", "-x", ""])
def test_invalid_run_id(env, bad, tmp_path):
    for fn, a in ((A.ensure_worktree, (str(env), bad)), (A.run_node, (req(env, run_id=bad),)),
                  (A.run_verify, (req(env, "v", "verify", run_id=bad),))):
        with pytest.raises(ApplicationError) as e:
            run(fn, *a)
        assert e.value.non_retryable and e.value.type == "InvalidRunId"
    assert not (env / ".graphtory").exists() and not (tmp_path / "x").exists()


def test_commit_failure_fails_uncached(env, monkeypatch):
    monkeypatch.setattr(A, "load_adapter", lambda name: Writer())
    real = A._git

    def flaky(*args, cwd=None):
        if "commit" in args:
            return subprocess.CompletedProcess(args, 1, "", "boom")
        return real(*args, cwd=cwd)

    monkeypatch.setattr(A, "_git", flaky)
    res = run(A.run_node, req(env))
    assert res == {"status": "fail", "output": "boom"}
    p = Projection(os.environ["GRAPHTORY_DB"])
    try:
        assert p.cache_get(A.hashlib.sha256(b"r1|build|1|p").hexdigest()) is None
    finally:
        p.close()


def test_run_node_header(env, monkeypatch):
    seen = []

    class Spy:
        async def run(self, node, prompt, workdir, mcp_url):
            seen.append(prompt)
            return AgentResult("pass", "ok")

    monkeypatch.setattr(A, "load_adapter", lambda name: Spy())
    run(A.run_node, req(env))
    assert seen[0].startswith("Graphtory run_id=r1 node_id=build.") and "get_run_state" in seen[0]
    assert seen[0].endswith("\n\np")


def test_merge_conflict_aborts(env):
    run(A.ensure_worktree, str(env), "r1")
    wt = env / ".graphtory/worktrees/r1"
    (wt / "a.txt").write_text("branch")
    git("commit", "-qam", "b", cwd=wt)
    (env / "a.txt").write_text("main")
    git("commit", "-qam", "m", cwd=env)
    res = run(A.run_node, req(env, "merge", "merge"))
    assert res["status"] == "fail"
    assert not (env / ".git/MERGE_HEAD").exists()
    assert git("status", "--porcelain", cwd=env).strip() == ""


def test_commit_status_and_add_failures(env, monkeypatch):
    monkeypatch.setattr(A, "load_adapter", lambda name: Writer())
    real = A._git
    for bad, msg in (("status", "git status failed"), ("add", "boom")):
        def flaky(*args, cwd=None, bad=bad):
            if args[0] == bad:
                return subprocess.CompletedProcess(args, 1, "", "boom" if bad == "add" else "")
            return real(*args, cwd=cwd)
        monkeypatch.setattr(A, "_git", flaky)
        res = run(A.run_node, req(env, run_id=f"r-{bad}"))
        assert res["status"] == "fail" and msg in res["output"]
        monkeypatch.setattr(A, "_git", real)


class Junky:
    only_junk = False

    async def run(self, node, prompt, workdir, mcp_url):
        for d, f in (("__pycache__", "x.cpython-313.pyc"), (".pytest_cache", "v"), ("node_modules/p", "i.js")):
            os.makedirs(os.path.join(workdir, d), exist_ok=True)
            open(os.path.join(workdir, d, f), "w").write("junk")
        if not Junky.only_junk:
            open(os.path.join(workdir, "real.txt"), "w").write("work")
        return AgentResult("pass", "ok")


def test_junk_is_never_committed(env, monkeypatch):
    monkeypatch.setattr(A, "load_adapter", lambda name: Junky())
    Junky.only_junk = False
    run(A.run_node, req(env))
    wt = str(env / ".graphtory/worktrees/r1")
    tracked = git("ls-tree", "-r", "--name-only", "HEAD", cwd=wt)
    assert "real.txt" in tracked.split()
    assert "pyc" not in tracked and ".pytest_cache" not in tracked and "node_modules" not in tracked


def test_only_junk_changes_commit_nothing_and_pass(env, monkeypatch):
    monkeypatch.setattr(A, "load_adapter", lambda name: Junky())
    Junky.only_junk = True
    try:
        out = run(A.run_node, req(env, run_id="r2"))
    finally:
        Junky.only_junk = False
    assert out["status"] == "pass"
    assert "graphtory: build" not in git("log", "--format=%s", cwd=str(env / ".graphtory/worktrees/r2"))
