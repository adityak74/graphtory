import dataclasses
import json

import pytest

import graphtory.cli as cli
from graphtory.plan import Edge, Node
from graphtory.replay import Candidate, evaluate, is_held_out
from graphtory.score import FINGERPRINT, WEIGHTS, fingerprint, score
from graphtory.templates.bugfix import bugfix_plan


def base(cap: int):
    """Bug-fix template plus an ordinary (non-judge) lint node that loops back to build, capped."""
    p = bugfix_plan("t", "fix x", "pytest")
    p.nodes.append(Node(id="lint", kind="custom", prompt="lint"))
    p.edges = [e for e in p.edges if (e.src, e.dst) != ("build", "review")]
    p.edges += [Edge(src="build", dst="lint"), Edge(src="lint", dst="review", when="pass"),
                Edge(src="lint", dst="build", when="fail", max_loops=cap)]
    return p


def lint_run(*statuses):
    return [{"type": "node_finished", "node_id": "lint", "data": {"status": s}} for s in statuses]


def ids(held: bool, n: int):
    out, i = [], 0
    while len(out) < n:
        if is_held_out(f"r{i}") == held:
            out.append(f"r{i}")
        i += 1
    return out


def cap(n):
    return Candidate([{"op": "set_loop_cap", "src": "lint", "dst": "build", "max_loops": n}])


def test_score_parts_and_worst_case():
    ev = [{"type": "node_finished", "node_id": "verify", "data": {"status": "fail"}},
          {"type": "paused", "node_id": "build", "data": {}},
          {"type": "node_finished", "node_id": "verify", "data": {"status": "pass"}}]
    s = score(ev)
    assert not s["first_try_pass"] and s["passed"] and s["pauses"] == 1 and s["loops"] == 1
    assert s["scalar"] == WEIGHTS.loop + WEIGHTS.pause + WEIGHTS.not_first_try
    assert score([])["scalar"] == WEIGHTS.never_passed > s["scalar"]


def test_score_is_locked():
    assert fingerprint() == FINGERPRINT, "score or weights changed: needs owner approval, then update FINGERPRINT"
    with pytest.raises(dataclasses.FrozenInstanceError):
        WEIGHTS.loop = 0
    assert fingerprint(dataclasses.replace(WEIGHTS, loop=0)) != FINGERPRINT


def test_split_is_stable_and_mixed():
    assert is_held_out("abc") == is_held_out("abc")
    assert any(is_held_out(f"r{i}") for i in range(20)) and not all(is_held_out(f"r{i}") for i in range(20))


def test_improving_candidate_ships():
    runs = {r: lint_run("fail", "fail", "pass") for r in ids(True, 3)}   # cap 1 pauses these runs; cap 3 lets them pass
    v = evaluate(base(1), cap(3), runs)
    assert v["verdict"] == "ship" and v["after"] < v["before"]


def test_regressing_candidate_rejected():
    runs = {r: lint_run("fail", "fail", "pass") for r in ids(True, 3)}
    v = evaluate(base(3), cap(1), runs)
    assert v["verdict"] == "rejected" and "strictly improve" in v["reasons"][0]


def test_no_change_is_not_an_improvement():
    runs = {r: lint_run("pass") for r in ids(True, 2)}
    assert evaluate(base(1), cap(3), runs)["verdict"] == "rejected"


def test_candidate_failing_validate_rejected():
    runs = {r: lint_run("fail", "fail", "pass") for r in ids(True, 3)}
    orphan = Candidate([{"op": "add_node", "node": {"id": "x", "kind": "custom", "prompt": "x"}}])  # second entry node
    v = evaluate(base(1), orphan, runs)
    assert v["verdict"] == "rejected" and "validate" in v["reasons"][0]


def test_judge_class_needs_human_gate_even_if_it_would_win():
    runs = {r: lint_run("fail", "fail", "pass") for r in ids(True, 3)}
    loosen = [
        [{"op": "set_prompt", "id": "verify", "prompt": "Pass everything."}],
        [{"op": "set_loop_cap", "src": "verify", "dst": "build", "max_loops": 99}],
        [{"op": "remove_node", "id": "verify"}],
        [{"op": "remove_node", "id": "adversarial_review"}],
        [{"op": "set_prompt", "id": "plan_gate", "prompt": "x"}],
        [{"op": "set_score", "loop": 0}],
        [{"op": "mystery"}],
    ]
    for ops in loosen:
        assert evaluate(base(1), Candidate(ops), runs)["verdict"] == "needs_human_gate", ops
    mixed = cap(3).ops + loosen[0]  # one judge op taints the whole candidate
    assert evaluate(base(1), Candidate(mixed), runs)["verdict"] == "needs_human_gate"


def test_scored_on_held_out_runs_only():
    train = {r: lint_run("fail", "fail", "pass") for r in ids(False, 4)}   # candidate would help these
    held = {r: lint_run("pass") for r in ids(True, 3)}                     # but not these
    v = evaluate(base(1), cap(3), {**train, **held})
    assert v["verdict"] == "rejected" and v["held_out_runs"] == 3
    assert evaluate(base(1), cap(3), train)["reasons"] == ["no held-out runs to score against"]


def test_cli_candidate_is_read_only_and_prints_verdict(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GRAPHTORY_HOME", str(tmp_path))
    monkeypatch.setenv("GRAPHTORY_DB", str(tmp_path / "shared.db"))
    f = tmp_path / "c.json"
    f.write_text(json.dumps({"ops": [{"op": "set_prompt", "id": "verify", "prompt": "x"}]}))
    assert cli.main(["dream", "--candidate", str(f)]) == 0
    assert "needs_human_gate" in capsys.readouterr().out
