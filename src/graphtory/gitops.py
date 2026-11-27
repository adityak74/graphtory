"""Git-layer helpers: serialized merges into a target branch, run cleanup, gc, lease-checked push."""
import contextlib
import fcntl
import os
import shutil
import subprocess
import time

_GIT = ["git", "-c", "user.name=graphtory", "-c", "user.email=graphtory@localhost", "-c", "commit.gpgsign=false"]
LOCK_TIMEOUT_S = 120.0


class LockTimeout(Exception):
    pass


def git(*args, cwd=None) -> subprocess.CompletedProcess:
    return subprocess.run([*_GIT, *args], cwd=cwd, capture_output=True, text=True)


@contextlib.contextmanager
def flock(path: str, timeout: float | None = None):
    """Cross-process exclusive lock; waiting is bounded, then LockTimeout."""
    timeout = LOCK_TIMEOUT_S if timeout is None else timeout
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a") as f:
        end = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= end:
                    raise LockTimeout(f"lock {path} busy for {timeout:g}s") from None
                time.sleep(0.05)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def common_dir(repo: str) -> str:
    return os.path.abspath(os.path.join(repo, git("rev-parse", "--git-common-dir", cwd=repo).stdout.strip()))


def _has_branch(repo, name) -> bool:
    return git("rev-parse", "--verify", "-q", f"refs/heads/{name}", cwd=repo).returncode == 0


def _target_file(repo, run_id) -> str:
    return os.path.join(repo, ".graphtory", "targets", run_id)


def record_target(repo: str, run_id: str) -> None:
    """Remember the branch the run should land on: env, else what the primary checkout has out right now."""
    p = _target_file(repo, run_id)
    if os.path.exists(p):
        return
    cur = os.environ.get("GRAPHTORY_TARGET_BRANCH") or git("symbolic-ref", "-q", "--short", "HEAD", cwd=repo).stdout.strip()
    if cur:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(cur)


def target_branch(repo: str, run_id: str) -> str:
    env = os.environ.get("GRAPHTORY_TARGET_BRANCH")
    if env:
        return env
    with contextlib.suppress(OSError), open(_target_file(repo, run_id)) as f:
        if (b := f.read().strip()) and _has_branch(repo, b):
            return b
    cur = git("symbolic-ref", "-q", "--short", "HEAD", cwd=repo).stdout.strip()
    if cur and not cur.startswith("graphtory/"):
        return cur
    return next((b for b in ("main", "master") if _has_branch(repo, b)), "main")


def _checkouts(repo) -> dict[str, str]:
    """branch -> worktree path, for branches checked out anywhere."""
    out, path = {}, None
    for line in git("worktree", "list", "--porcelain", cwd=repo).stdout.splitlines():
        if line.startswith("worktree "):
            path = line[9:]
        elif line.startswith("branch refs/heads/"):
            out[line[18:]] = path
    return out


def _fail(msg, retryable=False) -> dict:
    return {"status": "fail", "output": msg[-4000:], **({"retryable": True} if retryable else {})}


def _do_merge(cwd, branch, run_id) -> dict | None:
    """Real 3-way merge of `branch` into HEAD of cwd; None on success, else a fail dict (merge aborted)."""
    r = git("merge", "--no-ff", "-m", f"graphtory merge {run_id}", branch, cwd=cwd)
    if r.returncode:
        files = git("diff", "--name-only", "--diff-filter=U", cwd=cwd).stdout.split()
        git("merge", "--abort", cwd=cwd)
        return _fail(f"merge conflict in: {', '.join(files) or '?'}\n{r.stderr}{r.stdout}")
    return None


def merge(repo: str, run_id: str) -> dict:
    branch = f"graphtory/{run_id}"
    if not _has_branch(repo, branch):
        return _fail(f"branch {branch} does not exist")
    target = target_branch(repo, run_id)
    if not _has_branch(repo, target):
        return _fail(f"target branch {target} does not exist")
    cdir = common_dir(repo)
    try:
        with flock(os.path.join(cdir, "graphtory-merge.lock"),
                   float(os.environ.get("GRAPHTORY_MERGE_LOCK_TIMEOUT", LOCK_TIMEOUT_S))):
            if git("merge-base", "--is-ancestor", branch, target, cwd=repo).returncode == 0:
                return {"status": "pass", "output": f"{branch} already in {target}"}
            where = _checkouts(repo).get(target)
            if where:  # target is checked out: only merge there if that would not disturb uncommitted work
                if git("status", "--porcelain", "--untracked-files=no", cwd=where).stdout.strip():
                    return _fail(f"{target} is checked out at {where} with uncommitted changes; "
                                 f"commit/stash them (or merge {branch} yourself), then retry")
                return _do_merge(where, branch, run_id) or {"status": "pass", "output": f"merged {branch} into {target}"}
            tmp = os.path.join(repo, ".graphtory", "merge", "wt")
            _rm_worktree(repo, tmp)
            os.makedirs(os.path.dirname(tmp), exist_ok=True)
            r = git("worktree", "add", "--detach", tmp, target, cwd=repo)
            if r.returncode:
                return _fail(f"cannot create merge worktree: {r.stderr}")
            try:
                old = git("rev-parse", "HEAD", cwd=tmp).stdout.strip()
                if (bad := _do_merge(tmp, branch, run_id)):
                    return bad
                new = git("rev-parse", "HEAD", cwd=tmp).stdout.strip()
                u = git("update-ref", f"refs/heads/{target}", new, old, cwd=repo)
                if u.returncode:  # target moved under us despite the lock (someone outside graphtory): retry
                    return _fail(f"{target} moved during merge: {u.stderr}", retryable=True)
                return {"status": "pass", "output": f"merged {branch} into {target} at {new[:10]}"}
            finally:
                _rm_worktree(repo, tmp)
    except LockTimeout as e:
        return _fail(f"merge lock timeout, retry: {e}", retryable=True)


