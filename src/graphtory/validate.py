from collections import Counter

from graphtory.plan import GATE_KINDS, Plan

JUDGE_KINDS = GATE_KINDS | {"review", "adversarial_review", "verify", "merge"}  # nodes that grade or decide take no skills


def validate(plan: Plan) -> list[str]:
    errs: list[str] = []
    ids = [n.id for n in plan.nodes]
    kinds = {n.id: n.kind for n in plan.nodes}
    if any(c > 1 for c in Counter(ids).values()):
        errs.append("duplicate node ids")
    if any(e.src not in kinds or e.dst not in kinds for e in plan.edges):
        errs.append("edge references unknown node")
    if any(e.max_loops is not None and not 1 <= e.max_loops <= 5 for e in plan.edges):
        errs.append("max_loops must be between 1 and 5")
    if any(n.skills and n.kind in JUDGE_KINDS for n in plan.nodes):
        errs.append("judge nodes (review, verify, gates, merge) take no skills")
    if any(not r.sha for n in plan.nodes for r in n.skills):
        errs.append("every skill must be pinned by sha")
    if not {"review", "verify"} <= set(kinds.values()):
        errs.append("need at least one review and one verify node")
    if any(n.kind == "verify" and not (n.judge and n.locked and n.signals) for n in plan.nodes):
        errs.append("verify nodes must be judge, locked, and have signals")
    targets = {e.dst for e in plan.edges if e.max_loops is None}  # loop-back edges don't make a node a non-entry
    if len([i for i in set(ids) if i not in targets]) != 1:
        errs.append("need exactly one entry node")
    if not plan.nodes:
        return errs
    entry = ids[0]

    # rule 4: BFS from entry, stopping at gates; every first-hit gate must be plan_gate
    first, seen, queue = set(), {entry}, [entry]
    while queue:
        cur = queue.pop(0)
        if kinds.get(cur) in GATE_KINDS:
            first.add(kinds[cur])
            continue
        for e in plan.out_edges(cur):
            if e.dst not in seen:
                seen.add(e.dst)
                queue.append(e.dst)
    if "plan_gate" not in kinds.values() or first != {"plan_gate"}:
        errs.append("plan_gate must exist and be the first gate reachable from entry")

    # rule 6: back edges (target on DFS stack) need max_loops
    state: dict[str, int] = {}  # 1 = on stack, 2 = done
    bad = False

    def dfs(n: str) -> None:
        nonlocal bad
        state[n] = 1
        for e in plan.out_edges(n):
            if state.get(e.dst) == 1 and e.max_loops is None:
                bad = True
            elif e.dst not in state:
                dfs(e.dst)
        state[n] = 2

    dfs(entry)
    if bad:
        errs.append("back edge without max_loops")
    if errs:  # the path rules below assume a well-formed graph
        return errs

    # rule 7: a run that ends in "pass" must end at verify, so every other node needs an edge on its success path
    for n in plan.nodes:
        if n.kind != "verify" and not any(e.max_loops is None and e.when in ("always", "pass", "approved") for e in plan.out_edges(n.id)):
            errs.append(f"{n.id}: no forward edge on success, so a pass would end the run without verify")

    # rule 8: build, review and the human gates cannot be routed around; with one kind removed, verify must be unreachable from entry
    for kind in ("build", "review", "team_review", "merge_gate"):
        skip = {n.id for n in plan.nodes if n.kind == kind}
        seen, queue = {entry} - skip, [entry] if entry not in skip else []
        while queue:
            for e in plan.out_edges(queue.pop(0)):
                if e.dst not in seen and e.dst not in skip:
                    seen.add(e.dst)
                    queue.append(e.dst)
        if any(kinds[i] == "verify" for i in seen):
            errs.append(f"a path reaches verify without passing a {kind} node")

    # rule 9: deploy needs its gate; with deploy_gate removed, no deploy node may be reachable from entry
    skip = {n.id for n in plan.nodes if n.kind == "deploy_gate"}
    seen, queue = {entry} - skip, [entry] if entry not in skip else []
    while queue:
        for e in plan.out_edges(queue.pop(0)):
            if e.dst not in seen and e.dst not in skip:
                seen.add(e.dst)
                queue.append(e.dst)
    if any(kinds[i] == "deploy" for i in seen):
        errs.append("a path reaches deploy without passing a deploy_gate node")
    return errs
