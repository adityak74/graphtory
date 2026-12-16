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
    with pytest.raises(CapExceeded, match="memory limit"):  # server abort sent as normal text is not a pass
        to_result(False, _msgs("\n\n[Error: Request aborted: process memory limit exceeded (usage 46.1 GB)]"))
    assert to_result(False, _msgs("the log said [Error: Request aborted] earlier")).status == "pass"
    with pytest.raises(CapExceeded, match="output token cap"):  # a cut-off reply is retried, not a failed build
        to_result(False, _msgs("", is_error=True, result="API Error: Claude's response exceeded the 8000 output token maximum."))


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
    assert o.env["GRAPHTORY_DB"] == "" and o.env["GRAPHTORY_HOME"] == "" and o.cwd == "/wd"
    assert o.sandbox["enabled"] and o.sandbox["allowUnsandboxedCommands"] is False
    assert o.sandbox["filesystem"]["allowRead"] == ["/wd"] and o.hooks["PreToolUse"]


def test_claude_call_that_never_returns_is_a_transient_stall_not_a_code_failure(monkeypatch):
    """A local model can stall for minutes. The call must end (not hold a model slot forever) and must read as
    RateLimited, so the workflow retries the same node on a timer instead of looping the run back to build."""
    import asyncio

    import claude_agent_sdk

    import graphtory.adapters.claude as C
    from graphtory.plan import Node
    from graphtory.plugins import RateLimited

    async def hang(prompt, options):
        await asyncio.sleep(30)
        yield

    monkeypatch.setattr(claude_agent_sdk, "query", hang)
    monkeypatch.setenv("GRAPHTORY_NODE_TIMEOUT_S", "0.2")
    with pytest.raises(RateLimited, match="GRAPHTORY_NODE_TIMEOUT_S"):
        asyncio.run(C.ClaudeAdapter().run(Node(id="b", kind="build"), "go", "/wd", "http://m/mcp"))


def test_file_tools_cannot_leave_the_worktree(tmp_path):
    import os

    from graphtory.adapters.claude import outside

    wt = tmp_path / "wt"
    wt.mkdir()
    (tmp_path / "secret").write_text("x")
    os.symlink(tmp_path / "secret", wt / "link")
    wd = str(wt)
    assert outside(wd, {"file_path": "src/a.py"}) is None and outside(wd, {"path": wd}) is None
    assert outside(wd, {}) is None and outside(wd, {"pattern": "**/*.py"}) is None
    for bad in ({"file_path": "/etc/passwd"}, {"file_path": "../secret"}, {"file_path": "~/.ssh/id_rsa"},
                {"file_path": "link"}, {"path": str(tmp_path)}, {"pattern": "/etc/*"}, {"pattern": "../*"}):
        assert outside(wd, bad), bad


def test_guard_hook_denies_outside_and_allows_inside(tmp_path):
    import asyncio

    from graphtory.adapters.claude import _guard

    hook = _guard(str(tmp_path))
    deny = asyncio.run(hook({"tool_input": {"file_path": "/etc/passwd"}}, "id", None))
    assert deny["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert asyncio.run(hook({"tool_input": {"file_path": "a.py"}}, "id", None)) == {}


def test_agent_env_is_an_allowlist(monkeypatch):
    from graphtory.adapters.claude import build_options
    for k, v in {"GOOGLE_AI_API_KEY": "g", "MY_DB_PASSWORD": "p", "GITHUB_TOKEN": "t", "AWS_ACCESS": "x", "SOME_OTHER": "y",
                 "ANTHROPIC_API_KEY": "a", "CLAUDE_CODE_OAUTH_TOKEN": "o", "PATH": "/bin", "LC_ALL": "C", "EXTRA_OK": "e"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("GRAPHTORY_AGENT_ENV_ALLOW", "EXTRA_OK")
    env = build_options(Node(id="b", kind="build", agent="claude"), "/tmp/w", "http://x").env
    assert all(env[k] == "" for k in ("GOOGLE_AI_API_KEY", "MY_DB_PASSWORD", "GITHUB_TOKEN", "AWS_ACCESS", "SOME_OTHER"))
    assert not {"ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "PATH", "LC_ALL", "EXTRA_OK"} & set(env)  # allowed: left alone
    assert env["CLAUDE_CODE_SUBPROCESS_ENV_SCRUB"] == "1"                          # and its shell subprocesses lose them


def test_adapter_refuses_non_darwin_unless_overridden(monkeypatch):
    from graphtory.adapters.claude import build_options
    node = Node(id="b", kind="build", agent="claude")
    monkeypatch.setattr("sys.platform", "linux")
    monkeypatch.delenv("GRAPHTORY_SANDBOX_UNTESTED_OK", raising=False)
    with pytest.raises(RuntimeError, match="only been verified on macOS"):
        build_options(node, "/tmp/w", "http://x")
    monkeypatch.setenv("GRAPHTORY_SANDBOX_UNTESTED_OK", "1")
    build_options(node, "/tmp/w", "http://x")


def test_bugfix_planning_nodes_are_told_not_to_implement():
    from graphtory.templates.bugfix import READ_ONLY, bugfix_plan

    prompts = {n.id: n.prompt for n in bugfix_plan("a" * 32, "t", "pytest -q").nodes}
    assert READ_ONLY in prompts["proposal"] and READ_ONLY in prompts["context"] and READ_ONLY not in prompts["build"]


def test_node_timeout_stays_below_the_activity_limit(monkeypatch):
    """If Temporal gave up first it would start a retry next to the still-running agent, and fail the run on the third."""
    from graphtory.plugins import NODE_TIMEOUT_MAX_S, node_timeout
    from graphtory.runner.workflow import _AGENT_LIMIT

    monkeypatch.setenv("GRAPHTORY_NODE_TIMEOUT_S", "999999")
    assert node_timeout() == NODE_TIMEOUT_MAX_S < _AGENT_LIMIT.total_seconds()
    monkeypatch.setenv("GRAPHTORY_NODE_TIMEOUT_S", "3600")
    assert node_timeout() == 3600
