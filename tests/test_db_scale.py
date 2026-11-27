import http.client
import json
import sqlite3
import threading
import time

import pytest

from graphtory import projection
from graphtory.projection import Projection
from graphtory.runner import activities
from graphtory.templates.bugfix import bugfix_plan
from graphtory.ui import make_server

PLAN = bugfix_plan("t1", "Fix the bug", "pytest").model_dump_json()


def ev(run, seq, typ, node=None, **data):
    return {"seq": seq, "run_id": run, "type": typ, "node_id": node, "data": data}


def finished_run(p, rid, status="pass"):
    p.apply(ev(rid, 1, "run_started", plan=PLAN, requester="a"))
    p.apply(ev(rid, 2, "node_started", "n1"))
    p.apply(ev(rid, 3, "run_finished", status=status))
    p.apply(ev(rid, -1, "fact", text="f"))
    p.cache_put("k-" + rid, "v", rid)


def test_wal_and_indexes(tmp_path):
    p = Projection(str(tmp_path / "a.db"))
    assert p._db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert p._db.execute("PRAGMA synchronous").fetchone()[0] == 1  # NORMAL
    idx = {r[1] for r in p._db.execute("PRAGMA index_list(events)")}
    assert "events_type" in idx


def test_schema_runs_once_per_db_file(tmp_path, monkeypatch):
    path = str(tmp_path / "a.db")
    Projection(path).close()
    calls = []
    orig = Projection._migrate
    monkeypatch.setattr(Projection, "_migrate", lambda self: (calls.append(1), orig(self)))
    for _ in range(5):
        Projection(path).close()
    assert calls == []
    Projection(str(tmp_path / "b.db")).close()
    assert calls == [1]


