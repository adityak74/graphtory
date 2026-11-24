from graphtory.dsl import Graph
from graphtory.plan import Edge, Node, Plan, Signal
from graphtory.validate import validate

SIG = Signal(id="s", description="d", command="true")


def base(*, review=True, gate=True, verify_ok=True, back_loops=3, extra=None, edge_extra=None, dup=False):
    """proposal -> plan_gate -> build -> review -> verify, verify -fail-> build."""
    g = Graph("t", "t")
    g.node("proposal", "proposal")
    if gate:
        g.node("plan_gate", "plan_gate")
    g.node("build", "build")
    if review:
        g.node("review", "review")
    g.node("verify", "verify", judge=True, locked=verify_ok, signals=[SIG])
    chain = ["proposal"] + (["plan_gate"] if gate else []) + ["build"] + (["review"] if review else []) + ["verify"]
    for a, b in zip(chain, chain[1:]):
        g.edge(a, b)
    g.edge("verify", "build", "fail", max_loops=back_loops)
    p = g.compile()
    if extra:
        p.nodes += extra
    if edge_extra:
        p.edges += edge_extra
    if dup:
        p.nodes.append(Node(id="build", kind="build"))
    return p


def test_base_is_valid():
    assert validate(base()) == []


def test_rule1_unknown_edge_target():
    assert len(validate(base(edge_extra=[Edge(src="build", dst="zzz")]))) == 1


def test_rule2_duplicate_ids():
    assert len(validate(base(dup=True))) == 1


def test_rule3_missing_review():
    assert len(validate(base(review=False))) == 1


def test_rule4_missing_plan_gate():
    assert len(validate(base(gate=False))) == 1


def test_rule4_other_gate_first():
    g = Graph("t", "t")
    for i, k in [("proposal", "proposal"), ("tr", "team_review"), ("plan_gate", "plan_gate"),
                 ("build", "build"), ("review", "review")]:
        g.node(i, k)
    g.node("verify", "verify", judge=True, locked=True, signals=[SIG])
    for a, b in [("proposal", "tr"), ("tr", "plan_gate"), ("plan_gate", "build"), ("build", "review"),
                 ("review", "verify")]:
        g.edge(a, b)
    assert len(validate(g.compile())) == 1


def test_rule5_verify_not_locked():
    assert len(validate(base(verify_ok=False))) == 1


def test_rule6_back_edge_without_max_loops():
    assert len(validate(base(back_loops=None))) == 1


def test_rule7_two_entries():
    assert len(validate(base(extra=[Node(id="orphan", kind="build")]))) == 1


def test_bugfix_shape_is_valid():
    g = Graph("t", "bugfix")
    for i in ["proposal", "context", "plan_gate", "build", "review", "adversarial_review", "pr",
              "team_review", "merge_gate", "merge"]:
        g.node(i, i)
    g.node("verify", "verify", judge=True, locked=True, signals=[SIG])
    chain = ["proposal", "context", "plan_gate", "build", "review", "adversarial_review", "pr", "team_review"]
    for a, b in zip(chain, chain[1:]):
        g.edge(a, b)
    g.edge("team_review", "build", "rejected", max_loops=3)
    g.edge("team_review", "merge_gate", "approved")
    g.edge("merge_gate", "merge")
    g.edge("merge", "verify")
    g.edge("verify", "build", "fail", max_loops=2)
    assert validate(g.compile()) == []
