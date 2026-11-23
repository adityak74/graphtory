import asyncio

import pytest

from graphtory.plan import Node
from graphtory.plugins import CapExceeded, FakeAdapter, load_adapter, parse_verdict


@pytest.fixture(autouse=True)
def _reset():
    FakeAdapter.reset()
    yield
    FakeAdapter.reset()


def test_load_adapter():
    assert isinstance(load_adapter("fake"), FakeAdapter)
    with pytest.raises(KeyError, match="fake"):
        load_adapter("nope")


def run(a, node):
    return asyncio.run(a.run(node, "p", ".", "http://x"))


def test_scripted(monkeypatch):
    monkeypatch.setenv("GRAPHTORY_FAKE_SCRIPT", '{"review":["fail","pass","cap"]}')
    a = FakeAdapter()
    n = Node(id="review", kind="review")
    assert [run(a, n).status for _ in range(2)] == ["fail", "pass"]
    with pytest.raises(CapExceeded):
        run(a, n)
    assert run(a, n).status == "pass"  # exhausted -> default
    assert FakeAdapter.calls["review"] == 4
    assert run(a, Node(id="other", kind="review")).output == "fake:other"


def test_parse_verdict():
    assert parse_verdict("...\nVERDICT: FAIL") == "fail"
    assert parse_verdict("x\nverdict: pass\n") == "pass"
    assert parse_verdict("no verdict") == "fail"


def test_claude_imports():
    from graphtory.adapters.claude import ClaudeAdapter

    assert ClaudeAdapter.capabilities


def _msgs(text="hi", error=None, **res):
    from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock

    kw = dict(subtype="success", duration_ms=0, duration_api_ms=0, is_error=False, num_turns=1, session_id="s")
    kw.update(res)
    return [AssistantMessage(content=[TextBlock(text=text)], model="m", error=error), ResultMessage(**kw)]


def test_to_result():
    from graphtory.adapters.claude import to_result

    assert to_result(False, _msgs()).status == "pass"
    assert to_result(True, _msgs("x\nVERDICT: FAIL")).status == "fail"
    assert to_result(False, _msgs("", is_error=True, subtype="error_during_execution")).status == "fail"
    assert to_result(False, _msgs()[:1]).status == "fail"  # no ResultMessage
    with pytest.raises(CapExceeded, match="billing_error"):
        to_result(False, _msgs(error="billing_error"))
    with pytest.raises(CapExceeded, match="http 429"):
        to_result(False, _msgs(is_error=True, api_error_status=429))


def test_claude_options(monkeypatch):
    import asyncio

    import claude_agent_sdk

    import graphtory.adapters.claude as C
    from graphtory.plan import Node

    seen = {}

    async def fake_query(prompt, options):
        seen["opts"], seen["prompt"] = options, prompt
        for m in _msgs():
            yield m

    monkeypatch.setattr(claude_agent_sdk, "query", fake_query)
    asyncio.run(C.ClaudeAdapter().run(Node(id="b", kind="build"), "go", "/wd", "http://m/mcp"))
    o = seen["opts"]
    assert o.permission_mode == "acceptEdits" and o.setting_sources == []
    assert o.allowed_tools == ["Read", "Write", "Edit", "Glob", "Grep", "Bash", "mcp__graphtory"]
    assert o.env == {"GRAPHTORY_DB": "", "GRAPHTORY_HOME": ""} and o.cwd == "/wd"
