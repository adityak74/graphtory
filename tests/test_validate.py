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
    g.node("team_review", "team_review")
    g.node("merge_gate", "merge_gate")
    g.node("verify", "verify", judge=True, locked=verify_ok, signals=[SIG])
    chain = ["proposal"] + (["plan_gate"] if gate else []) + ["build"] + (["review"] if review else []) + ["team_review", "merge_gate", "verify"]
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


def two_builds(**kw):
    """proposal -> plan_gate -> build_a -> build_b -> review -> verify; review and verify loop back to build_a."""
    g = Graph("t", "t")
    for i, k in [("proposal", "proposal"), ("plan_gate", "plan_gate"), ("build_a", "build"), ("build_b", "build"),
                 ("review", "review"), ("team_review", "team_review"), ("merge_gate", "merge_gate"), ("merge", "merge")]:
        g.node(i, k)
    g.node("verify", "verify", judge=True, locked=True, signals=[SIG])
    for a, b in [("proposal", "plan_gate"), ("build_a", "build_b"), ("build_b", "review")]:
        g.edge(a, b)
    g.edge("plan_gate", "build_a", "approved")
    g.edge("plan_gate", "proposal", "rejected", 3)
    g.edge("review", "team_review", "pass")
    g.edge("team_review", "merge_gate", "approved")
    g.edge("team_review", "build_a", "rejected", 3)
    g.edge("merge_gate", "merge", "approved")
    g.edge("review", "build_a", "fail", 2)
    g.edge("merge", "verify", "pass")
    g.edge("verify", "build_a", "fail", 2)
    return g.compile()


def test_two_build_plan_is_valid():
    assert validate(two_builds()) == []


def test_a_path_that_skips_review_is_refused():
    p = two_builds()
    p.edges.append(Edge(src="build_b", dst="merge"))  # a second route out of build_b that never meets review
    assert any("review" in e for e in validate(p))


def test_a_path_that_skips_verify_is_refused():
    p = two_builds()
    p.edges = [e for e in p.edges if e.src != "merge"] + [Edge(src="merge", dst="verify", when="fail")]  # merge passing ends the run
    assert any("verify" in e for e in validate(p))


def test_a_path_that_skips_build_is_refused():
    p = two_builds()
    p.edges.append(Edge(src="plan_gate", dst="review", when="approved"))  # a second route that never meets a build
    assert any("build" in e for e in validate(p))


def _without(p, kind):
    """Drop every node of a kind and wire its predecessors straight to its approved/forward successors."""
    ids = {n.id for n in p.nodes if n.kind == kind}
    ins = [e for e in p.edges if e.dst in ids]
    outs = [e for e in p.edges if e.src in ids and e.when in ("always", "pass", "approved")]
    p.nodes = [n for n in p.nodes if n.id not in ids]
    p.edges = [e for e in p.edges if e.src not in ids and e.dst not in ids] + [
        Edge(src=i.src, dst=o.dst, when=i.when, max_loops=i.max_loops) for i in ins for o in outs]
    return p


def test_a_plan_without_the_team_review_gate_is_refused():
    assert any("team_review" in e for e in validate(_without(two_builds(), "team_review")))


def test_a_plan_without_the_merge_gate_is_refused():
    assert any("merge_gate" in e for e in validate(_without(two_builds(), "merge_gate")))


def test_a_deploy_node_needs_a_deploy_gate():
    p = two_builds()
    p.nodes.append(Node(id="deploy", kind="deploy"))
    p.edges = [e for e in p.edges if not (e.src == "merge" and e.dst == "verify")] + [
        Edge(src="merge", dst="deploy", when="pass"), Edge(src="deploy", dst="verify", when="always")]
    assert any("deploy_gate" in e for e in validate(p))
    p.nodes.append(Node(id="deploy_gate", kind="deploy_gate"))
    p.edges = [e for e in p.edges if not (e.src == "merge" and e.dst == "deploy")] + [
        Edge(src="merge", dst="deploy_gate", when="pass"), Edge(src="deploy_gate", dst="deploy", when="approved")]
    assert not any("deploy_gate" in e for e in validate(p))
