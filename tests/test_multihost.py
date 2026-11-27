import asyncio
import multiprocessing as mp
import os
import subprocess

import pytest

import graphtory.cli as cli
import graphtory.dream as D
import graphtory.planner as P
import graphtory.runner.activities as A
from graphtory import skills
from graphtory.plan import Node, SkillRef
from graphtory.plugins import AgentResult
from graphtory.projection import Projection
from graphtory.repos import ensure_repo
from graphtory.replay import Candidate
from graphtory.templates.bugfix import bugfix_plan
from test_planner import Scripted, good


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHTORY_HOME", str(tmp_path / "home"))
    return tmp_path / "home"


def _mk_bare(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.py").write_text("x = 1\n")

    def g(*a, cwd=src):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=cwd, check=True, capture_output=True)
    g("init", "-q"), g("add", "."), g("commit", "-qm", "i")
    bare = tmp_path / "bare.git"
    g("clone", "-q", "--bare", str(src), str(bare), cwd=tmp_path)
    return src, bare, g


def test_ensure_repo_clones_then_fetches_and_rejects_injection(home, tmp_path):
    src, bare, g = _mk_bare(tmp_path)
    url = f"file://{bare}"
    c1 = ensure_repo(url)
    assert os.path.exists(os.path.join(c1, "a.py")) and c1.startswith(str(home / "repos"))
    (src / "b.py").write_text("y = 2\n")
    g("add", "."), g("commit", "-qm", "two")
    g("push", "-q", str(bare), "HEAD", cwd=src)
    assert ensure_repo(url) == c1
    rev = lambda *a: subprocess.run(["git", *a], capture_output=True, text=True).stdout.strip()
    assert rev("-C", c1, "rev-parse", "origin/HEAD") == rev("-C", str(bare), "rev-parse", "HEAD")
    assert ensure_repo(str(src)) == str(src)  # local path unchanged
    for bad in ("--upload-pack=touch /tmp/x", "-oProxyCommand=x", "https://h/r p.git", "ssh://h/a\tb"):
        with pytest.raises(ValueError):
            ensure_repo(bad)


def test_ensure_worktree_uses_cached_clone_for_a_url(home, tmp_path):
    _, bare, _ = _mk_bare(tmp_path)
    wt = asyncio.run(A.ensure_worktree(f"file://{bare}", "r1"))
    assert wt.startswith(str(home / "repos")) and os.path.exists(os.path.join(wt, "a.py"))


def test_mcp_url_comes_from_the_worker_env(home, tmp_path, monkeypatch):
    seen = []

    class Spy:
        async def run(self, node, prompt, workdir, mcp_url):
            seen.append(mcp_url)
            return AgentResult("pass", "ok")
    monkeypatch.setattr(A, "load_adapter", lambda name: Spy())
    monkeypatch.setenv("GRAPHTORY_MCP_URL", "http://mcp.internal:9/mcp")
    monkeypatch.setenv("GRAPHTORY_DB", str(tmp_path / "s.db"))
    _, bare, _ = _mk_bare(tmp_path)
    r = {"run_id": "r2", "repo": f"file://{bare}", "mcp_url": "http://127.0.0.1:7801/mcp",
         "node": Node(id="b", kind="build", prompt="p", agent="fake").model_dump()}
    asyncio.run(A._run_node(r))
    assert seen[0].startswith("http://mcp.internal:9/mcp?run=r2&token=")


def test_planner_clone_is_shallow_and_leaves_source_untouched(home, tmp_path, monkeypatch):
    src, _, g = _mk_bare(tmp_path)
    (src / "b.py").write_text("y\n")
    g("add", "."), g("commit", "-qm", "two")
    seen = {}

    class Spy(Scripted):
        async def run(self, node, prompt, workdir, mcp_url):
            seen["n"] = subprocess.run(["git", "rev-list", "--count", "HEAD"], cwd=workdir, capture_output=True, text=True).stdout.strip()
            return await super().run(node, prompt, workdir, mcp_url)
    monkeypatch.setattr(P, "load_adapter", lambda name: Spy([good()]))
    asyncio.run(P.make_plan(str(src), "t", "pytest -q"))
    assert seen["n"] == "1"
    assert subprocess.run(["git", "status", "--porcelain"], cwd=src, capture_output=True, text=True).stdout == ""
    wl = subprocess.run(["git", "worktree", "list"], cwd=src, capture_output=True, text=True).stdout.strip().splitlines()
    assert len(wl) == 1


