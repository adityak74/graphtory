import asyncio
import json

import pytest

from graphtory.mcp_server import build_server


def call(server, name, args):
    res = asyncio.run(server.call_tool(name, args))
    sc = res.structured_content
    if sc is None:  # bare dict returns come back as JSON text only
        return json.loads(res.content[0].text)
    return sc.get("result", sc)


@pytest.fixture
def server(tmp_path):
    return build_server(str(tmp_path / "s.db"), str(tmp_path / "notes"))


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


@pytest.mark.parametrize("bad", ["../x", "", "A", "a" * 41, "a/b"])
def test_bad_agent_rejected(server, bad):
    for name, args in (("note_write", {"text": "t"}), ("note_search", {"query": "t"})):
        with pytest.raises(Exception) as e:
            call(server, name, {"agent": bad, **args})
        assert isinstance(e.value.__cause__, ValueError)


def test_run_state_outputs(tmp_path):
    from graphtory.projection import Projection

    db = str(tmp_path / "s.db")
    p = Projection(db)
    p.apply({"seq": 1, "run_id": "r", "type": "node_finished", "node_id": "n1", "data": {"status": "pass", "output": "hello"}})
    p.apply({"seq": 2, "run_id": "r", "type": "node_finished", "node_id": "v", "data": {"status": "pass", "output": [{"a": 1}]}})
    p.close()
    st = call(build_server(db, str(tmp_path / "n")), "get_run_state", {"run_id": "r"})
    assert st["outputs"] == {"n1": "hello", "v": '[{"a": 1}]'}
