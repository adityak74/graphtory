import http.client
import json
import threading

import pytest

from graphtory.projection import Projection
from graphtory.templates.bugfix import bugfix_plan
from graphtory.ui import CLIP, DIST, make_server

PLAN = bugfix_plan("t1", "Fix the bug", "pytest").model_dump_json()


def ev(p, seq, typ, node=None, **data):
    p.apply({"seq": seq, "run_id": "r1", "type": typ, "node_id": node, "data": data})


@pytest.fixture
def board(tmp_path):
    db = str(tmp_path / "s.db")
    p = Projection(db)
    ev(p, 1, "run_started", plan=PLAN, requester="alice")
    ev(p, 2, "node_started", "proposal")
    ev(p, 3, "node_finished", "proposal", status="pass", output="x" * (CLIP + 50))
    ev(p, 4, "node_started", "plan_gate")
    ev(p, 5, "gate_waiting", "plan_gate")
    srv = make_server(db, 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1], p
    srv.shutdown()


def get(port, path, host=None, method="GET"):
    c = http.client.HTTPConnection("127.0.0.1", port)
    c.request(method, path, headers={"Host": host} if host else {})
    r = c.getresponse()
    return r.status, dict(r.getheaders()), r.read()


def test_app_is_served_for_client_routes_with_a_locked_down_csp(board):
    for path in ("/", "/runs/r1?node=review"):
        st, hd, body = get(board[0], path)
        assert st == 200 and b"Graphtory" in body and hd["Content-Type"].startswith("text/html"), path
        csp = hd["Content-Security-Policy"]
        assert "default-src 'self'" in csp and "unsafe-inline" not in csp and "unsafe-eval" not in csp


def test_built_assets_are_served_and_missing_ones_are_404(board):
    js = next(DIST.glob("assets/*.js")).name
    st, hd, _ = get(board[0], f"/assets/{js}")
    assert st == 200 and "javascript" in hd["Content-Type"]
    assert get(board[0], "/assets/nope.js")[0] == 404


def test_runs_list_shows_title_and_derived_status(board):
    port, p = board
    assert json.loads(get(port, "/api/runs")[2]) == [{"run_id": "r1", "title": "Fix the bug", "status": "waiting"}]
    ev(p, 6, "paused", "build", reason="cap")
    assert json.loads(get(port, "/api/runs")[2])[0]["status"] == "paused"
    ev(p, 7, "resumed", "build")
    ev(p, 8, "run_finished", status="pass")
    assert json.loads(get(port, "/api/runs")[2])[0]["status"] == "pass"


def test_run_view_has_plan_states_clipped_outputs_and_a_lean_timeline(board):
    v = json.loads(get(board[0], "/api/runs/r1")[2])
    assert {n["id"] for n in v["plan"]["nodes"]} >= {"proposal", "verify"}
    assert v["states"]["proposal"] == "pass" and v["states"]["plan_gate"] == "waiting"
    assert len(v["outputs"]["proposal"]) < CLIP + 50 and "more characters" in v["outputs"]["proposal"]
    assert [e["type"] for e in v["events"]][:2] == ["run_started", "node_started"]
    assert all("output" not in e["data"] and "plan" not in e["data"] for e in v["events"])


def test_unknown_and_malformed_ids_are_404(board):
    for path in ("/api/runs/nope", "/api/runs/..%2f..%2fetc", "/api/runs/a/b", "/api/etc/passwd"):
        assert get(board[0], path)[0] == 404, path


def test_foreign_host_header_is_refused(board):
    assert get(board[0], "/api/runs", host="evil.example")[0] == 403
    assert get(board[0], "/api/runs", host="localhost:7802")[0] == 200


def test_it_is_read_only(board):
    for m in ("POST", "PUT", "DELETE"):
        assert get(board[0], "/api/runs/r1", method=m)[0] == 501, m


def test_static_path_cannot_escape_the_build_dir(board):
    for path in ("/../../../etc/passwd", "/..%2f..%2fetc/passwd", "/%2e%2e/%2e%2e/pyproject.toml", "/assets/../../ui.py"):
        st, _, body = get(board[0], path)
        assert b"root:" not in body and b"[project]" not in body and b"make_server" not in body, path
