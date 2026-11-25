"""`graphtory dream`: read what the runs say and write the morning report.

Only step 1 (gather signals) and step 7 (report) of the spec's dream mode. It proposes and changes nothing: no optimizer,
no snapshot replay, no auto-revert yet, because those need a locked score to judge a change against.
"""
from collections import Counter

from graphtory.projection import Projection


def _n(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def report(p: Projection) -> str:
    runs = p.runs()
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
