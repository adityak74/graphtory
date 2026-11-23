import os

from graphtory.projection import Projection


def ev(seq, type, node_id=None, run_id="r1", **data):
    return {"seq": seq, "run_id": run_id, "type": type, "node_id": node_id, "data": data}


def test_node_state_follows_events(tmp_path):
    p = Projection(str(tmp_path / "a.db"))
    p.apply(ev(1, "node_started", "n1"))
    assert p.node_states("r1") == {"n1": "running"}
    p.apply(ev(2, "node_finished", "n1", status="pass", output="x"))
    assert p.node_states("r1") == {"n1": "pass"}
    p.apply(ev(3, "node_added", None, id="n2"))
    p.apply(ev(4, "gate_waiting", "g"))
    p.apply(ev(5, "gate_decided", "g", decision="approved", user="u"))
    assert p.node_states("r1") == {"n1": "pass", "n2": "pending", "g": "approved"}


def test_apply_is_idempotent(tmp_path):
    p = Projection(str(tmp_path / "a.db"))
    e = ev(1, "fact", None, text="t", source_node="n1")
    p.apply(e)
    p.apply(e)
    assert p._db.execute("select count(*) from events").fetchone()[0] == 1
    assert len(p.facts("r1")) == 1


def test_seqless_events_get_negative_seq(tmp_path):
    p = Projection(str(tmp_path / "a.db"))
    p.apply(ev(1, "run_started"))
    p.apply({"run_id": "r1", "type": "fact", "data": {"text": "a"}})
    p.apply(ev(None, "fact", text="b"))
    p.apply(ev(2, "node_started", "n1"))
    seqs = [r[0] for r in p._db.execute("select seq from events order by rowid")]
    assert seqs == [1, -1, -2, 2]


def test_rebuild_matches_live(tmp_path):
    events = [
        ev(1, "run_started"),
        ev(2, "node_started", "n1"),
        ev(None, "fact", text="f1", source_node="n1"),
        ev(None, "finding", "n1", severity="high", text="bug"),
        ev(3, "handoff", "n1", data={"k": 1}),
        ev(4, "node_finished", "n1", status="pass", output="o"),
    ]
    a = Projection(str(tmp_path / "a.db"))
    for e in events:
        a.apply(e)
    b_path = tmp_path / "b.db"
    b = Projection(str(b_path))
    b._db.close()
    os.remove(b_path)
    b = Projection(str(b_path))
    b.rebuild(events)
    assert a.node_states("r1") == b.node_states("r1") == {"n1": "pass"}
    assert a.facts("r1") == b.facts("r1") != []
    assert a.findings("r1") == b.findings("r1") != []


def test_rebuild_keeps_cache(tmp_path):
    p = Projection(str(tmp_path / "a.db"))
    p.cache_put("k", "v")
    p.rebuild([ev(1, "node_started", "n1")])
    assert p.cache_get("k") == "v"
    assert p.cache_get("zz") is None


def test_cache_roundtrip(tmp_path):
    p = Projection(str(tmp_path / "sub" / "a.db"))
    p.cache_put("k", "v1")
    p.cache_put("k", "v2")
    assert p.cache_get("k") == "v2"


def test_first_event_seqless(tmp_path):
    p = Projection(str(tmp_path / "a.db"))
    p.apply(ev(None, "fact", text="a"))
    assert p._db.execute("select seq from events").fetchone()[0] == -1


def test_rebuild_replaces_populated_tables(tmp_path):
    events = [
        ev(1, "node_started", "n1"),
        ev(None, "fact", text="f1", source_node="n1"),
        ev(None, "finding", "n1", severity="high", text="bug"),
        ev(2, "handoff", "n1", data={"k": 1}),
        ev(3, "node_finished", "n1", status="pass", output="o"),
    ]
    a = Projection(str(tmp_path / "a.db"))
    for e in events:
        a.apply(e)
    b = Projection(str(tmp_path / "b.db"))
    for e in [ev(1, "node_started", "stale"), ev(2, "fact", text="old"),
              ev(3, "finding", "stale", severity="low", text="old"), ev(4, "handoff", "stale", x=1)]:
        b.apply(e)
    b.rebuild(events)
    assert b.node_states("r1") == a.node_states("r1") == {"n1": "pass"}
    assert b.facts("r1") == a.facts("r1") and len(b.facts("r1")) == 1
    assert b.findings("r1") == a.findings("r1") and len(b.findings("r1")) == 1
    q = "select node_id, data from handoffs order by rowid"
    assert b._db.execute(q).fetchall() == a._db.execute(q).fetchall()
    assert len(b._db.execute(q).fetchall()) == 1
