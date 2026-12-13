import uuid
from graphtory.dsl import Graph
from graphtory.plan import Plan, Signal

def new_task_id() -> str:
    """128-bit run id: matches the run_id regex and is a valid git branch name (8 hex chars collided at ~65k runs)."""
    return uuid.uuid4().hex


VERDICT = "End your reply with a final line `VERDICT: PASS` or `VERDICT: FAIL`."
# a smaller model otherwise implements the whole fix while "planning", runs past the node limit, and build redoes it
READ_ONLY = "Do not create or edit files and do not implement the fix: a later step does that. Put your answer in your reply, briefly."

# A cut-off build restarts with no memory, so only file edits survive: a local model that investigated first, then
# wrote a test, then fixed, spent two hours without editing anything.
BUILD_ORDER = ("The plan is approved and the earlier outputs already locate the cause. Check the worktree for changes a "
               "cut-off session left, then edit the code early with the minimal fix, and only then add a test and run it.")


def bugfix_plan(task_id: str, title: str, test_cmd: str, agent: str = "claude") -> Plan:
    g = Graph(task_id, title)
    g.node("proposal", "proposal", agent=agent, prompt=f"Write a short spec for the fix: {title}. Cover root cause, approach and risks. {READ_ONLY}")
    g.node("context", "context", agent=agent, prompt=f"Gather the code context relevant to: {title}. List the files and functions involved. {READ_ONLY}")
    g.node("plan_gate", "plan_gate")
    g.node("build", "build", agent=agent, prompt=f"Fix: {title}. {BUILD_ORDER}")
    g.node("review", "review", agent=agent, prompt=f"Review the change against the proposal for: {title}. {VERDICT}")
    g.node("adversarial_review", "adversarial_review", agent=agent, prompt=f"Try to break the change for: {title}. Look for edge cases and regressions. {VERDICT}")
    g.node("pr", "pr", agent=agent, prompt=f"Summarise the change for: {title} as a pull request description.")
    g.node("team_review", "team_review")
    g.node("merge_gate", "merge_gate")
    g.node("merge", "merge")
    g.node("verify", "verify", agent=agent, judge=True, locked=True,
           prompt=f"Verify the fix for: {title}. Run the test suite and judge the results.",
           signals=[Signal(id="tests", description="test suite passes", command=test_cmd)])
    for a, b in [("proposal", "context"), ("context", "plan_gate"), ("build", "review"), ("pr", "team_review"),
                 ("merge_gate", "merge")]:
        g.edge(a, b)
    g.edge("merge", "verify", "pass")  # a failed merge must end the run, never reach verify
    # a failed verdict or a rejected plan must loop back (capped), never ride an `always` edge to PASS
    g.edge("plan_gate", "build", "approved")
    g.edge("plan_gate", "proposal", "rejected", 3)
    g.edge("review", "adversarial_review", "pass")
    g.edge("review", "build", "fail", 2)
    g.edge("adversarial_review", "pr", "pass")
    g.edge("adversarial_review", "build", "fail", 2)
    g.edge("team_review", "build", "rejected", 3)
    g.edge("team_review", "merge_gate", "approved")
    g.edge("verify", "build", "fail", 2)
    return g.compile()
