import os
import signal as sigmod
import subprocess
from dataclasses import dataclass

from graphtory.plan import Signal


@dataclass
class SignalResult:
    id: str
    passed: bool
    flaky: bool
    output: str


def _run(s: Signal, workdir: str) -> tuple[bool, str, bool]:
    env = {"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", "")}
    p = subprocess.Popen(
        s.command, shell=True, cwd=workdir, env=env, text=True, errors="replace",
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True,
    )
    try:
        out, _ = p.communicate(timeout=s.timeout_s)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(p.pid, sigmod.SIGKILL)
        except ProcessLookupError:
            pass
        out, _ = p.communicate()
        return False, (out or "")[-4000:] + f"\ntimeout after {s.timeout_s}s", True
    return p.returncode == 0, out[-4000:], False


def run_signals(signals: list[Signal], workdir: str, reruns: int = 2) -> list[SignalResult]:
    results = []
    for s in signals:
        ok, out, timed_out = _run(s, workdir)
        flaky = False
        # ponytail: rerun heuristic; real quarantine is spec gap 2.
        if not ok and not timed_out:
            for _ in range(reruns):
                if _run(s, workdir)[0]:
                    flaky = True
                    break
        results.append(SignalResult(s.id, ok, flaky, out))
    return results
