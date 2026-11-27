"""`--repo` may be a git URL: each worker keeps its own cached clone under {home}/repos/<hash> and works from that."""
import hashlib
import os
import re
import subprocess

from graphtory.fsutil import locked

_SCP = re.compile(r"[A-Za-z0-9._-]+@[A-Za-z0-9._-]+:")
_ENV = {**os.environ, "GIT_ALLOW_PROTOCOL": "file:http:https:ssh", "GIT_TERMINAL_PROMPT": "0"}  # no ext:: command transports


def check_repo(repo: str) -> None:
    if not isinstance(repo, str) or not repo or repo.startswith("-"):
        raise ValueError(f"invalid repo {repo!r}")
    if is_url(repo) and re.search(r"\s", repo):
        raise ValueError("invalid repo url (whitespace)")


def is_url(repo: str) -> bool:
    return "://" in repo or bool(_SCP.match(repo))


def repo_arg(repo: str) -> str:
    """What the CLI hands the workflow: a URL unchanged, a local path made absolute."""
    check_repo(repo)
    return repo if is_url(repo) else os.path.abspath(repo)


def ensure_repo(repo: str) -> str:
    """Local path -> its absolute path. URL -> path of this worker's cached clone (cloned on first use, fetched after)."""
    check_repo(repo)
    if not is_url(repo):
        return os.path.abspath(repo)
    from graphtory.runner.activities import graphtory_home  # lazy: activities imports this module
    path = os.path.join(graphtory_home(), "repos", hashlib.sha256(repo.encode()).hexdigest()[:16])
    with locked(path + ".lock"):
        fetch = os.path.isdir(os.path.join(path, ".git"))
        cmd = ["git", "-C", path, "fetch", "--prune", "-q", "origin"] if fetch else ["git", "clone", "-q", "--", repo, path]
        r = subprocess.run(cmd, capture_output=True, text=True, env=_ENV)
        if r.returncode:
            raise RuntimeError(f"git {'fetch' if fetch else 'clone'} of {repo} failed: {r.stderr.strip()[:300]}")
    return path
