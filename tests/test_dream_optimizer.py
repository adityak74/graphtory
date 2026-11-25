import asyncio
import json

import pytest
from test_dream_replay import base, cap, ids, lint_run

import graphtory.cli as cli
import graphtory.dream as D
from graphtory.plan import Plan
from graphtory.plugins import AgentResult
from graphtory.projection import Projection
from graphtory.replay import Candidate
from graphtory.templates.bugfix import bugfix_plan


class Scripted:
    def __init__(self, replies):
        self.replies, self.prompts = list(replies), []

    async def run(self, node, prompt, workdir, mcp_url):
        self.prompts.append(prompt)
        return AgentResult("pass", self.replies.pop(0))


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHTORY_HOME", str(tmp_path))
    monkeypatch.setenv("GRAPHTORY_DB", str(tmp_path / "shared.db"))
    return tmp_path


def projection(tmp_path):
    return Projection(str(tmp_path / "x.db"))


def test_propose_parses_retries_with_the_reason_and_gives_up(home):
    p = projection(home)
    good = json.dumps({"ops": cap(3).ops})
    ad = Scripted(["no json", '{"ops": [{"op": "rm -rf"}]}', good])
    c = asyncio.run(D.propose(base(1), p, ad))
    assert c.ops == cap(3).ops
    assert "no JSON" in ad.prompts[1] and "need 1..3 ops" in ad.prompts[2]
    with pytest.raises(ValueError):
        asyncio.run(D.propose(base(1), p, Scripted(["x", "y"]), tries=2))
    four = json.dumps({"ops": cap(3).ops * 4})
    with pytest.raises(ValueError):
        asyncio.run(D.propose(base(1), p, Scripted([four]), tries=1))


def test_ship_is_adopted_applied_and_not_adopted_twice(home):
    runs = {r: lint_run("fail", "fail", "pass") for r in ids(True, 3)}
    r = D.adopt(base(1), cap(3), runs)
    assert r["adopted"] and r["verdict"] == "ship"
    cur = D.current_plan(base(1))
    assert next(e.max_loops for e in cur.edges if (e.src, e.dst) == ("lint", "build")) == 3
    assert D.adopt(base(1), cap(3), runs)["reasons"] == ["already adopted"]


def test_rejected_candidate_is_not_adopted(home):
    runs = {r: lint_run("fail", "fail", "pass") for r in ids(True, 3)}
    assert not D.adopt(base(3), cap(1), runs)["adopted"] and D.load_store() == []


def test_judge_class_needs_a_named_user_and_a_proof_when_auth_is_on(home):
    runs = {r: lint_run("pass") for r in ids(True, 3)}
    sig = Candidate([{"op": "add_signal", "id": "verify", "signal": {"id": "lint", "description": "d", "command": "ruff check"}}])
    assert not D.adopt(base(1), sig, runs)["adopted"]                     # nobody named
    (home / "approvers.json").write_text(json.dumps({"bob": "tok-b"}))
    assert not D.adopt(base(1), sig, runs, "bob", "forged")["adopted"]    # auth on, bad proof
    other = D.adopt_proof("tok-b", "0" * 16)
    assert not D.adopt(base(1), sig, runs, "bob", other)["adopted"]       # proof for a different candidate
    assert not D.adopt(base(1), sig, runs, "eve", D.adopt_proof("x", D.digest(sig)))["adopted"]
    assert D.adopt(base(1), sig, runs, "bob", D.adopt_proof("tok-b", D.digest(sig)))["adopted"]
    assert D.load_store()[0]["by"] == "bob"
    assert [s.command for s in D.current_plan(bugfix_plan("t", "t", "pytest")).node("verify").signals] == ["pytest", "ruff check"]


def test_live_confirmation_waits_confirms_or_reverts(home):
    vp = [{"type": "node_finished", "node_id": "verify", "data": {"status": "pass"}}]
    old = {r: lint_run("fail", "fail", "pass") + vp for r in ids(True, 3)}  # baseline: 2 loops, passes first try = 20
    assert D.adopt(base(1), cap(3), old)["adopted"]
    sha = D.digest(cap(3))
    assert D.confirm(sha, old)["status"] == "waiting"             # nothing new yet
    ok = {f"new{i}": vp for i in range(3)}
    assert D.confirm(sha, {**old, **ok})["status"] == "confirmed"
    bad = {f"bad{i}": [] for i in range(3)}                       # never passed: worst score
    assert D.confirm(sha, {**old, **bad})["status"] == "reverted"
    assert D.current_plan(base(1)).edges == base(1).edges         # edit is off again
    assert D.confirm(sha, {**old, **bad})["status"] == "unknown"


def test_cli_propose_adopt_confirm_revert(home, monkeypatch, capsys):
    p = Projection(str(home / "shared.db"))
    p.close()
    sig = {"ops": [{"op": "add_signal", "id": "verify", "signal": {"id": "lint", "description": "d", "command": "ruff check"}}]}
    monkeypatch.setattr("graphtory.plugins.load_adapter", lambda n: Scripted([json.dumps(sig)]))
    out = home / "c.json"
    assert cli.main(["dream", "--propose", str(out)]) == 0
    assert json.loads(out.read_text()) == sig and D.load_store() == []                 # proposing changed nothing
    assert cli.main(["dream", "--adopt", str(out)]) == 2 and D.load_store() == []      # judge-class, no user
    assert cli.main(["dream", "--adopt", str(out), "--user", "bob"]) == 0
    sha = D.load_store()[0]["sha"]
    assert cli.main(["dream", "--confirm", sha]) == 0 and "waiting" in capsys.readouterr().out
    assert cli.main(["dream", "--revert", sha]) == 0 and not D.load_store()[0]["active"]
    assert cli.main(["dream", "--revert", sha]) == 2