def test_concurrent_writers_and_readers(tmp_path):
    path = str(tmp_path / "a.db")
    Projection(path).close()
    errs = []

    def writer(w):
        try:
            p = Projection(path)
            for i in range(200):
                p.apply(ev(f"r{w}", i + 1, "node_started", f"n{i}"))
            p.close()
        except Exception as e:
            errs.append(e)

    def reader():
        try:
            p = Projection(path)
            for _ in range(100):
                p.runs()
                p.change_token()
            p.close()
        except Exception as e:
            errs.append(e)

    ts = [threading.Thread(target=writer, args=(w,)) for w in range(8)] + [threading.Thread(target=reader) for _ in range(3)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert errs == []
    p = Projection(path)
    assert p._db.execute("select count(*) from events").fetchone()[0] == 1600


def test_record_event_retries_when_locked(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHTORY_DB", str(tmp_path / "a.db"))
    real, n = Projection.apply, []

    def flaky(self, e):
        n.append(1)
        if len(n) < 3:
            raise sqlite3.OperationalError("database is locked")
        return real(self, e)

    monkeypatch.setattr(Projection, "apply", flaky)
    monkeypatch.setattr(time, "sleep", lambda s: None)
    activities._record_event(ev("r1", 1, "node_started", "n1"))
    assert len(n) == 3
    assert Projection(str(tmp_path / "a.db")).node_states("r1") == {"n1": "running"}
    monkeypatch.setattr(Projection, "apply", lambda self, e: (_ for _ in ()).throw(sqlite3.OperationalError("disk full")))
    with pytest.raises(sqlite3.OperationalError, match="disk full"):
        activities._record_event(ev("r1", 2, "node_started", "n2"))


def test_summary_matches_event_scan(tmp_path):
    p = Projection(str(tmp_path / "a.db"))
    p.apply(ev("w", 1, "run_started", plan=PLAN))
    p.apply(ev("w", 2, "gate_waiting", "g"))
    p.apply(ev("p", 1, "run_started", plan=PLAN))
    p.apply(ev("p", 2, "paused", "n"))
    p.apply(ev("d", 1, "run_started", plan=PLAN))
    p.apply(ev("d", 2, "run_finished", status="fail"))
    p.apply(ev("x", 1, "run_started", plan=PLAN))
    p.apply(ev("x", 2, "paused", "n"))
    p.apply(ev("x", 3, "resumed", "n"))
    assert p.runs() == [{"run_id": r, "title": "Fix the bug", "status": s}
                        for r, s in [("w", "waiting"), ("p", "paused"), ("d", "fail"), ("x", "running")]]
    assert p.run_status("d") == "fail" and p.run_status("nope") is None
    # old database (no summary table rows): migrated by replaying events on first open
    p._db.execute("DELETE FROM runs_summary")
    projection._READY.clear()
    assert Projection(str(tmp_path / "a.db")).runs() == p.runs()


def test_runs_pagination_takes_newest_page_oldest_first(tmp_path):
    p = Projection(str(tmp_path / "a.db"))
    for i in range(5):
        p.apply(ev(f"r{i}", 1, "run_started", plan=PLAN))
    assert [r["run_id"] for r in p.runs(2)] == ["r3", "r4"]
    assert [r["run_id"] for r in p.runs(2, 2)] == ["r1", "r2"]
    assert len(p.runs()) == 5


def test_board_pagination_and_304(tmp_path):
    db = str(tmp_path / "s.db")
    p = Projection(db)
    for i in range(3):
        p.apply(ev(f"r{i}", 1, "run_started", plan=PLAN))
    srv = make_server(db, 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]

    def get(path, inm=None):
        c = http.client.HTTPConnection("127.0.0.1", port)
        c.request("GET", path, headers={"If-None-Match": inm} if inm else {})
        r = c.getresponse()
        return r.status, dict(r.getheaders()), r.read()

    try:
        st, hd, body = get("/api/runs?limit=2")
        assert st == 200 and [r["run_id"] for r in json.loads(body)] == ["r1", "r2"]
        assert get("/api/runs?limit=2", hd["ETag"])[0] == 304
        assert get("/api/runs/r1", get("/api/runs/r1")[1]["ETag"])[0] == 304
        assert get("/api/runs/nope", '"x"')[0] == 404
        assert get("/api/runs?limit=x")[0] == 400
        assert len(json.loads(get("/api/runs")[2])) == 3
        p.apply(ev("r0", 2, "node_started", "n"))
        assert get("/api/runs?limit=2", hd["ETag"])[0] == 200  # a change breaks the token
    finally:
        srv.shutdown()


def test_prune_keeps_unfinished_and_recent(tmp_path):
    p = Projection(str(tmp_path / "a.db"))
    finished_run(p, "old")
    finished_run(p, "recent")
    p.apply(ev("live", 1, "run_started", plan=PLAN))
    p.apply(ev("live", -1, "fact", text="keep"))
    p.cache_put("k-live", "v", "live")
    p.cache_put("k-legacy", "v")
    day = 86400
    p._db.execute("UPDATE runs_summary SET finished_at=? WHERE run_id='old'", (time.time() - 40 * day,))
    p._db.execute("UPDATE runs_summary SET started_at=? WHERE run_id='live'", (time.time() - 400 * day,))
    assert p.prune(30) == 1
    assert [r["run_id"] for r in p.runs()] == ["recent", "live"]
    assert p.cache_get("k-old") is None and p.cache_get("k-recent") == "v"
    assert p.cache_get("k-live") == "v" and p.cache_get("k-legacy") == "v"
    assert p.facts("old") == [] and len(p.facts("live")) == 1
    assert p._db.execute("select count(*) from events where run_id='old'").fetchone()[0] == 0
    assert p.prune(0) == 1  # "recent" is finished and 0 days old; "live" never goes


def test_rebuild_from_own_events_does_not_drop_source(tmp_path):
    p = Projection(str(tmp_path / "a.db"))
    finished_run(p, "r1")
    p.apply(ev("r1", -2, "finding", "n1", severity="high", text="bug"))
    p.cache_put("c", "v")
    before = p.runs()
    rows = p._db.execute("SELECT run_id, seq, type, node_id, data FROM events ORDER BY rowid").fetchall()
    n = len(rows)
    p.rebuild({"run_id": r, "seq": q, "type": t, "node_id": nd, "data": json.loads(d)} for r, q, t, nd, d in rows)
    assert p._db.execute("select count(*) from events").fetchone()[0] == n
    assert p.runs() == before and p.node_states("r1") == {"n1": "running"}
    assert len(p.facts("r1")) == 1 and len(p.findings("r1")) == 1
    assert p.cache_get("c") == "v"
