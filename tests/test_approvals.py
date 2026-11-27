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


def test_require_auth_env_refuses_without_an_approvers_file(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHTORY_HOME", str(tmp_path))
    monkeypatch.setenv("GRAPHTORY_REQUIRE_AUTH", "1")
    assert check("anyone", "") is False


def test_require_auth_marker_refuses_empty_or_unreadable_file(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHTORY_HOME", str(tmp_path))
    monkeypatch.delenv("GRAPHTORY_REQUIRE_AUTH", raising=False)
    (tmp_path / "require_auth").write_text("")
    assert check("anyone", "") is False                                    # missing
    (tmp_path / "approvers.json").write_text("{}")
    assert check("anyone", "") is False                                    # empty
    (tmp_path / "approvers.json").write_text("{not json")
    assert check("anyone", "") is False                                    # corrupt


def test_approver_add_arms_the_marker_so_deleting_the_file_cannot_disable_auth(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHTORY_HOME", str(tmp_path))
    monkeypatch.delenv("GRAPHTORY_REQUIRE_AUTH", raising=False)
    assert cli.main(["approver-add", "bob"]) == 0
    assert (tmp_path / "require_auth").exists()
    os.remove(tmp_path / "approvers.json")
    assert check("bob", "") is False


def test_concurrent_approver_adds_lose_nothing(tmp_path):
    import subprocess, sys
    env = {**os.environ, "GRAPHTORY_HOME": str(tmp_path)}
    ps = [subprocess.Popen([sys.executable, "-c", f"import graphtory.cli as c; c.main(['approver-add','u{i}'])"],
                           env=env, stdout=subprocess.DEVNULL) for i in range(8)]
    assert all(p.wait() == 0 for p in ps)
    assert sorted(json.loads((tmp_path / "approvers.json").read_text())) == sorted(f"u{i}" for i in range(8))
    assert oct(os.stat(tmp_path / "approvers.json").st_mode & 0o777) == "0o600"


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
