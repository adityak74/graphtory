import asyncio
import json

import pytest

from graphtory import mcp_server
from graphtory.mcp_server import build_server


def call(server, name, args):
    res = asyncio.run(server.call_tool(name, args))
    sc = res.structured_content
    if sc is None:  # bare dict returns come back as JSON text only
        return json.loads(res.content[0].text)
    return sc.get("result", sc)


class Req:
    def __init__(self, token="", run="", headers=None):
        self.query_params = {k: v for k, v in (("token", token), ("run", run)) if v}
        self.headers = headers or {}


@pytest.fixture
def as_run(monkeypatch):
    def use(req):
        monkeypatch.setattr(mcp_server, "_request", lambda ctx: req)
    return use


@pytest.fixture
def server(tmp_path, as_run):
    srv = build_server(str(tmp_path / "s.db"), str(tmp_path / "notes"))
    secret = str(tmp_path / "mcp_secret")
    as_run(Req(mcp_server.run_token(secret, "r", create=True), "r"))  # a caller scoped to run "r"
    srv.tokens = lambda run: mcp_server.run_token(secret, run)
    return srv


def test_fact_and_finding_in_run_state(server):
    call(server, "add_fact", {"run_id": "r", "text": "sky", "source_node": "n1"})
    call(server, "add_finding", {"run_id": "r", "node_id": "n1", "severity": "high", "text": "bad"})
    st = call(server, "get_run_state", {"run_id": "r"})
    assert st["facts"][0]["text"] == "sky"
    assert st["findings"][0]["severity"] == "high"
    assert st["nodes"] == {}


def test_notes_private_and_literal_search(server):
    call(server, "note_write", {"agent": "a", "text": "100% sure_thing"})
    assert call(server, "note_search", {"agent": "b", "query": "sure"}) == []
    assert call(server, "note_search", {"agent": "a", "query": "100%"}) == ["100% sure_thing"]
    assert call(server, "note_search", {"agent": "a", "query": "SURE_"}) == ["100% sure_thing"]
    assert call(server, "note_search", {"agent": "a", "query": "%"}) == ["100% sure_thing"]
    assert call(server, "note_search", {"agent": "a", "query": "_"}) == ["100% sure_thing"]
    assert call(server, "note_search", {"agent": "a", "query": "x_y"}) == []


def test_other_runs_token_and_missing_token_are_refused(server, as_run):
    other = server.tokens("other")
    as_run(Req(other, "other"))
    with pytest.raises(Exception, match="not valid for this run"):
        call(server, "get_run_state", {"run_id": "r"})                      # other's token, r's data
    with pytest.raises(Exception, match="not valid for this run"):
        call(server, "add_fact", {"run_id": "r", "text": "x", "source_node": "n"})
    as_run(Req())
    with pytest.raises(Exception, match="not valid for this run"):
        call(server, "get_run_state", {"run_id": "r"})                      # secret exists, no token
    as_run(Req(headers={"authorization": "Bearer " + server.tokens("r")}, run="r"))
    assert call(server, "get_run_state", {"run_id": "r"})["facts"] == []    # bearer header works too


def test_no_secret_refuses_unless_open(tmp_path, as_run, monkeypatch):
    srv = build_server(str(tmp_path / "s.db"), str(tmp_path / "notes"))
    as_run(Req())
    monkeypatch.delenv("GRAPHTORY_MCP_OPEN", raising=False)
    with pytest.raises(Exception, match="no token and no server secret"):
        call(srv, "get_run_state", {"run_id": "r"})
    monkeypatch.setenv("GRAPHTORY_MCP_OPEN", "1")
    assert call(srv, "get_run_state", {"run_id": "r"})["facts"] == []


def test_notes_are_scoped_to_the_tokens_run(server, as_run):
    call(server, "note_write", {"agent": "a", "text": "mine"})
    as_run(Req(server.tokens("other"), "other"))
    assert call(server, "note_search", {"agent": "a", "query": "mine"}) == []
    as_run(Req(server.tokens("other"), "r"))                                # claiming r with other's token
    with pytest.raises(Exception, match="not valid for this run"):
        call(server, "note_search", {"agent": "a", "query": "mine"})


def test_run_state_truncates_and_pages_by_node(server, tmp_path):
    from graphtory.projection import Projection
    p = Projection(str(tmp_path / "s.db"))
    for i in range(30):
        p.apply({"seq": None, "run_id": "r", "type": "node_finished", "node_id": f"n{i}",
                 "data": {"status": "pass", "output": "x" * 10000}})
    p.close()
    st = call(server, "get_run_state", {"run_id": "r"})
    assert all(len(v) < 4100 for v in st["outputs"].values())
    assert sum(len(v) for v in st["outputs"].values()) <= 64000
    assert st["omitted_nodes"] and "node=" in st["note"]
    full = call(server, "get_run_state", {"run_id": "r", "node": "n3"})
    assert full["outputs"]["n3"] == "x" * 10000


@pytest.mark.parametrize("bad", ["../x", "", "A", "a" * 41, "a/b"])
def test_bad_agent_rejected(server, bad):
    for name, args in (("note_write", {"text": "t"}), ("note_search", {"query": "t"})):
        with pytest.raises(Exception) as e:
            call(server, name, {"agent": bad, **args})
        assert isinstance(e.value.__cause__, ValueError)


def test_run_state_outputs(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHTORY_MCP_OPEN", "1")
    from graphtory.projection import Projection

    db = str(tmp_path / "s.db")
    p = Projection(db)
    p.apply({"seq": 1, "run_id": "r", "type": "node_finished", "node_id": "n1", "data": {"status": "pass", "output": "hello"}})
    p.apply({"seq": 2, "run_id": "r", "type": "node_finished", "node_id": "v", "data": {"status": "pass", "output": [{"a": 1}]}})
    p.close()
    st = call(build_server(db, str(tmp_path / "n")), "get_run_state", {"run_id": "r"})
    assert st["outputs"] == {"n1": "hello", "v": '[{"a": 1}]'}
