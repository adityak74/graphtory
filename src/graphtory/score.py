"""The locked score. Lower is better. Judge-class: a candidate change must never be able to alter it.

`WEIGHTS` is frozen and fingerprinted; tests/test_score.py fails if either changes without a human updating the
recorded fingerprint (the same edit that a reviewer would see in the diff).
"""
import hashlib
import inspect
import json
from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class Weights:
    never_passed: int = 1000   # a run that never reached a passing verify scores worst
    loop: int = 10             # per failed/rejected verdict that sent work back
    pause: int = 25            # per loop-cap or credit-cap pause
    ignored: int = 5           # per ignored gate decision
    not_first_try: int = 15    # first verify did not pass


WEIGHTS = Weights()
FINGERPRINT = "417e9d2655ade801"  # sha256(json(WEIGHTS))[:16]; update only with owner approval


def fingerprint(w: Weights = WEIGHTS) -> str:
    """Covers the weights and the source of score(), so neither can change silently."""
    body = json.dumps(asdict(w), sort_keys=True) + inspect.getsource(score)
    return hashlib.sha256(body.encode()).hexdigest()[:16]


def score(run_events: list[dict]) -> dict:
    """run_events: Projection.events() rows (type, node_id, data). Returns the parts and one scalar."""
    ev = run_events
    verdicts = [e["data"].get("status") for e in ev if e["type"] == "node_finished" and e["node_id"] == "verify"]
    loops = sum(1 for e in ev if e["type"] == "node_finished" and e["data"].get("status") in ("fail", "rejected"))
    loops += sum(1 for e in ev if e["type"] == "gate_decided" and e["data"].get("decision") == "rejected")
    ignored = sum(1 for e in ev if e["type"] == "gate_ignored" and "decision" in e["data"])
    pauses = sum(1 for e in ev if e["type"] == "paused")
    first = bool(verdicts) and verdicts[0] == "pass"
    passed = "pass" in verdicts
    w = WEIGHTS
    if not passed:
        scalar = w.never_passed
    else:
        scalar = loops * w.loop + pauses * w.pause + ignored * w.ignored + (0 if first else w.not_first_try)
    return {"first_try_pass": first, "passed": passed, "loops": loops, "ignored": ignored, "pauses": pauses, "scalar": scalar}
