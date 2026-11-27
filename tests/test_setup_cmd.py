import subprocess

import pytest

from graphtory.runner.activities import _ensure_worktree


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "r"
    r.mkdir()
    (r / "a.py").write_text("x = 1\n")
    for a in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "i"]):
        subprocess.run(["git", *a], cwd=r, check=True)
    return str(r)


def test_setup_cmd_runs_in_the_new_worktree_only(monkeypatch, repo):
    monkeypatch.setenv("GRAPHTORY_SETUP_CMD", "touch ready")
    wt = _ensure_worktree(repo, "a" * 32)
    assert (__import__("pathlib").Path(wt) / "ready").exists()
    monkeypatch.setenv("GRAPHTORY_SETUP_CMD", "exit 1")
    assert _ensure_worktree(repo, "a" * 32) == wt  # existing worktree: setup does not run again


def test_failing_setup_cmd_fails_the_node(monkeypatch, repo):
    monkeypatch.setenv("GRAPHTORY_SETUP_CMD", "echo no network >&2; exit 3")
    with pytest.raises(RuntimeError, match="no network"):
        _ensure_worktree(repo, "b" * 32)
    assert not (__import__("pathlib").Path(repo) / ".graphtory" / "worktrees" / ("b" * 32)).exists()  # retried, it will run setup again
