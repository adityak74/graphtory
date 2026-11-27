import os
import subprocess
import threading
import time

import pytest

import graphtory.cli as cli
import graphtory.runner.activities as A
from graphtory import gitops


def git(*a, cwd):
    return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHTORY_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("GRAPHTORY_TARGET_BRANCH", raising=False)
    monkeypatch.delenv("GRAPHTORY_REMOTE", raising=False)
    monkeypatch.delenv("GRAPHTORY_KEEP_FAILED", raising=False)
    r = tmp_path / "repo"
    r.mkdir()
    git("init", "-q", "-b", "main", cwd=r)
    git("config", "user.name", "t", cwd=r)
    git("config", "user.email", "t@t", cwd=r)
    (r / "a.txt").write_text("a")
    git("add", "-A", cwd=r)
    git("commit", "-qm", "init", cwd=r)
    return str(r)


def run_branch(repo, run_id, fname, text="x"):
    wt = A._ensure_worktree(repo, run_id)
    with open(os.path.join(wt, fname), "w") as f:
        f.write(text)
    git("add", "-A", cwd=wt)
    git("commit", "-qm", run_id, cwd=wt)
    return wt


def test_concurrent_merges_both_land_and_user_checkout_untouched(repo):
    run_branch(repo, "r1", "one.txt")
    run_branch(repo, "r2", "two.txt")
    git("checkout", "-q", "-b", "dev", cwd=repo)  # primary has some other branch out; dirty too
    (open(os.path.join(repo, "a.txt"), "w")).write("dirty")
    os.environ["GRAPHTORY_TARGET_BRANCH"] = "main"
    try:
        out = {}
        ts = [threading.Thread(target=lambda r=r: out.update({r: gitops.merge(repo, r)})) for r in ("r1", "r2")]
        [t.start() for t in ts]
        [t.join() for t in ts]
    finally:
        del os.environ["GRAPHTORY_TARGET_BRANCH"]
    assert out["r1"]["status"] == out["r2"]["status"] == "pass", out
    files = git("ls-tree", "--name-only", "main", cwd=repo).split()
    assert "one.txt" in files and "two.txt" in files
    assert open(os.path.join(repo, "a.txt")).read() == "dirty"  # user's tree untouched
    assert git("symbolic-ref", "--short", "HEAD", cwd=repo).strip() == "dev"
    assert not os.path.exists(os.path.join(repo, ".graphtory/merge/wt"))


def test_dirty_checked_out_target_fails_clearly(repo):
    run_branch(repo, "r1", "one.txt")
    open(os.path.join(repo, "a.txt"), "w").write("dirty")
    res = gitops.merge(repo, "r1")
    assert res["status"] == "fail" and "uncommitted" in res["output"]


def test_clean_checked_out_target_is_updated_in_place(repo):
    run_branch(repo, "r1", "one.txt")
    assert gitops.merge(repo, "r1")["status"] == "pass"
    assert os.path.exists(os.path.join(repo, "one.txt"))


def test_target_moved_is_a_real_three_way_merge(repo, monkeypatch):
    run_branch(repo, "r1", "one.txt")
    git("checkout", "-q", "-b", "dev", cwd=repo)
    (open(os.path.join(repo, "other.txt"), "w")).write("o")
    git("add", "-A", cwd=repo)
    git("commit", "-qm", "moved", cwd=repo)
    git("branch", "-f", "main", "dev", cwd=repo)
    monkeypatch.setenv("GRAPHTORY_TARGET_BRANCH", "main")
    assert gitops.merge(repo, "r1")["status"] == "pass"
    files = git("ls-tree", "--name-only", "main", cwd=repo).split()
    assert "one.txt" in files and "other.txt" in files


def test_conflict_fails_with_files_and_leaves_no_merge_state(repo, monkeypatch):
    wt = run_branch(repo, "r1", "a.txt", "branch")
    git("checkout", "-q", "-b", "dev", cwd=repo)
    open(os.path.join(repo, "a.txt"), "w").write("main")
    git("commit", "-qam", "m", cwd=repo)
    git("branch", "-f", "main", "dev", cwd=repo)
    monkeypatch.setenv("GRAPHTORY_TARGET_BRANCH", "main")
    res = gitops.merge(repo, "r1")
    assert res["status"] == "fail" and "a.txt" in res["output"]
    assert not os.path.exists(os.path.join(gitops.common_dir(repo), "MERGE_HEAD"))
    assert git("rev-parse", "main", cwd=repo) == git("rev-parse", "dev", cwd=repo)
    assert git("worktree", "list", cwd=repo).count("\n") == 2  # primary + run worktree only
    assert wt


def test_lock_timeout_returns_retryable_fail(repo, monkeypatch):
    run_branch(repo, "r1", "one.txt")
    monkeypatch.setenv("GRAPHTORY_MERGE_LOCK_TIMEOUT", "0.2")
    with gitops.flock(os.path.join(gitops.common_dir(repo), "graphtory-merge.lock")):
        t0 = time.monotonic()
        res = gitops.merge(repo, "r1")
    assert res["status"] == "fail" and res["retryable"] and time.monotonic() - t0 < 5
    assert gitops.merge(repo, "r1")["status"] == "pass"  # free again


def test_cleanup_merged_run_removes_worktree_and_branch(repo):
    run_branch(repo, "r1", "one.txt")
    gitops.merge(repo, "r1")
    assert gitops.cleanup_run(repo, "r1", "pass")["branch_deleted"]
    assert not os.path.exists(os.path.join(repo, ".graphtory/worktrees/r1"))
    assert "graphtory/r1" not in git("branch", cwd=repo)


