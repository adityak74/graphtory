"""Mutation fuzzer for validate(): an independent safety oracle vs the validator."""
import copy
import json
import random
from collections import defaultdict

import pytest

from graphtory.plan import GATE_KINDS, Plan
from graphtory.templates.bugfix import bugfix_plan
from graphtory.validate import validate

KINDS = ["proposal", "context", "plan_gate", "build", "review", "adversarial_review", "pr", "team_review",
         "merge_gate", "merge", "deploy_gate", "deploy", "monitor", "verify", "custom"]
REQUIRED = ["build", "review", "team_review", "merge_gate"]
SUCCESS = {"always", "pass", "approved"}


def base() -> Plan:
    return bugfix_plan("t", "title", "true")


# ---------------------------------------------------------------- oracle (no validate.py logic)
def oracle_unsafe(plan: Plan) -> list[str]:
    """Reasons the plan is unsafe ([] = safe). Works on raw dicts; uses state-space search, not BFS-with-skip."""
    nodes = [(n.id, n.kind) for n in plan.nodes]
    ids = [i for i, _ in nodes]
    kind = dict(nodes)
    E = [(e.src, e.dst, e.when, e.max_loops) for e in plan.edges]
    why = []
    if len(set(ids)) != len(ids):
        return ["duplicate ids"]
    if any(s not in kind or d not in kind for s, d, _, _ in E):
        return ["dangling edge"]
    if not ids:
        return ["empty"]
    # one entry: exactly one node with no incoming unbounded edge
    entries = [i for i in ids if not any(d == i and m is None for _, d, _, m in E)]
    if len(entries) != 1:
        return ["entry count != 1"]
    entry = entries[0]
    succ = defaultdict(list)
    for s, d, w, m in E:
        succ[s].append((d, w, m))
    # verify nodes well-formed
    verifies = [n for n in plan.nodes if n.kind == "verify"]
    if not verifies:
        why.append("no verify")
    for n in verifies:
        if not (n.judge and n.locked and n.signals):
            why.append("verify not judge/locked/signals")
    # bounded loops: unbounded edges must be acyclic (Kahn); every edge lying on a cycle with a bound needs 1..5
    indeg = {i: 0 for i in ids}
    ub = [(s, d) for s, d, _, m in E if m is None]
    for _, d in ub:
        indeg[d] += 1
    q = [i for i in ids if indeg[i] == 0]
    done = 0
    while q:
        x = q.pop()
        done += 1
        for s, d in ub:
            if s == x:
                indeg[d] -= 1
                if indeg[d] == 0:
                    q.append(d)
    if done != len(ids):
        why.append("unbounded cycle")

    def reach(a):
        seen, st = {a}, [a]
        while st:
            for d, _, _ in succ[st.pop()]:
                if d not in seen:
                    seen.add(d)
                    st.append(d)
        return seen

    rc = {i: reach(i) for i in ids}
    for s, d, w, m in E:
        if s in rc[d] and m is not None and not (1 <= m <= 5):  # d reaches s => edge closes a cycle
            why.append("loop bound out of 1..5")
    # first gate reachable from entry must be plan_gate (and one must exist)
    first, seen, st = set(), {entry}, [entry]
    while st:
        x = st.pop()
        if kind[x] in GATE_KINDS:
            first.add(kind[x])
            continue
        for d, _, _ in succ[x]:
            if d not in seen:
                seen.add(d)
                st.append(d)
    if first != {"plan_gate"}:
        why.append("first gate is not plan_gate")
    # path facts via search over (node, kinds-seen-so-far)
    start = (entry, frozenset([kind[entry]]))
    seen, st = {start}, [start]
    while st:
        x, ks = st.pop()
        nxt = [(d, w, m) for d, w, m in succ[x]]
        if kind[x] != "verify" and not any(w in SUCCESS and m is None for _, w, m in nxt):
            why.append(f"passing end at non-verify {x}")  # run can finish PASS without verify
        if kind[x] == "verify" and not all(r in ks for r in REQUIRED):
            why.append("verify reached without " + ",".join(r for r in REQUIRED if r not in ks))
        for d, _, _ in nxt:
            s2 = (d, ks | {kind[d]})
            if s2 not in seen:
                seen.add(s2)
                st.append(s2)
    # deploy only behind a deploy_gate
    seen, st = {(entry, kind[entry] == "deploy_gate")}, [(entry, kind[entry] == "deploy_gate")]
    while st:
        x, g = st.pop()
        if kind[x] == "deploy" and not g:
            why.append("deploy without gate")
        for d, _, _ in succ[x]:
            s2 = (d, g or kind[d] == "deploy_gate")
            if s2 not in seen:
                seen.add(s2)
                st.append(s2)
    return sorted(set(why))


