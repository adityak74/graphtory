"""`graphtory dream`: read what the runs say and write the morning report.

Only step 1 (gather signals) and step 7 (report) of the spec's dream mode. It proposes and changes nothing: no optimizer,
no snapshot replay, no auto-revert yet, because those need a locked score to judge a change against.
"""
from collections import Counter

from graphtory.projection import Projection


def _n(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def report(p: Projection, runs: list[dict] | None = None) -> str:
    """runs: the (bounded) run list to cover; events are read one run at a time, never all at once."""
    runs = p.runs() if runs is None else runs
    if not runs:
        return "Graphtory morning report: no runs yet, nothing to learn from.\n"
    status = Counter(r["status"] for r in runs)
    sent_back: Counter = Counter()      # node -> times it failed or was rejected
    sent_back_runs: dict[str, set] = {}
    first_verify: list[str] = []        # per run that reached verify: its first verdict
    ignored: Counter = Counter()
    pauses = 0
    for r in runs:
        evs = p.events(r["run_id"])
        for e in evs:
            d = e["data"]
            if e["type"] == "node_finished" and d.get("status") in ("fail", "rejected") and e["node_id"] != "verify":
                sent_back[e["node_id"]] += 1
                sent_back_runs.setdefault(e["node_id"], set()).add(r["run_id"])
            elif e["type"] == "gate_ignored" and "decision" in d:
                ignored[d.get("reason", "other")] += 1
            elif e["type"] == "paused":
                pauses += 1
        verdicts = [e["data"].get("status") for e in evs if e["type"] == "node_finished" and e["node_id"] == "verify"]
        if verdicts:
            first_verify.append(verdicts[0])

    lines = ["# Graphtory morning report", "", f"{_n(len(runs), 'run')}: " + ", ".join(f"{c} {s}" for s, c in status.most_common()), ""]
    props = []
    for node, c in sent_back.most_common():
        k = len(sent_back_runs[node])
        lines.append(f"- {node} sent work back {_n(c, 'time')} in {_n(k, 'run')}")
        if c >= 2:
            props.append(f"Read the prompt of `{node}` and the loops it caused; a node that keeps sending work back is either too strict or the build prompt leaves something out.")
    if first_verify:
        bad = first_verify.count("fail")
        lines.append(f"- verify failed first time in {bad} of {len(first_verify)} runs that reached it")
        if bad * 2 >= len(first_verify) and bad:
            props.append("Verify catches things the build step misses. Put the signal's failure modes (edge cases, error handling) into the build prompt.")
    if ignored:
        total = sum(ignored.values())
        lines.append(f"- {_n(total, 'gate decision')} {'was' if total == 1 else 'were'} ignored (" + ", ".join(f"{c} {w}" for w, c in ignored.most_common()) + ")")
        if ignored["bad proof"]:
            props.append("Ignored decisions with a bad proof mean someone approved or killed without the right token. Check who, and rotate tokens if it was not you.")
    if pauses:
        lines.append(f"- {_n(pauses, 'pause')} (loop cap or credit cap)")
        props.append("A pause means a loop cap or credit cap was hit. Raise the cap on that edge only if the loop was making progress.")
    lines += ["", "## Proposals", ""] + ([f"- {x}" for x in props] or ["- none; nothing stood out."])
    lines += ["", "This report only reads the projection, so nothing was changed."]
    return "\n".join(lines) + "\n"


# ---- optimizer, adoption, live confirmation, auto-revert ------------------------------------------------------------
import hashlib
import hmac
import json
import os
import shutil
import sys
import time

from graphtory.fsutil import atomic_write, locked

from graphtory.plan import Node, Plan
from graphtory.replay import Candidate, apply, evaluate, is_judge_class
from graphtory.runner.activities import approvers, graphtory_home
from graphtory.score import score

OPS = {"add_node", "remove_node", "set_prompt", "set_loop_cap", "add_signal"}
PROPOSE = """You tune a Graphtory task graph from its recorded runs. Reply with ONE JSON object and nothing else:
{"ops": [...]}. Each op is one of:
 {"op":"set_prompt","id":NODE,"prompt":TEXT} | {"op":"set_loop_cap","src":A,"dst":B,"max_loops":1..5}
 {"op":"add_node","node":{"id":..,"kind":"custom","prompt":..},"edges":[{"src":..,"dst":..,"when":..,"max_loops":..}]}
 {"op":"remove_node","id":NODE} | {"op":"add_signal","id":"verify","signal":{"id":..,"description":..,"command":..}}
Propose at most 3 ops that would have removed the loops, pauses and failures below. Anything touching verify, review,
a gate or a signal is held for a human, so do not try to loosen checks.

Graph: %s

Recorded runs:
%s
"""


def _extract(text: str) -> dict:
    a, b = text.find("{"), text.rfind("}")
    if a < 0 or b < a:
        raise ValueError("reply contains no JSON object")
    return json.loads(text[a:b + 1])


def parse_candidate(text: str) -> Candidate:
    ops = _extract(text).get("ops")
    if not isinstance(ops, list) or not ops or len(ops) > 3 or any(not isinstance(o, dict) or o.get("op") not in OPS for o in ops):
        raise ValueError(f"need 1..3 ops from {sorted(OPS)}")
    return Candidate(ops)


async def propose(plan: Plan, p: Projection, adapter, tries: int = 3, runs_meta: list[dict] | None = None) -> Candidate:
    """The model writes data (ops), never code that runs; evaluate() and a human decide what happens to it."""
    graph = json.dumps({"nodes": [(n.id, n.kind) for n in plan.nodes],
                        "edges": [(e.src, e.dst, e.when, e.max_loops) for e in plan.edges]})
    prompt = PROPOSE % (graph, report(p, runs_meta))
    err = ""
    for _ in range(tries):
        res = await adapter.run(Node(id="dream", kind="proposal"), prompt + (f"\nYour last reply was rejected: {err}\n" if err else ""),
                                ".", "http://127.0.0.1:1/mcp")
        try:
            return parse_candidate(res.output)
        except ValueError as e:
            err = str(e)[:300]
    raise ValueError(f"no usable candidate after {tries} tries: {err}")


def digest(c: Candidate) -> str:
    return hashlib.sha256(json.dumps(c.ops, sort_keys=True).encode()).hexdigest()[:16]


def adopt_proof(token: str, sha: str) -> str:
    return hmac.new(token.encode(), f"dream|{sha}".encode(), "sha256").hexdigest()


def store_path() -> str:
    return os.path.join(graphtory_home(), "dream.json")


class StoreError(Exception):
    pass


def _read_json(path: str):
    with open(path) as f:
        return json.load(f)


def load_store() -> list[dict]:
    """The adopted edits. A truncated or corrupt dream.json falls back to the .bak of the last good save (with a message
    on stderr); with no usable backup it raises StoreError rather than silently returning nothing."""
    path = store_path()
    try:
        return _read_json(path)
    except FileNotFoundError:
        return []
    except ValueError as e:
        try:
            rows = _read_json(path + ".bak")
        except (OSError, ValueError):
            raise StoreError(f"{path} is corrupt ({e}) and there is no usable {path}.bak; fix or delete it") from e
        print(f"graphtory: {path} is corrupt ({e}); using the last good copy {path}.bak", file=sys.stderr)
        return rows


def save_store(rows: list[dict]) -> None:
    """Atomic replace; the previous good file is kept as .bak. Callers doing read-modify-write hold store_lock()."""
    path = store_path()
    if os.path.exists(path):
        try:
            _read_json(path)
            shutil.copyfile(path, path + ".bak")  # only a file that parses becomes the backup
        except (OSError, ValueError):
            pass
    atomic_write(path, json.dumps(rows, indent=1))


def store_lock():
    return locked(store_path() + ".lock")


def live_mean(runs: dict[str, list[dict]]) -> float:
    return sum(score(evs)["scalar"] for evs in runs.values()) / len(runs)


def adopt(plan: Plan, c: Candidate, runs: dict, user: str = "", proof: str = "", verdict: dict | None = None) -> dict:
    """ship -> adopted; needs_human_gate -> adopted only with a signed approval of this exact candidate; else refused."""
    v = verdict or evaluate(plan, c, runs)  # a caller may bring its own gate (see mine.evaluate_mined)
    sha = digest(c)
    if v["verdict"] == "rejected":
        return {**v, "adopted": False}
    if v["verdict"] == "needs_human_gate":
        keys = approvers()
        if not user or (keys is not None and not (keys.get(user) and hmac.compare_digest(adopt_proof(keys[user], sha), proof))):
            return {**v, "adopted": False, "reasons": v["reasons"] + [f"needs approval of {sha}: graphtory dream --adopt FILE --user NAME"]}
    with store_lock():
        rows = load_store()
        if any(r["sha"] == sha and r["active"] for r in rows):
            return {**v, "adopted": False, "reasons": ["already adopted"]}
        rows.append({"sha": sha, "ops": c.ops, "by": user or "auto", "at": time.time(), "active": True,
                     "baseline": live_mean(runs) if runs else None, "seen": sorted(runs), "verdict": v["verdict"]})
        save_store(rows)
    return {**v, "adopted": True, "sha": sha}


def current_plan(base: Plan) -> Plan:
    """The template as it stands: the base plus every active adopted edit, in order."""
    for r in load_store():
        if r["active"]:
            base = apply(base, Candidate(r["ops"]))
    return base


def confirm(sha: str, runs: dict, min_runs: int = 3) -> dict:
    """Live check: runs that started after adoption must not score worse than the baseline before it; if they do, revert."""
    with store_lock():
        rows = load_store()
        row = next((r for r in rows if r["sha"] == sha and r["active"]), None)
        if row is None:
            return {"status": "unknown", "reasons": [f"no active adopted edit {sha}"]}
        live = {k: v for k, v in runs.items() if k not in row["seen"]}
        if len(live) < min_runs or row["baseline"] is None:
            return {"status": "waiting", "reasons": [f"{len(live)} of {min_runs} live runs since adoption"]}
        now = live_mean(live)
        if now > row["baseline"]:
            row["active"] = False
            save_store(rows)
            return {"status": "reverted", "reasons": [f"live score {now:.1f} is worse than baseline {row['baseline']:.1f}; edit switched off"]}
    return {"status": "confirmed", "reasons": [f"live score {now:.1f} vs baseline {row['baseline']:.1f}"]}


def revert(sha: str) -> bool:
    with store_lock():
        rows = load_store()
        hit = [r for r in rows if r["sha"] == sha and r["active"]]
        for r in hit:
            r["active"] = False
        if hit:
            save_store(rows)
    return bool(hit)
