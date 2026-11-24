from graphtory.dsl import Graph


def test_compile_builds_plan():
    g = Graph("t1", "title")
    g.node("a", "build")
    g.node("b", "review")
    g.edge("a", "b")
    p = g.compile()
    assert [n.id for n in p.nodes] == ["a", "b"]
    assert p.edges[0].src == "a" and p.edges[0].dst == "b"