def test_cleanup_failed_unmerged_run_keeps_branch_by_default(repo, monkeypatch):
    run_branch(repo, "r1", "one.txt")
    assert not gitops.cleanup_run(repo, "r1", "fail")["branch_deleted"]
    assert "graphtory/r1" in git("branch", cwd=repo)
    assert not os.path.exists(os.path.join(repo, ".graphtory/worktrees/r1"))
    run_branch(repo, "r2", "two.txt")
    monkeypatch.setenv("GRAPHTORY_KEEP_FAILED", "0")
    assert gitops.cleanup_run(repo, "r2", "fail")["branch_deleted"]
    run_branch(repo, "r3", "three.txt")  # passed but never merged: kept even with keep-failed off
    assert not gitops.cleanup_run(repo, "r3", "pass")["branch_deleted"]


def test_cleanup_deletes_remote_branch(repo, tmp_path, monkeypatch):
    remote = str(tmp_path / "remote.git")
    git("init", "--bare", "-q", remote, cwd=repo)
    monkeypatch.setenv("GRAPHTORY_REMOTE", remote)
    wt = run_branch(repo, "r1", "one.txt")
    assert A._push(wt, "r1") is None
    gitops.merge(repo, "r1")
    gitops.cleanup_run(repo, "r1", "pass")
    assert "graphtory/r1" not in git("branch", "-a", cwd=remote)


def test_gc_sweeps_old_worktrees_but_not_active_or_fresh(repo, tmp_path):
    for r in ("old", "active", "fresh"):
        run_branch(repo, r, f"{r}.txt")
    wts = os.path.join(repo, ".graphtory/worktrees")
    for r in ("old", "active"):
        os.utime(os.path.join(wts, r), (1, 1))
    res = gitops.gc(repo, 1, str(tmp_path / "home"), active=lambda rid: rid == "active")
    assert res["worktrees"] == ["old"]
    assert sorted(os.listdir(wts)) == ["active", "fresh"]


def test_gc_cli_parses():
    a = cli._parser().parse_args(["gc", "--days", "3", "--repo", "x"])
    assert a.cmd == "gc" and a.days == 3 and a.repo == "x"


def test_gc_prunes_pool(repo, tmp_path):
    home = tmp_path / "home"
    bare = home / "pool" / "abc.git"
    git("init", "--bare", "-q", str(bare), cwd=repo)
    git("fetch", "-q", repo, "+refs/heads/main:refs/heads/graphtory/old", cwd=str(bare))
    (home / "pool" / "abc" / "wt" / "stale").mkdir(parents=True)
    os.utime(home / "pool" / "abc" / "wt" / "stale", (1, 1))
    res = gitops.gc(repo, 1, str(home))
    assert res["refs"] == [] and not (home / "pool/abc/wt/stale").exists()  # ref is fresh: kept
    res = gitops.gc(repo, -1, str(home))  # everything is "older" than a day in the future
    assert res["refs"] == ["refs/heads/graphtory/old"]


# --- build pool hygiene ---------------------------------------------------------------------------------------------

@pytest.fixture
def pool(repo, tmp_path, monkeypatch):
    remote = str(tmp_path / "remote.git")
    git("init", "--bare", "-q", remote, cwd=repo)
    monkeypatch.setenv("GRAPHTORY_REMOTE", remote)
    return remote


def test_push_first_then_stale_retry_does_not_clobber_newer(repo, pool):
    wt = run_branch(repo, "r1", "one.txt")
    old_tip = git("rev-parse", "HEAD", cwd=wt).strip()
    assert A._push(wt, "r1") is None
    (open(os.path.join(wt, "two.txt"), "w")).write("2")
    git("add", "-A", cwd=wt)
    git("commit", "-qm", "newer", cwd=wt)
    assert A._push(wt, "r1") is None
    newer = git("rev-parse", "HEAD", cwd=wt).strip()
    git("reset", "-q", "--hard", old_tip, cwd=wt)
    assert A._push(wt, "r1") is None  # stale attempt: remote already ahead, treated as success
    assert git("rev-parse", "refs/heads/graphtory/r1", cwd=pool).strip() == newer


def test_push_diverged_fails_clearly(repo, pool):
    wt = run_branch(repo, "r1", "one.txt")
    assert A._push(wt, "r1") is None
    git("reset", "-q", "--hard", "HEAD~1", cwd=wt)
    (open(os.path.join(wt, "other.txt"), "w")).write("o")
    git("add", "-A", cwd=wt)
    git("commit", "-qm", "diverge", cwd=wt)
    err = A._push(wt, "r1")
    assert err and "diverged" in err


def test_verify_remote_clears_orphan_wt_and_serializes(repo, pool, monkeypatch):
    wt = run_branch(repo, "r1", "one.txt")
    A._push(wt, "r1")
    base = os.path.join(str(A.graphtory_home()), "pool", __import__("hashlib").sha256(pool.encode()).hexdigest()[:12])
    orphan = os.path.join(base, "wt", "r1")
    os.makedirs(orphan)
    open(os.path.join(orphan, "junk"), "w").write("x")
    seen = []
    monkeypatch.setattr(A, "run_signals", lambda signals, d: seen.append(os.listdir(d)) or [])
    A._verify_remote("r1", [])
    assert "one.txt" in seen[0] and "junk" not in seen[0]
    assert not os.path.exists(orphan)
    with gitops.flock(base + ".lock", 1):  # lock is released afterwards
        pass
