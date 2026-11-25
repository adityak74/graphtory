"""Offline replay gate for dream mode: judge a proposed template edit against recorded, held-out runs.

No model calls. The simulator is an ESTIMATE: it re-walks each recorded run's per-node outcomes (the 1st, 2nd, ...
verdict a node gave) through the candidate graph. It cannot know what a changed prompt or a new node would really
say, so a node without a recorded outcome passes. It only answers "would the loops and pauses have changed if the
graph shape and caps had been this way".
"""
import hashlib
import json
from dataclasses import dataclass, field

from graphtory.plan import GATE_KINDS, Edge, Node, Plan, Signal
from graphtory.score import score
from graphtory.validate import validate

JUDGE_KINDS = GATE_KINDS | {"review", "adversarial_review", "verify"}
MAX_STEPS = 200


@dataclass
class Candidate:
    """ops: add_node {node, edges}, remove_node {id}, set_prompt {id, prompt}, set_loop_cap {src, dst, max_loops}, add_signal {id, signal},
    set_score {} (any change to the score or its weights)."""
    ops: list[dict] = field(default_factory=list)

    @staticmethod
    def load(path: str) -> "Candidate":
        with open(path) as f:
            return Candidate(json.load(f)["ops"])


def _is_judge(n: Node) -> bool:
    return n.kind in JUDGE_KINDS or n.judge or n.locked or bool(n.signals)


def is_judge_class(plan: Plan, c: Candidate) -> bool:
    """Touches verify, review, any gate, signals or the score, directly or via an edge to such a node."""
    judges = {n.id for n in plan.nodes if _is_judge(n)}
    for op in c.ops:
        kind = op.get("op")
        if kind == "add_signal":
            return True  # a signal runs a command on the host: always a human's call
        if kind not in ("add_node", "remove_node", "set_prompt", "set_loop_cap"):
            return True  # set_score, or anything unknown: fail closed
        if kind == "add_node":
            n = Node(**op["node"])
            if _is_judge(n) or any(e.get("src") in judges or e.get("dst") in judges for e in op.get("edges", [])):
                return True
        elif kind == "set_loop_cap":
            if op["src"] in judges or op["dst"] in judges:
                return True
        elif op["id"] in judges:
            return True
    return False


def apply(plan: Plan, c: Candidate) -> Plan:
    p = plan.model_copy(deep=True)
    for op in c.ops:
        kind = op["op"]
        if kind == "add_node":
            p.nodes.append(Node(**op["node"]))
            p.edges += [Edge(**e) for e in op.get("edges", [])]
        elif kind == "remove_node":
            p.nodes = [n for n in p.nodes if n.id != op["id"]]
            p.edges = [e for e in p.edges if op["id"] not in (e.src, e.dst)]
        elif kind == "set_prompt":
            p.node(op["id"]).prompt = op["prompt"]
        elif kind == "add_signal":
            p.node(op["id"]).signals.append(Signal(**op["signal"]))
        elif kind == "set_loop_cap":
            for e in p.edges:
                if (e.src, e.dst) == (op["src"], op["dst"]) and e.max_loops is not None:
                    e.max_loops = op["max_loops"]
    return p


def is_held_out(run_id: str) -> bool:
    """Stable split: about 1 run in 3 is held out. A candidate is only ever scored on these."""
    return int(hashlib.sha256(run_id.encode()).hexdigest(), 16) % 3 == 0


def _outcomes(events: list[dict]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for e in events:
        if e["type"] == "node_finished":
            out.setdefault(e["node_id"], []).append(e["data"].get("status"))
        elif e["type"] == "gate_decided":
            out.setdefault(e["node_id"], []).append(e["data"].get("decision"))
    return out


def simulate(plan: Plan, events: list[dict]) -> list[dict]:
    """Walk the recorded outcomes through `plan`; return synthetic events for score()."""
    queues = {k: list(v) for k, v in _outcomes(events).items()}
    sim = [e for e in events if e["type"] == "gate_ignored"]  # ignored decisions are about people, not the graph
    kinds = {n.id: n.kind for n in plan.nodes}
    taken: dict[tuple, int] = {}
    cur = plan.nodes[0].id
    for _ in range(MAX_STEPS):
        q = queues.get(cur)
        status = q.pop(0) if q else ("approved" if kinds[cur] in GATE_KINDS else "pass")
        key = "gate_decided" if kinds[cur] in GATE_KINDS else "node_finished"
        sim.append({"type": key, "node_id": cur, "data": {"status": status, "decision": status}})
        ok = status in ("pass", "approved")
        edges = [e for e in plan.out_edges(cur) if e.when == "always" or (e.when in ("pass", "approved") if ok else e.when in ("fail", "rejected"))]
        edges.sort(key=lambda e: e.when == "always")
        if not edges:
            break
        e = edges[0]
        if e.max_loops is not None:
            taken[(e.src, e.dst)] = taken.get((e.src, e.dst), 0) + 1
            if taken[(e.src, e.dst)] > e.max_loops:
                sim.append({"type": "paused", "node_id": cur, "data": {"reason": "loop cap"}})
                break
        cur = e.dst
    return sim


def mean_score(plan: Plan, runs: dict[str, list[dict]]) -> float:
    return sum(score(simulate(plan, evs))["scalar"] for evs in runs.values()) / len(runs)


def evaluate(plan: Plan, c: Candidate, runs: dict[str, list[dict]]) -> dict:
    """runs: run_id -> recorded events. Returns {verdict: ship | needs_human_gate | rejected, reasons, ...}."""
    if is_judge_class(plan, c):
        return {"verdict": "needs_human_gate", "reasons": ["touches a judge (verify, review, a gate, signals or the score); never auto-shipped"]}
    cand = apply(plan, c)
    errs = validate(cand)
    if errs:
        return {"verdict": "rejected", "reasons": ["fails validate: " + "; ".join(errs)]}
    held = {rid: evs for rid, evs in runs.items() if is_held_out(rid)}
    if not held:
        return {"verdict": "rejected", "reasons": ["no held-out runs to score against"]}
    before, after = mean_score(plan, held), mean_score(cand, held)
    res = {"held_out_runs": len(held), "before": before, "after": after}
    if after < before:
        return {"verdict": "ship", "reasons": [f"held-out score improved {before:.1f} -> {after:.1f} (estimate)"], **res}
    return {"verdict": "rejected", "reasons": [f"held-out score did not strictly improve ({before:.1f} -> {after:.1f})"], **res}
