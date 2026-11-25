import http.client
import json
import threading

import pytest

from graphtory.projection import Projection
from graphtory.templates.bugfix import bugfix_plan
from graphtory.ui import CLIP, DIST, make_server

SENT, FAIL = [], []


def _signal(run_id, name, args):
    if FAIL:
        raise OSError("temporal down")
    SENT.append((run_id, name, args))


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
    SENT.clear()
    srv = make_server(db, 0, signal=_signal)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1], p
    srv.shutdown()


def get(port, path, host=None, method="GET", body=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port)
    h = {"Host": host} if host else {}
    c.request(method, path, body=body, headers={**h, **(headers or {})})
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


def post(port, body, path="/api/runs/r1/gates/plan_gate", origin="same", ctype="application/json", host=None):
    host = host or f"127.0.0.1:{port}"
    h = {"Host": host, "Content-Type": ctype}
    if origin:
        h["Origin"] = f"http://{host}" if origin == "same" else origin
    return get(port, path, host=host, method="POST", body=body if isinstance(body, bytes) else json.dumps(body), headers=h)


OK = {"decision": "approve", "user": "bob", "proof": "ab" * 32}


def test_other_methods_are_not_implemented(board):
    for m in ("PUT", "DELETE", "PATCH"):
        assert get(board[0], "/api/runs/r1", method=m)[0] == 501, m


def test_approve_signals_the_waiting_gate_with_the_proof(board):
    assert post(board[0], OK)[0] == 202
    assert SENT == [("r1", "approve", ["plan_gate", "bob", "ab" * 32])]


def test_reject_carries_the_reason(board):
    assert post(board[0], {"decision": "reject", "user": "bob", "reason": "needs a test"})[0] == 202
    assert SENT == [("r1", "reject", ["plan_gate", "bob", "needs a test", ""])]


def test_post_refuses_foreign_host_origin_and_form_posts(board):
    port = board[0]
    assert post(port, OK, host="evil.example")[0] == 403
    assert post(port, OK, origin="http://evil.example")[0] == 403
    assert post(port, OK, origin=None)[0] == 403
    assert post(port, "decision=approve&user=bob".encode(), ctype="application/x-www-form-urlencoded")[0] == 415
    assert SENT == []


def test_post_only_acts_on_a_waiting_gate_of_a_known_run(board):
    port = board[0]
    assert post(port, OK, path="/api/runs/r1/gates/proposal")[0] == 409  # already passed
    assert post(port, OK, path="/api/runs/r1/gates/nope")[0] == 409
    assert post(port, OK, path="/api/runs/nope/gates/plan_gate")[0] == 404
    assert post(port, OK, path="/api/runs/r1/other")[0] == 404
    assert SENT == []


def test_post_validates_the_body(board):
    port = board[0]
    for bad in ({"decision": "merge", "user": "bob"}, {"decision": "approve"}, {"decision": "approve", "user": "b b"},
                {"decision": "approve", "user": "bob", "proof": "xyz"}, {"decision": "reject", "user": "bob", "reason": "x" * 501},
                [1, 2], b"not json"):
        assert post(port, bad)[0] == 400, bad
    assert post(port, b"x" * 5000)[0] == 413
    assert SENT == []


def test_a_temporal_outage_is_a_502_not_a_hang(board):
    FAIL.append(1)
    try:
        assert post(board[0], OK)[0] == 502
    finally:
        FAIL.clear()


def test_config_says_whether_gate_authentication_is_on(board, monkeypatch, tmp_path):
    monkeypatch.setenv("GRAPHTORY_HOME", str(tmp_path))
    assert json.loads(get(board[0], "/api/config")[2]) == {"auth": False}
    (tmp_path / "approvers.json").write_text('{"bob": "t"}')
    assert json.loads(get(board[0], "/api/config")[2]) == {"auth": True}
