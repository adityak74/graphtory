import json

import graphtory.cli as cli
from graphtory.dream import report
from graphtory.projection import Projection


def run_events(rid, title, steps):
    """steps: (type, node, data) tuples after run_started."""
    plan = json.dumps({"v": 1, "task_id": rid, "title": title, "nodes": [], "edges": []})
    evs = [("run_started", None, {"plan": plan, "requester": "alice"})] + steps
    return [{"seq": i, "run_id": rid, "type": t, "node_id": n, "data": d} for i, (t, n, d) in enumerate(evs)]


def fin(node, status):
    return ("node_finished", node, {"status": status})


def load(tmp_path):
    p = Projection(str(tmp_path / "d.db"))
    clean = [fin("build", "pass"), fin("review", "pass"), fin("verify", "pass"), ("run_finished", None, {"status": "pass"})]
    messy = [fin("build", "pass"), fin("review", "fail"), fin("build", "pass"), fin("review", "fail"), fin("verify", "fail"),
             ("gate_ignored", "plan_gate", {"decision": "approved", "user": "mallory", "reason": "bad proof"}),
             ("paused", "build", {"reason": "loop cap 2 hit"}), fin("build", "pass"), fin("verify", "pass"),
             ("run_finished", None, {"status": "pass"})]
    for rid, title, steps in [("r1", "clean", clean), ("r2", "messy", messy), ("r3", "stuck", [fin("build", "pass")])]:
        for e in run_events(rid, title, steps):
            p.apply(e)
    return p


def test_report_counts_outcomes_loops_and_first_try_verify(tmp_path):
    r = report(load(tmp_path))
    assert "3 runs" in r and "2 pass" in r and "1 running" in r
    assert "review sent work back 2 times in 1 run" in r        # a node that keeps failing is named
    assert "verify failed first time in 1 of 2" in r             # r1 passed first time, r2 did not
    assert "1 gate decision was ignored (1 bad proof)" in r      # a security signal, surfaced
    assert "1 pause" in r


def test_report_is_a_proposal_and_changes_nothing(tmp_path):
    p = load(tmp_path)
    before = p._db.execute("select count(*) from events").fetchone()[0]
    r = report(p)
    assert "Proposals" in r and "nothing was changed" in r
    assert p._db.execute("select count(*) from events").fetchone()[0] == before


def test_empty_projection_says_so(tmp_path):
    assert "no runs yet" in report(Projection(str(tmp_path / "e.db")))


def test_cli_dream_prints_the_report(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GRAPHTORY_HOME", str(tmp_path))
    monkeypatch.setenv("GRAPHTORY_DB", str(tmp_path / "shared.db"))
    assert cli.main(["dream"]) == 0
    assert "no runs yet" in capsys.readouterr().out
