import asyncio
import contextlib
import dataclasses
import hashlib
import hmac
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time

from temporalio import activity
from temporalio.exceptions import ApplicationError

from graphtory.mcp_server import scoped_url
from graphtory.repos import ensure_repo
from graphtory.plan import Node, Signal
from graphtory import gitops
from graphtory import skills as skill_lib
from graphtory.plugins import CapExceeded, load_adapter
from graphtory.projection import Projection
from graphtory.verify import SignalResult, run_signals

log = logging.getLogger("graphtory")
_GIT = ["git", "-c", "user.name=graphtory", "-c", "user.email=graphtory@localhost"]


def graphtory_home() -> str:
    return os.environ.get("GRAPHTORY_HOME") or os.path.expanduser("~/.graphtory")


def db_path() -> str:
    return os.environ.get("GRAPHTORY_DB") or os.path.join(graphtory_home(), "shared.db")


def _check_run_id(run_id: str) -> None:
    if not isinstance(run_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", run_id):
        raise ApplicationError("invalid run_id", type="InvalidRunId", non_retryable=True)


def _git(*args, cwd=None) -> subprocess.CompletedProcess:
    return subprocess.run([*_GIT, *args], cwd=cwd, capture_output=True, text=True)


def _ensure_worktree(repo: str, run_id: str) -> str:
    # Disk: every run is a full checkout. For large repos use a partial clone (`git clone --filter=blob:none`) as the
    # primary checkout so each `git worktree` only fetches the blobs it touches.
    path = os.path.join(repo, ".graphtory", "worktrees", run_id)
    if os.path.isdir(path):
        return path
    common = _git("rev-parse", "--git-common-dir", cwd=repo).stdout.strip()
    exclude = os.path.join(os.path.abspath(os.path.join(repo, common)), "info", "exclude")
    os.makedirs(os.path.dirname(exclude), exist_ok=True)
    cur = open(exclude).read() if os.path.exists(exclude) else ""
    if ".graphtory/" not in cur.splitlines():
        with open(exclude, "a") as f:
            f.write(("" if not cur or cur.endswith("\n") else "\n") + ".graphtory/\n")
    branch = f"graphtory/{run_id}"
    exists = _git("rev-parse", "--verify", "-q", f"refs/heads/{branch}", cwd=repo).returncode == 0
    cmd = ["worktree", "add", path] + ([branch] if exists else ["-b", branch])
    r = _git(*cmd, cwd=repo)
    if r.returncode:
        raise RuntimeError(f"git worktree add failed: {r.stderr}")
    gitops.record_target(repo, run_id)  # the branch this run will land on, fixed at run start
    return path


# build artefacts are never the agent's work; keeping them out of commits stops them blocking the merge
_JUNK = ("**/__pycache__/**", "**/*.pyc", "**/.pytest_cache/**", "**/node_modules/**", "**/.venv/**", ".graphtory/**")


def _commit(wt: str, node_id: str) -> str | None:
    """Return None on success/no-op, else the error text."""
    st = _git("status", "--porcelain", cwd=wt)
    if st.returncode:
        return st.stderr.strip() or "git status failed"
    if not st.stdout.strip():
        return None
    for args in (["add", "-A", "--", ".", *(f":(exclude,glob){j}" for j in _JUNK)],
                 ["diff", "--cached", "--quiet"],  # only junk changed -> nothing to commit
                 ["-c", "commit.gpgsign=false", "commit", "--no-verify", "-m", f"graphtory: {node_id}"]):
        r = _git(*args, cwd=wt)
        if args[0] == "diff":
            if r.returncode == 0:
                return None
            continue
        if r.returncode:
            log.warning("git %s failed for %s: %s", args[0], node_id, r.stderr)
            return (r.stderr + r.stdout)[-4000:] or "git failed"
    return None


def _remote() -> str:
    """git URL both sides can reach (GRAPHTORY_REMOTE): the agent worker pushes each run's branch there, a build-pool
    worker with no local checkout fetches it to verify."""
    return os.environ.get("GRAPHTORY_REMOTE", "")


def _push(wt: str, run_id: str) -> str | None:
    return gitops.push_run(wt, run_id, _remote())


def _verify_remote(run_id: str, signals: list) -> list:
    """Fetch the run's branch into a cached bare clone, check it out detached, run the signals, throw the checkout away."""
    base = os.path.join(graphtory_home(), "pool", hashlib.sha256(_remote().encode()).hexdigest()[:12])
    bare, wt = base + ".git", os.path.join(base, "wt", run_id)
    os.makedirs(base, exist_ok=True)
    if not os.path.isdir(bare):
        _git("init", "--bare", "-q", bare)
    ref = f"refs/heads/graphtory/{run_id}"
    fetch = ["fetch", "-f", "-q"] + (["--filter=blob:none"] if os.environ.get("GRAPHTORY_PARTIAL_CLONE") == "1" else [])
    with gitops.flock(base + ".lock"):  # one fetch/worktree-add at a time per remote
        r = _git(*fetch, _remote(), f"+{ref}:{ref}", cwd=bare)
        if r.returncode:
            raise RuntimeError(f"cannot fetch {ref}: {r.stderr.strip()}")
        _git("gc", "--auto", "-q", cwd=bare)
        if os.path.lexists(wt):  # orphan from a crashed attempt
            _git("worktree", "remove", "--force", wt, cwd=bare)
            shutil.rmtree(wt, ignore_errors=True)
        _git("worktree", "prune", cwd=bare)
        r = _git("worktree", "add", "--detach", wt, ref, cwd=bare)
        if r.returncode:
            raise RuntimeError(f"git worktree add failed: {r.stderr}")
    try:
        return run_signals(signals, wt)
    finally:
        _git("worktree", "remove", "--force", wt, cwd=bare)


def _verify_ci(run_id: str, signals: list) -> list:
    """GRAPHTORY_CI_CMD hands each signal to an outside CI (GitHub Actions, Buildkite, Jenkins, any script): exit 0 = pass.
    The branch was already pushed to GRAPHTORY_REMOTE. ponytail: no reruns, a CI run is too dear to repeat for flakiness."""
    results = []
    for s in signals:
        env = {**os.environ, "GRAPHTORY_RUN_ID": run_id, "GRAPHTORY_BRANCH": f"graphtory/{run_id}",
               "GRAPHTORY_SIGNAL_ID": s.id, "GRAPHTORY_SIGNAL_CMD": s.command}
        try:
            p = subprocess.run(os.environ["GRAPHTORY_CI_CMD"], shell=True, env=env, text=True, errors="replace",
                               capture_output=True, timeout=s.timeout_s)
            results.append(SignalResult(s.id, p.returncode == 0, False, (p.stdout + p.stderr)[-4000:]))
        except subprocess.TimeoutExpired:
            results.append(SignalResult(s.id, False, False, f"CI timeout after {s.timeout_s}s"))
    return results


def _merge(repo: str, run_id: str) -> dict:
    return gitops.merge(repo, run_id)  # serialized, in a temp worktree, target branch only


@activity.defn(name="cleanup_run")
async def cleanup_run(repo: str, run_id: str, status: str = "") -> dict:
    _check_run_id(run_id)
    return await asyncio.to_thread(gitops.cleanup_run, os.path.abspath(repo), run_id, status)


@activity.defn(name="ensure_worktree")
async def ensure_worktree(repo: str, run_id: str) -> str:
    _check_run_id(run_id)
    return await asyncio.to_thread(lambda: _ensure_worktree(ensure_repo(repo), run_id))


@contextlib.asynccontextmanager
async def _heartbeats(every: float = 15.0):
    """Beat while a long activity runs so a dead worker is noticed at heartbeat_timeout (60s), not start_to_close (1h)."""
    async def beat():
        while True:
            with contextlib.suppress(RuntimeError):  # not inside an activity (unit tests call these directly)
                activity.heartbeat()
            await asyncio.sleep(every)
    t = asyncio.create_task(beat())
    try:
        yield
    finally:
        t.cancel()


@activity.defn(name="run_node")
async def run_node(req: dict) -> dict:
    async with _heartbeats():
        return await _run_node(req)


async def _run_node(req: dict) -> dict:
    run_id, nd = req["run_id"], req["node"]
    _check_run_id(run_id)
    repo = await asyncio.to_thread(ensure_repo, req["repo"])  # a URL becomes this worker's cached clone
    if nd["kind"] == "merge":
        return await asyncio.to_thread(_merge, repo, run_id)
    node = Node(**nd)
    try:
        skill_text = skill_lib.render_soul(node.soul) + skill_lib.render(node.skills)
    except skill_lib.SkillError as e:  # approved at plan time, changed since: refuse rather than run something nobody approved
        return {"status": "fail", "output": str(e)}
    shas = node.soul + "," + ",".join(r.sha for r in node.skills)
    key = hashlib.sha256(f"{run_id}|{node.id}|{req.get('visit', 1)}|{node.prompt}|{shas}".encode()).hexdigest()
    p = Projection(db_path())
    try:
        hit = await asyncio.to_thread(p.cache_get, key)
        if hit:
            return json.loads(hit)
        wt = await ensure_worktree(repo, run_id)
        try:
            header = (f"Graphtory run_id={run_id} node_id={node.id}. "
                      f"Use the graphtory MCP tools for prior outputs: call get_run_state with run_id=\"{run_id}\".\n\n")
            res = await load_adapter(node.agent).run(node, header + skill_text + node.prompt, wt,
                                                                    scoped_url(os.environ.get("GRAPHTORY_MCP_URL") or req["mcp_url"], graphtory_home(), run_id))
        except CapExceeded as e:
            raise ApplicationError(str(e) or "cap exceeded", type="CapExceeded", non_retryable=True) from e
        err = await asyncio.to_thread(_commit, wt, node.id)
        if not err and _remote():
            err = await asyncio.to_thread(_push, wt, run_id)
        if err:
            return {"status": "fail", "output": err}
        out = {"status": res.status, "output": res.output}
        await asyncio.to_thread(p.cache_put, key, json.dumps(out), run_id)
        return out
    finally:
        p.close()


@activity.defn(name="run_verify")
async def run_verify(req: dict) -> dict:
    async with _heartbeats():
        return await _run_verify(req)


async def _run_verify(req: dict) -> dict:
    _check_run_id(req["run_id"])
    signals = [Signal(**s) for s in req["node"].get("signals", [])]
    repo = await asyncio.to_thread(ensure_repo, req["repo"])
    if os.environ.get("GRAPHTORY_CI_CMD") and _remote():  # an outside CI runs the signals
        results = await asyncio.to_thread(_verify_ci, req["run_id"], signals)
    elif _remote() and not os.path.isdir(repo):  # a build-pool machine: no local checkout, so fetch the branch
        results = await asyncio.to_thread(_verify_remote, req["run_id"], signals)
    else:
        wt = await ensure_worktree(repo, req["run_id"])
        results = await asyncio.to_thread(run_signals, signals, wt)
    ok = bool(results) and all(r.passed for r in results)
    return {"status": "pass" if ok else "fail", "results": [dataclasses.asdict(r) for r in results]}


def _auth_required() -> bool:
    return os.environ.get("GRAPHTORY_REQUIRE_AUTH") == "1" or os.path.exists(os.path.join(graphtory_home(), "require_auth"))


_warned = False


def approvers() -> dict | None:
    """name -> token from {home}/approvers.json, or None when gate authentication is off.
    With auth required (GRAPHTORY_REQUIRE_AUTH=1 or {home}/require_auth), a missing/unreadable/empty file gives {}: nobody approves."""
    global _warned
    keys = None
    try:
        with open(os.path.join(graphtory_home(), "approvers.json")) as f:
            keys = json.load(f)
    except FileNotFoundError:
        pass
    except (OSError, ValueError):
        if not _auth_required():
            raise
    if isinstance(keys, dict) and keys:
        return keys
    if not _auth_required():
        return keys if isinstance(keys, dict) else None
    if not _warned:
        _warned = True
        log.error("gate authentication is required but %s/approvers.json is missing, empty or unreadable: refusing all approvals",
                  graphtory_home())
    return {}


def approval_proof(token: str, run_id: str, node: str, decision: str, n: int = 0) -> str:
    """n = how many times this gate has opened (or the run has paused, for resume), so a captured proof is dead next time."""
    return hmac.new(token.encode(), f"{run_id}|{node}|{decision}|{n}".encode(), "sha256").hexdigest()


@activity.defn(name="verify_approval")
async def verify_approval(req: dict) -> bool:
    keys = approvers()
    if keys is None:  # ponytail: authentication is opt-in; `graphtory approver-add` turns it on
        return True
    tok = keys.get(req["user"])
    return bool(tok) and hmac.compare_digest(
        approval_proof(tok, req["run_id"], req["node"], req["decision"], req.get("n", 0)), req.get("proof", ""))


@activity.defn(name="record_event")
async def record_event(event: dict) -> None:
    await asyncio.to_thread(_record_event, event)


def _record_event(event: dict, tries: int = 6) -> None:
    """Blocking sqlite write (run in a thread). Retries 'database is locked' with backoff: the workflow gives up on a
    failed event write, so losing it here would lose it for good."""
    for i in range(tries):
        p = None
        try:
            p = Projection(db_path())
            return p.apply(event)
        except sqlite3.OperationalError as e:
            if "locked" not in str(e) or i == tries - 1:
                raise
            time.sleep(0.05 * 2 ** i)
        finally:
            if p:
                p.close()


@activity.defn(name="notify")
async def notify(msg: dict) -> None:
    # ponytail: logs + stderr; notifier plugins come with the UI plan
    line = f"graphtory notify: {json.dumps(msg, default=str)}"
    print(line, file=sys.stderr)
    log.info(line)


ACTIVITIES = [run_node, run_verify, record_event, notify, ensure_worktree, verify_approval, cleanup_run]
