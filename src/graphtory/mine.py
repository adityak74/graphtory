"""Idea 9: rejection reasons at human gates become candidate TIGHTEN-ONLY edits to the graph template.

Pipeline: rejections from runs outside the held-out third -> a model turns them into ops + trigger words -> the
candidate must only add checks or lower caps -> it must still validate -> its triggers must recur in the held-out
runs' rejections -> a human signs it (dream.adopt). The model writes data only; nothing here runs a command.

What the replay does NOT prove: that the new check would have caught the problem. It shows the complaint recurs
in runs the rule was not mined from, and that the edit cannot loosen anything. Tested on fabricated histories.
"""
import json

from graphtory.dream import _extract
from graphtory.plan import Node, Plan
from graphtory.replay import Candidate, apply, is_held_out
from graphtory.validate import validate

MINE = """Humans rejected agent work at review gates, with these reasons:
%s

Reply with ONE JSON object and nothing else: {"ops": [...], "triggers": ["word", ...]} with 1..2 ops that would have
caught this before a human had to. Allowed ops only:
 {"op":"add_signal","id":"verify","signal":{"id":..,"description":..,"command":..}}
 {"op":"add_node","node":{"id":..,"kind":"review"|"adversarial_review","prompt":..},"edges":[{"src":..,"dst":..,"when":..,"max_loops":..}]}
 {"op":"set_loop_cap","src":A,"dst":B,"max_loops":N}  (N must be LOWER than now)
`triggers`: 1..4 lowercase words that would appear in a future rejection of the same kind.
Graph: %s
"""


def rejections(runs: dict[str, list[dict]]) -> list[dict]:
    return [{"run_id": rid, "node": e["node_id"], "reason": (e["data"].get("reason") or "").strip()}
            for rid, evs in runs.items() for e in evs
            if e["type"] == "gate_decided" and e["data"].get("decision") == "rejected" and (e["data"].get("reason") or "").strip()]


def tightening_violations(plan: Plan, c: Candidate) -> list[str]:
    bad = []
    for op in c.ops:
        k = op.get("op")
        if k == "add_signal":
            continue
        if k == "add_node":
            if op.get("node", {}).get("kind") not in ("review", "adversarial_review"):
                bad.append("add_node must be a review or adversarial_review")
        elif k == "set_loop_cap":
            cur = [e.max_loops for e in plan.edges if (e.src, e.dst) == (op.get("src"), op.get("dst")) and e.max_loops is not None]
            if not cur or not isinstance(op.get("max_loops"), int) or op["max_loops"] >= min(cur):
                bad.append("set_loop_cap must lower an existing cap")
        else:
            bad.append(f"{k} can loosen the graph")
    return bad


async def mine(plan: Plan, runs: dict[str, list[dict]], adapter, tries: int = 3) -> tuple[Candidate, list[str]]:
    train = rejections({r: e for r, e in runs.items() if not is_held_out(r)})  # held-out runs are never shown
    if not train:
        raise ValueError("no rejection reasons in the training runs")
    graph = json.dumps({"nodes": [(n.id, n.kind) for n in plan.nodes], "edges": [(e.src, e.dst, e.when, e.max_loops) for e in plan.edges]})
    err = ""
    for _ in range(tries):
        prompt = MINE % ("\n".join(f"- at {r['node']}: {r['reason']}" for r in train), graph) + (f"\nRejected: {err}\n" if err else "")
        res = await adapter.run(Node(id="mine", kind="proposal"), prompt, ".", "http://127.0.0.1:1/mcp")
        try:
            d = _extract(res.output)
            c, trig = Candidate(d["ops"]), [str(t).lower() for t in d["triggers"]][:4]
            if not c.ops or len(c.ops) > 2 or not trig:
                raise ValueError("need 1..2 ops and 1..4 triggers")
            if v := tightening_violations(plan, c):
                raise ValueError("; ".join(v))
            return c, trig
        except (ValueError, KeyError, TypeError) as e:
            err = str(e)[:300]
    raise ValueError(f"no usable candidate after {tries} tries: {err}")


def evaluate_mined(plan: Plan, c: Candidate, triggers: list[str], runs: dict[str, list[dict]]) -> dict:
    """Never 'ship': a mined edit always waits for a signed human approval."""
    if v := tightening_violations(plan, c):
        return {"verdict": "rejected", "reasons": v}
    if errs := validate(apply(plan, c)):
        return {"verdict": "rejected", "reasons": ["fails validate: " + "; ".join(errs)]}
    held = {r: e for r, e in runs.items() if is_held_out(r)}
    hits = [r for r in rejections(held) if any(t in r["reason"].lower() for t in triggers)]
    res = {"held_out_runs": len(held), "held_out_rejections": len(rejections(held)), "catches": len(hits)}
    if not hits:
        return {"verdict": "rejected", "reasons": ["its triggers never recur in held-out rejections"], **res}
    return {"verdict": "needs_human_gate", "reasons": [f"tighten-only; triggers recur in {len(hits)} held-out rejection(s); needs a signed approval"], **res}