def _rm_worktree(repo, path) -> None:
    if os.path.lexists(path):
        git("worktree", "remove", "--force", path, cwd=repo)
        shutil.rmtree(path, ignore_errors=True)
    git("worktree", "prune", cwd=repo)


def cleanup_run(repo: str, run_id: str, status: str = "") -> dict:
    """Remove the run's worktree; delete its branch (local, and remote if GRAPHTORY_REMOTE) when merged, or failed with
    GRAPHTORY_KEEP_FAILED=0. Failed/unmerged branches are kept by default for debugging."""
    branch = f"graphtory/{run_id}"
    _rm_worktree(repo, os.path.join(repo, ".graphtory", "worktrees", run_id))
    deleted = False
    if _has_branch(repo, branch):
        merged = git("merge-base", "--is-ancestor", branch, target_branch(repo, run_id), cwd=repo).returncode == 0
        keep_failed = os.environ.get("GRAPHTORY_KEEP_FAILED", "1") != "0"
        if merged or (status != "pass" and not keep_failed):
            deleted = git("branch", "-D", branch, cwd=repo).returncode == 0
    if deleted and os.environ.get("GRAPHTORY_REMOTE"):
        git("push", "-q", os.environ["GRAPHTORY_REMOTE"], "--delete", f"refs/heads/{branch}", cwd=repo)
    if deleted:
        with contextlib.suppress(OSError):
            os.remove(_target_file(repo, run_id))
    git("worktree", "prune", cwd=repo)
    return {"branch_deleted": deleted}


def gc(repo: str, days: float, home: str, active=lambda run_id: False) -> dict:
    """Sweep worktrees older than `days` for finished/unknown runs, and the build pool's old checkouts and refs."""
    cutoff, swept, refs = time.time() - days * 86400, [], []
    wts = os.path.join(repo, ".graphtory", "worktrees")
    for name in sorted(os.listdir(wts)) if os.path.isdir(wts) else []:
        p = os.path.join(wts, name)
        if os.path.getmtime(p) < cutoff and not active(name):
            _rm_worktree(repo, p)
            swept.append(name)
    pool = os.path.join(home, "pool")
    for bare in sorted(os.listdir(pool)) if os.path.isdir(pool) else []:
        if not bare.endswith(".git"):
            continue
        b = os.path.join(pool, bare)
        wdir = os.path.join(pool, bare[:-4], "wt")
        for name in sorted(os.listdir(wdir)) if os.path.isdir(wdir) else []:
            if os.path.getmtime(os.path.join(wdir, name)) < cutoff:
                shutil.rmtree(os.path.join(wdir, name), ignore_errors=True)
        git("worktree", "prune", cwd=b)
        out = git("for-each-ref", "--format=%(refname) %(committerdate:unix)", "refs/heads/graphtory/", cwd=b).stdout
        for line in out.splitlines():
            ref, ts = line.rsplit(" ", 1)
            if int(ts) < cutoff:
                git("update-ref", "-d", ref, cwd=b)
                refs.append(ref)
        git("gc", "--auto", "-q", cwd=b)
    return {"worktrees": swept, "refs": refs}


def push_run(wt: str, run_id: str, remote: str) -> str | None:
    """Push HEAD to the run branch. A stale retry never overwrites a newer tip: the remote tip is fetched first and
    the push is --force-with-lease pinned to it (no lease when the ref does not exist yet). None = ok, else error."""
    ref = f"refs/heads/graphtory/{run_id}"
    ls = git("ls-remote", remote, ref, cwd=wt)
    if ls.returncode:
        return (ls.stderr + ls.stdout)[-2000:]
    old = ls.stdout.split()[0] if ls.stdout.strip() else ""
    for _ in range(2):
        if old:
            if git("fetch", "-q", remote, ref, cwd=wt).returncode == 0 and \
                    git("merge-base", "--is-ancestor", "FETCH_HEAD", "HEAD", cwd=wt).returncode:
                # remote tip is not behind us: if we are behind it, a newer attempt already landed (success)
                if git("merge-base", "--is-ancestor", "HEAD", "FETCH_HEAD", cwd=wt).returncode == 0:
                    return None
                return f"remote {ref} has diverged from this attempt; refusing to overwrite it"
        lease = f"--force-with-lease={ref}:{old}"  # empty old = ref must not exist
        r = git("push", "-q", lease, remote, f"HEAD:{ref}", cwd=wt)
        if not r.returncode:
            return None
        ls = git("ls-remote", remote, ref, cwd=wt)  # lease failed: remote moved; re-evaluate once
        new = ls.stdout.split()[0] if ls.stdout.strip() else ""
        if new == old:
            return (r.stderr + r.stdout)[-2000:]
        old = new
    return f"push of {ref} lost the race twice"
