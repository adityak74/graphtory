import pytest
from pydantic import ValidationError

from graphtory.plan import Edge, Node, Plan


def test_plan_roundtrips_json():
    p = Plan(task_id="t1", title="x", nodes=[Node(id="a", kind="build")], edges=[])
    assert Plan.model_validate_json(p.model_dump_json()) == p


def test_unknown_kind_rejected():
    with pytest.raises(ValidationError):
        Node(id="a", kind="nope")


def test_out_edges():
    p = Plan(task_id="t", title="x", nodes=[Node(id="a", kind="build"), Node(id="b", kind="review")],
             edges=[Edge(src="a", dst="b")])
    assert [e.dst for e in p.out_edges("a")] == ["b"]


def test_node_unknown_raises_keyerror():
    p = Plan(task_id="t", title="x", nodes=[], edges=[])
    with pytest.raises(KeyError):
        p.node("zzz")
