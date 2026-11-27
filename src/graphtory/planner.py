import json
import os
import shutil
import subprocess
import tempfile
import uuid

from graphtory import skills as skill_lib
from graphtory.plan import GATE_KINDS, Node, Plan, Signal
from graphtory.plugins import load_adapter
from graphtory.repos import ensure_repo
from graphtory.templates.bugfix import bugfix_plan, new_task_id
from graphtory.validate import JUDGE_KINDS, validate

MAX_LOOPS = 5
RULES = """You are the planner for Graphtory, an agent task-graph runner. Design the graph that will implement the task
below in the repository in your working directory (read it, do not change it).

Reply with ONE JSON object and nothing else: {"nodes": [...], "edges": [...]} in exactly the shape of the example.
Rules:
- Node kinds: proposal, context, plan_gate, build, review, adversarial_review, pr, team_review, merge_gate, merge, verify, custom.
- Agent nodes need a specific `prompt` written for this task (name the files, behaviour and edge cases you found). Gates and `merge` have no prompt.
- Split big work into several `build` nodes in sequence if that helps; each should be small enough to review.
- With several `build` nodes, chain them with `always` edges; every review, adversarial_review, team_review and verify failure loops back to the FIRST build so later builds re-run on top of it.
- Every path must pass a `build` and a `review` before `verify`; every node except `verify` needs an edge on its success path.
- The first node is the entry; `plan_gate` must be the first gate reached. There must be a `build`, a `review`, a `merge` and a final `verify` node.
- Edges: `when` is always|pass|fail|approved|rejected. Nodes that give a verdict or decision (plan_gate, review, adversarial_review, team_review, merge_gate, merge, verify) must route on it, never on `always`.
- Every loop-back edge needs `max_loops` (at most 5).
- Do not set signals, agent, judge or locked: they are filled in for you."""


class PlanError(Exception):
    pass


def _extract(text: str) -> dict:
    a, b = text.find("{"), text.rfind("}")
    if a < 0 or b < a:
        raise ValueError("reply contains no JSON object")
    return json.loads(text[a:b + 1])


def tighten(plan: Plan, test_cmd: str, agent: str) -> Plan:
    """The planner chooses the shape; it never chooses what runs on the host."""
    for n in plan.nodes:
        n.signals = []
        n.skills = [] if n.kind in JUDGE_KINDS else skill_lib.pin(n.skills)  # only the user's skills, only on non-judge nodes
        n.model = n.provider = None  # the planner does not pick which model or endpoint runs a node
        if n.kind not in GATE_KINDS and n.kind != "merge":
            n.agent = agent
        if n.kind == "verify":
            n.judge = n.locked = True
            n.signals = [Signal(id="tests", description="test suite passes", command=test_cmd)]
    for e in plan.edges:
        if e.max_loops is not None:
            e.max_loops = max(1, min(e.max_loops, MAX_LOOPS))
    skill_lib.pin_soul(plan)
    return plan


async def make_plan(repo: str, title: str, test_cmd: str, agent: str = "claude", tries: int = 3, task: str | None = None) -> Plan:
    example = bugfix_plan("example", "<the task>", test_cmd, agent)
    shape = json.dumps({"nodes": [n.model_dump(exclude={"signals", "agent", "judge", "locked", "model", "provider"}) for n in example.nodes],
                        "edges": [e.model_dump() for e in example.edges]}, indent=1)
    tmp = tempfile.mkdtemp()
    work = f"{tmp}/repo"
    # plan in a throwaway clone. Chosen over `worktree add`: a worktree registers itself in (and shares refs with) the
    # source repo, so a killed planner would leave it dirty; a clone cannot. file:// makes --depth 1 apply to local paths
    # (no history copied, only HEAD's tree); the agent only reads the tree.
    src = os.path.abspath(ensure_repo(repo))
    subprocess.run(["git", "clone", "-q", "--depth", "1", "--", f"file://{src}", work], check=True)
    errors = ""
    try:
        for _ in range(tries):
            prompt = f"{RULES}\n\nExample (the bug-fix graph):\n{shape}\n\nTask: {task or title}\n"
            if lib := skill_lib.describe():
                prompt += ("\nSkills you may attach to build, proposal, context, pr or custom nodes by adding a `skills` array of names "
                           "(never to review, verify, gates or merge):\n" + "\n".join(f"- {n}: {d}" for n, d in lib) + "\n")
            if errors:
                prompt += f"\nYour previous reply was rejected: {errors}\nFix that and reply with the JSON only.\n"
            res = await load_adapter(agent).run(Node(id="planner", kind="proposal", agent=agent), prompt, work, "http://127.0.0.1:1/mcp")
            try:
                plan = tighten(Plan.model_validate({**_extract(res.output), "task_id": new_task_id(), "title": title}),
                               test_cmd, agent)
                errs = validate(plan) + [f"need a {k} node" for k in ("build", "merge") if k not in {n.kind for n in plan.nodes}]
                if not errs:
                    return plan
                errors = "; ".join(errs)
            except ValueError as e:
                errors = str(e)[:500]
        raise PlanError(f"no valid plan after {tries} tries: {errors}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
