import asyncio
import json
import os

import graphtory.cli as cli
from graphtory.runner.activities import approval_proof, verify_approval


def check(user, proof, node="plan_gate", decision="approved"):
    return asyncio.run(verify_approval({"run_id": "r1", "node": node, "user": user,
                                                    "decision": decision, "proof": proof}))


def test_authentication_is_off_without_an_approvers_file(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHTORY_HOME", str(tmp_path))
    assert check("anyone", "") is True


def test_proof_must_match_user_run_node_and_decision(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHTORY_HOME", str(tmp_path))
    (tmp_path / "approvers.json").write_text(json.dumps({"bob": "tok-bob", "carol": "tok-carol"}))
    good = approval_proof("tok-bob", "r1", "plan_gate", "approved")
    assert check("bob", good)
    assert not check("bob", "")                                            # no proof
    assert not check("carol", good)                                        # bob's proof, carol's name
    assert not check("mallory", good)                                      # unknown user
    assert not check("bob", good, decision="rejected")                     # proof is per decision
    assert not check("bob", good, node="merge_gate")                       # and per node


def test_approver_add_writes_a_private_token_file(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GRAPHTORY_HOME", str(tmp_path))
    assert cli.main(["approver-add", "bob"]) == 0
    path = tmp_path / "approvers.json"
    assert oct(os.stat(path).st_mode & 0o777) == "0o600"
    assert json.loads(path.read_text())["bob"] in capsys.readouterr().out
    assert cli.main(["approver-add", "bob"]) == 2                          # no silent token rotation


def test_run_is_refused_for_a_requester_who_is_not_an_approver(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GRAPHTORY_HOME", str(tmp_path))
    (tmp_path / "approvers.json").write_text(json.dumps({"bob": "t"}))
    monkeypatch.setattr(cli, "_user", lambda: "mallory")
    assert cli.main(["run", "--repo", ".", "--title", "x", "--test-cmd", "pytest", "--agent", "fake"]) == 2
    assert "not an approver" in capsys.readouterr().err


def test_kill_and_resume_proofs_are_per_run_and_per_action(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHTORY_HOME", str(tmp_path))
    (tmp_path / "approvers.json").write_text(json.dumps({"bob": "tok-bob"}))
    kill = cli._proof("bob", "r1", "-", "kill")
    assert check("bob", kill, node="-", decision="kill")
    assert not check("bob", kill, node="-", decision="resume")          # a kill proof cannot resume
    assert not check("bob", cli._proof("bob", "r2", "-", "kill"), node="-", decision="kill")  # nor kill another run