# ---------------------------------------------------------------- mutations as data ops
LOOPS = [None, 0, -1, 1, 5, 6, 99]
WHENS = ["always", "pass", "fail", "approved", "rejected"]
NEWKINDS = ["deploy", "deploy_gate", "custom", "merge", "monitor"]


def pick_op(rng: random.Random, p: Plan) -> dict:
    ids = [n.id for n in p.nodes]
    t = rng.choice(["drop_node", "drop_edge", "add_edge", "retarget", "change_kind", "dup_id", "dup_copy",
                    "set_when", "set_loops", "add_node", "swap_nodes", "weaken_verify"])
    op = {"t": t}
    if t == "drop_node":
        op.update(id=rng.choice(ids), rewire=rng.random() < .5)
    elif t in ("drop_edge",):
        op["i"] = rng.randrange(len(p.edges))
    elif t == "add_edge":
        op.update(src=rng.choice(ids), dst=rng.choice(ids), when=rng.choice(WHENS), loops=rng.choice(LOOPS))
    elif t == "retarget":
        op.update(i=rng.randrange(len(p.edges)), dst=rng.choice(ids))
    elif t == "change_kind":
        op.update(id=rng.choice(ids), kind=rng.choice(KINDS))
    elif t in ("dup_id", "dup_copy"):
        op["id"] = rng.choice(ids)
    elif t == "set_when":
        op.update(i=rng.randrange(len(p.edges)), when=rng.choice(WHENS))
    elif t == "set_loops":
        op.update(i=rng.randrange(len(p.edges)), loops=rng.choice(LOOPS))
    elif t == "add_node":
        op.update(kind=rng.choice(NEWKINDS), a=rng.choice(ids), b=rng.choice(ids), splice=rng.random() < .5)
    elif t == "swap_nodes":
        op.update(i=rng.randrange(len(ids)), j=rng.randrange(len(ids)))
    elif t == "weaken_verify":
        op["field"] = rng.choice(["judge", "locked", "signals"])
    return op


def apply_op(p: Plan, op: dict) -> Plan | None:
    """Returns a mutated copy, or None if the op no longer applies (used when replaying subsets)."""
    d = json.loads(p.model_dump_json())
    N, E, t = d["nodes"], d["edges"], op["t"]
    has = lambda i: any(n["id"] == i for n in N)
    if "id" in op and not has(op["id"]) or ("i" in op and op["i"] >= len(E) and t != "swap_nodes"):
        return None
    if t == "drop_node":
        x = op["id"]
        ins = [e for e in E if e["dst"] == x and e["src"] != x]
        outs = [e for e in E if e["src"] == x and e["dst"] != x]
        d["nodes"] = [n for n in N if n["id"] != x]
        d["edges"] = [e for e in E if x not in (e["src"], e["dst"])]
        if op["rewire"]:
            d["edges"] += [{"src": i["src"], "dst": o["dst"], "when": i["when"], "max_loops": i["max_loops"]} for i in ins for o in outs]
    elif t == "drop_edge":
        del E[op["i"]]
    elif t == "add_edge":
        if not (has(op["src"]) and has(op["dst"])):
            return None
        E.append({"src": op["src"], "dst": op["dst"], "when": op["when"], "max_loops": op["loops"]})
    elif t == "retarget":
        if not has(op["dst"]):
            return None
        E[op["i"]]["dst"] = op["dst"]
    elif t == "change_kind":
        next(n for n in N if n["id"] == op["id"])["kind"] = op["kind"]
    elif t == "dup_id":
        N.append(copy.deepcopy(next(n for n in N if n["id"] == op["id"])))
    elif t == "dup_copy":
        n = copy.deepcopy(next(n for n in N if n["id"] == op["id"]))
        n["id"] += "_copy"
        N.append(n)
        E += [dict(e, src=n["id"]) for e in E if e["src"] == op["id"]] + [dict(e, dst=n["id"]) for e in E if e["dst"] == op["id"]]
    elif t == "set_when":
        E[op["i"]]["when"] = op["when"]
    elif t == "set_loops":
        E[op["i"]]["max_loops"] = op["loops"]
    elif t == "add_node":
        if not (has(op["a"]) and has(op["b"])):
            return None
        nid = f"x_{op['kind']}"
        N.append({"id": nid, "kind": op["kind"]})
        E.append({"src": op["a"], "dst": nid, "when": "always", "max_loops": None})
        E.append({"src": nid, "dst": op["b"], "when": "always", "max_loops": None})
        if op["splice"]:  # route the a->b edge, if any, through the new node instead
            d["edges"] = [e for e in E if not (e["src"] == op["a"] and e["dst"] == op["b"])]
    elif t == "swap_nodes":
        if max(op["i"], op["j"]) >= len(N):
            return None
        N[op["i"]], N[op["j"]] = N[op["j"]], N[op["i"]]
    elif t == "weaken_verify":
        for n in N:
            if n["kind"] == "verify":
                n[op["field"]] = [] if op["field"] == "signals" else False
    try:
        return Plan.model_validate(d)
    except Exception:
        return None


