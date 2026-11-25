from graphtory.plan import GATE_KINDS
from graphtory.templates.bugfix import bugfix_plan
from graphtory.validate import validate


def test_valid():
    assert validate(bugfix_plan("t", "fix x", "pytest")) == []


def test_loop_edge():
    p = bugfix_plan("t", "fix x", "pytest")
    e = next(e for e in p.edges if (e.src, e.dst) == ("team_review", "build"))
    assert e.when == "rejected" and e.max_loops == 3


def test_verify_signal():
    n = bugfix_plan("t", "fix x", "pytest").node("verify")
    assert n.signals[0].command == "pytest" and n.judge and n.locked


def test_prompts():
    p = bugfix_plan("t", "fix x", "pytest")
    for n in p.nodes:
        if n.kind not in GATE_KINDS and n.kind != "merge":
            assert n.prompt.strip(), n.id
            assert n.agent == "claude"


def test_failed_merge_cannot_reach_verify():
    e = next(e for e in bugfix_plan("t", "fix x", "pytest").edges if (e.src, e.dst) == ("merge", "verify"))
    assert e.when == "pass"


def test_judges_and_gates_never_ride_always_edges():
    # every gate and every VERDICT node must route on its status, or a fail/reject reaches PASS
    edges = bugfix_plan("t", "fix x", "pytest").edges
    for n in ("plan_gate", "review", "adversarial_review", "merge", "verify"):
        assert all(e.when != "always" for e in edges if e.src == n), n
