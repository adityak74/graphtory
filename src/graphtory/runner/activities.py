import asyncio
import dataclasses
import hashlib
import hmac
import json
import logging
import os
import re
import subprocess
import sys

from temporalio import activity
from temporalio.exceptions import ApplicationError

from graphtory.plan import Node, Signal
from graphtory import skills as skill_lib
from graphtory.plugins import CapExceeded, load_adapter
from graphtory.projection import Projection
from graphtory.verify import run_signals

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


def _merge(repo: str, run_id: str) -> dict:
    r = _git("merge", "--no-ff", "-m", f"graphtory merge {run_id}", f"graphtory/{run_id}", cwd=repo)
    if r.returncode:
        _git("merge", "--abort", cwd=repo)  # never leave the user's checkout mid-merge
        return {"status": "fail", "output": (r.stderr + r.stdout)[-4000:]}
    return {"status": "pass", "output": r.stdout[-4000:]}


@activity.defn(name="ensure_worktree")
async def ensure_worktree(repo: str, run_id: str) -> str:
    _check_run_id(run_id)
    return await asyncio.to_thread(_ensure_worktree, os.path.abspath(repo), run_id)


@activity.defn(name="run_node")
async def run_node(req: dict) -> dict:
    run_id, repo, nd = req["run_id"], os.path.abspath(req["repo"]), req["node"]
    _check_run_id(run_id)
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
        hit = p.cache_get(key)
        if hit:
            return json.loads(hit)
        wt = await ensure_worktree(repo, run_id)
        try:
            header = (f"Graphtory run_id={run_id} node_id={node.id}. "
                      f"Use the graphtory MCP tools for prior outputs: call get_run_state with run_id=\"{run_id}\".\n\n")
            res = await load_adapter(node.agent).run(node, header + skill_text + node.prompt, wt, req["mcp_url"])
        except CapExceeded as e:
            raise ApplicationError(str(e) or "cap exceeded", type="CapExceeded", non_retryable=True) from e
        err = await asyncio.to_thread(_commit, wt, node.id)
        if err:
            return {"status": "fail", "output": err}
        out = {"status": res.status, "output": res.output}
        p.cache_put(key, json.dumps(out))
        return out
    finally:
        p.close()


@activity.defn(name="run_verify")
async def run_verify(req: dict) -> dict:
    _check_run_id(req["run_id"])
    signals = [Signal(**s) for s in req["node"].get("signals", [])]
    wt = await ensure_worktree(os.path.abspath(req["repo"]), req["run_id"])
    results = await asyncio.to_thread(run_signals, signals, wt)
    ok = bool(results) and all(r.passed for r in results)
    return {"status": "pass" if ok else "fail", "results": [dataclasses.asdict(r) for r in results]}


def approvers() -> dict | None:
    """name -> token from {home}/approvers.json, or None when gate authentication is off."""
    try:
        with open(os.path.join(graphtory_home(), "approvers.json")) as f:
            return json.load(f)
    except FileNotFoundError:
        return None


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
    p = Projection(db_path())
    try:
        p.apply(event)
    finally:
        p.close()


@activity.defn(name="notify")
async def notify(msg: dict) -> None:
    # ponytail: logs + stderr; notifier plugins come with the UI plan
    line = f"graphtory notify: {json.dumps(msg, default=str)}"
    print(line, file=sys.stderr)
    log.info(line)


ACTIVITIES = [run_node, run_verify, record_event, notify, ensure_worktree, verify_approval]
