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
