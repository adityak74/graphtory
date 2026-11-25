import asyncio
import json

import pytest
from test_dream_optimizer import Scripted, home  # noqa: F401  (home is an autouse fixture)
from test_dream_replay import ids

import graphtory.cli as cli
import graphtory.dream as D
import graphtory.mine as M
from graphtory.projection import Projection
from graphtory.templates.bugfix import bugfix_plan

PLAN = bugfix_plan("t", "t", "pytest")
SIG = {"op": "add_signal", "id": "verify", "signal": {"id": "types", "description": "d", "command": "mypy ."}}


def rej(reason):
    return [{"type": "gate_decided", "node_id": "team_review", "data": {"decision": "rejected", "reason": reason, "user": "bob"}}]


def runs(train_reasons, held_reasons):
    out = {r: rej(x) for r, x in zip(ids(False, len(train_reasons)), train_reasons)}
    out.update({r: rej(x) for r, x in zip(ids(True, len(held_reasons)), held_reasons)})
    return out


def test_rejections_keep_only_reasoned_human_rejections():
    ev = rej("no type hints") + rej("  ") + [{"type": "gate_decided", "node_id": "merge_gate", "data": {"decision": "approved"}}]
    assert [r["reason"] for r in M.rejections({"a": ev})] == ["no type hints"]


def test_tightening_allows_only_checks_and_lower_caps():
    ok = [[SIG], [{"op": "set_loop_cap", "src": "review", "dst": "build", "max_loops": 1}],
          [{"op": "add_node", "node": {"id": "r2", "kind": "review", "prompt": "p"}, "edges": []}]]
    for ops in ok:
        assert not M.tightening_violations(PLAN, M.Candidate(ops)), ops
    loosen = [[{"op": "set_loop_cap", "src": "review", "dst": "build", "max_loops": 5}],
              [{"op": "set_loop_cap", "src": "review", "dst": "build", "max_loops": 2}],     # equal is not lower
              [{"op": "set_loop_cap", "src": "build", "dst": "review", "max_loops": 1}],     # no cap there
              [{"op": "remove_node", "id": "adversarial_review"}], [{"op": "set_prompt", "id": "verify", "prompt": "x"}],
              [{"op": "add_node", "node": {"id": "x", "kind": "custom", "prompt": "p"}}], [{"op": "mystery"}]]
    for ops in loosen:
        assert M.tightening_violations(PLAN, M.Candidate(ops)), ops


def test_mine_sees_training_rejections_only_and_retries_a_loosening_reply(home):
    r = runs(["missing type hints"], ["secret held-out complaint"])
    loosen = json.dumps({"ops": [{"op": "remove_node", "id": "review"}], "triggers": ["type"]})
    good = json.dumps({"ops": [SIG], "triggers": ["Type", "hints"]})
    ad = Scripted([loosen, good])
    c, trig = asyncio.run(M.mine(PLAN, r, ad))
    assert c.ops == [SIG] and trig == ["type", "hints"]
    assert "missing type hints" in ad.prompts[0] and "held-out" not in ad.prompts[0]
    assert "can loosen" in ad.prompts[1]
    with pytest.raises(ValueError):
        asyncio.run(M.mine(PLAN, runs([], ["x"]), Scripted([])))


def test_held_out_recurrence_gates_the_candidate():
    c = M.Candidate([SIG])
    hit = M.evaluate_mined(PLAN, c, ["type"], runs(["no type hints"], ["still no type hints here"]))
    assert hit["verdict"] == "needs_human_gate" and hit["catches"] == 1      # never "ship"
    miss = M.evaluate_mined(PLAN, c, ["type"], runs(["no type hints"], ["wrong colour"]))
    assert miss["verdict"] == "rejected" and "never recur" in miss["reasons"][0]
    assert M.evaluate_mined(PLAN, M.Candidate([{"op": "remove_node", "id": "review"}]), ["x"], {})["verdict"] == "rejected"


def test_adoption_of_a_mined_rule_needs_a_signature_and_it_lands_in_the_template(home):
    c = M.Candidate([SIG])
    r = runs(["no type hints"], ["no type hints again"])
    v = M.evaluate_mined(PLAN, c, ["type"], r)
    (home / "approvers.json").write_text(json.dumps({"bob": "tok"}))
    assert not D.adopt(PLAN, c, r, "bob", "forged", verdict=v)["adopted"]
    assert D.adopt(PLAN, c, r, "bob", D.adopt_proof("tok", D.digest(c)), verdict=v)["adopted"]
    assert [s.command for s in D.current_plan(PLAN).node("verify").signals] == ["pytest", "mypy ."]


def test_cli_mine_then_adopt(home, monkeypatch, capsys):
    p = Projection(str(home / "shared.db"))
    for rid, why in [(r, "no type hints") for r in ids(False, 1)] + [(r, "no type hints again") for r in ids(True, 1)]:
        plan = json.dumps({"v": 1, "task_id": rid, "title": "t", "nodes": [], "edges": []})
        for i, (t, n, d) in enumerate([("run_started", None, {"plan": plan, "requester": "a"}),
                                       ("gate_decided", "team_review", {"decision": "rejected", "reason": why, "user": "bob"})], 1):
            p.apply({"seq": i, "run_id": rid, "type": t, "node_id": n, "data": d})
    p.close()
    monkeypatch.setattr("graphtory.plugins.load_adapter", lambda n: Scripted([json.dumps({"ops": [SIG], "triggers": ["type"]})]))
    out = home / "m.json"
    assert cli.main(["dream", "--mine", str(out)]) == 0 and D.load_store() == []
    assert cli.main(["dream", "--candidate", str(out)]) == 0 and "needs_human_gate" in capsys.readouterr().out
    assert cli.main(["dream", "--adopt", str(out)]) == 2
    assert cli.main(["dream", "--adopt", str(out), "--user", "bob"]) == 0
    assert D.load_store()[0]["by"] == "bob"