def _adopt(args):
    home, i = args
    os.environ["GRAPHTORY_HOME"] = home
    D.adopt(bugfix_plan("t", "x", "pytest"), Candidate([{"op": "set_loop_cap", "src": "review", "dst": "build", "max_loops": 1 + i % 5, "n": i}]), {}, user="u",
            verdict={"verdict": "ship", "reasons": []})


def test_concurrent_adopts_lose_nothing(home):
    home.mkdir()
    with mp.get_context("fork").Pool(6) as pool:
        pool.map(_adopt, [(str(home), i) for i in range(24)])
    assert len(D.load_store()) == 24


def test_truncated_store_falls_back_to_bak(home, capsys):
    D.save_store([{"sha": "a", "active": True}])
    D.save_store([{"sha": "a", "active": True}, {"sha": "b", "active": True}])
    open(D.store_path(), "w").write('[{"sha": "a", "ac')
    assert [r["sha"] for r in D.load_store()] == ["a"]  # last good copy before the latest save
    assert "corrupt" in capsys.readouterr().err
    os.remove(D.store_path() + ".bak")
    with pytest.raises(D.StoreError, match="corrupt"):
        D.load_store()


def test_projection_runs_limit_and_since(tmp_path):
    p = Projection(str(tmp_path / "x.db"))
    for i in range(6):
        p._db.execute("INSERT INTO runs_summary(run_id,title,status,started_at) VALUES(?,?,?,?)", (f"r{i}", "t", "done", 1000.0 + i))
    assert [r["run_id"] for r in p.runs(limit=2)] == ["r4", "r5"]
    assert [r["run_id"] for r in p.runs(since=1004.0)] == ["r4", "r5"]


def test_dream_cli_limit_bounds_runs_loaded(home, tmp_path, monkeypatch):
    db = tmp_path / "d.db"
    monkeypatch.setenv("GRAPHTORY_DB", str(db))
    p = Projection(str(db))
    for i in range(6):
        p._db.execute("INSERT INTO runs_summary(run_id,title,status,started_at) VALUES(?,?,?,?)", (f"r{i}", "t", "done", 1e12 + i))
    p.close()
    got = []
    monkeypatch.setattr(D, "report", lambda p, runs=None: got.append(runs) or "")
    import graphtory.dream
    monkeypatch.setattr(graphtory.dream, "report", lambda p, runs=None: got.append(runs) or "")
    assert cli.main(["dream", "--limit", "3"]) == 0
    assert [r["run_id"] for r in got[0]] == ["r3", "r4", "r5"]


def test_skill_store_survives_overwrite_and_syncs_between_homes(home, tmp_path, monkeypatch):
    s1 = skills.add("tdd", "v1")
    skills.add("tdd", "v2")
    assert (home / "skills" / ".store" / f"{s1}.md").exists()
    assert "v1" in skills.render([SkillRef(name="tdd", sha=s1)])
    (home / "SOUL.md").write_text("soul one")
    skills.pin_soul(bugfix_plan("t", "x", "pytest"))
    sh = skills.soul()[0]
    dump = tmp_path / "dump"
    assert cli.main(["skill-export", str(dump)]) == 0
    monkeypatch.setenv("GRAPHTORY_HOME", str(tmp_path / "other"))
    assert cli.main(["skill-import", str(dump)]) == 0
    assert "v1" in skills.render([SkillRef(name="tdd", sha=s1)]) and "soul one" in skills.render_soul(sh)
    assert cli.main(["skill-import", str(tmp_path / "empty")]) == 2