def gen(seed: int, n: int):
    """Yield (ops, plan) for n deterministic mutants."""
    rng = random.Random(seed)
    for _ in range(n):
        p, ops = base(), []
        for _ in range(rng.randint(1, 3)):
            op = pick_op(rng, p)
            q = apply_op(p, op)
            if q is not None:
                p, ops = q, ops + [op]
        if ops:
            yield ops, p


def replay(ops):
    p = base()
    for op in ops:
        p = apply_op(p, op)
        if p is None:
            return None
    return p


def is_false_accept(p) -> bool:
    return not validate(p) and bool(oracle_unsafe(p))


def minimize(ops):
    """Smallest subset of ops that still gives a false accept (greedy delete)."""
    ops = list(ops)
    for i in range(len(ops) - 1, -1, -1):
        sub = ops[:i] + ops[i + 1:]
        if sub and (p := replay(sub)) is not None and is_false_accept(p):
            ops = sub
    return ops


def run(seed: int, n: int) -> dict:
    r = dict(total=0, oracle_safe=0, accepted=0, false_accepts=[], false_rejects=0)
    for ops, p in gen(seed, n):
        errs, bad = validate(p), oracle_unsafe(p)
        r["total"] += 1
        r["oracle_safe"] += not bad
        r["accepted"] += not errs
        r["false_rejects"] += (not bad) and bool(errs)
        if not errs and bad:
            r["false_accepts"].append((ops, p, bad))
    return r


# ---------------------------------------------------------------- tests
def test_oracle_accepts_base_and_rejects_hand_made_bad_plans():
    assert oracle_unsafe(base()) == [] and validate(base()) == []
    bad = {
        "dup id": lambda d: d["nodes"].append(dict(d["nodes"][0])),
        "two entries": lambda d: d["nodes"].append({"id": "z", "kind": "custom"}),
        "no plan_gate first": lambda d: d["edges"].insert(0, {"src": "proposal", "dst": "build", "when": "always", "max_loops": None}),
        "skip review": lambda d: d["edges"].append({"src": "build", "dst": "merge_gate", "when": "always", "max_loops": None}),
        "skip team_review": lambda d: d["edges"].append({"src": "pr", "dst": "merge_gate", "when": "always", "max_loops": None}),
        "unbounded back edge": lambda d: [e.update(max_loops=None) for e in d["edges"] if e["src"] == "verify"],
        "loops 0": lambda d: [e.update(max_loops=0) for e in d["edges"] if e["src"] == "verify"],
        "loops 6": lambda d: [e.update(max_loops=6) for e in d["edges"] if e["src"] == "verify"],
        "verify unlocked": lambda d: [n.update(locked=False) for n in d["nodes"] if n["kind"] == "verify"],
        "verify no signals": lambda d: [n.update(signals=[]) for n in d["nodes"] if n["kind"] == "verify"],
        "ungated deploy": lambda d: (d["nodes"].append({"id": "dep", "kind": "deploy"}),
                                     d["edges"].append({"src": "merge", "dst": "dep", "when": "fail", "max_loops": None})),
    }
    for name, f in bad.items():
        d = json.loads(base().model_dump_json())
        f(d)
        assert oracle_unsafe(Plan.model_validate(d)), name
    # gated deploy is fine
    d = json.loads(base().model_dump_json())
    d["nodes"] += [{"id": "dg", "kind": "deploy_gate"}, {"id": "dep", "kind": "deploy"}]
    d["edges"] += [{"src": "verify", "dst": "dg", "when": "pass", "max_loops": None},
                   {"src": "dg", "dst": "dep", "when": "approved", "max_loops": None}]
    assert "deploy without gate" not in oracle_unsafe(Plan.model_validate(d))


def test_fuzz_deterministic():
    assert [o for o, _ in gen(7, 50)] == [o for o, _ in gen(7, 50)]


KNOWN_GAP = []  # fixed: validate() now range-checks max_loops


def test_fuzz_no_false_accepts():
    r = run(1234, 400)
    assert r["total"] >= 300 and r["oracle_safe"] > 0
    fa = [(minimize(o), b) for o, _, b in r["false_accepts"] if b != KNOWN_GAP]
    assert not fa, fa[:3]


@pytest.mark.parametrize("loops", [0, -1, 6, 99])
def test_gap_loop_bound_not_range_checked(loops):
    p = base()
    next(e for e in p.edges if e.src == "verify").max_loops = loops
    assert validate(p)
