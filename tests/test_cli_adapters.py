"""CLI agent adapters (opencode, agy, codex) against fake executables on PATH that record argv/env/stdin/cwd."""
import asyncio
import json
import os
import time

import pytest

from graphtory.adapters.claude import SUFFIX
from graphtory.adapters.cli import AntigravityAdapter, CodexAdapter, OpencodeAdapter
from graphtory.plan import Node

FAKE = """#!/bin/sh
L='{log}'
printf '%s\\0' "$@" > "$L/argv"
env -0 > "$L/env"
pwd -P > "$L/cwd"
cat > "$L/stdin"
prev=
for a in "$@"; do
  [ "$prev" = -o ] && [ -f "$L/last" ] && cp "$L/last" "$a"
  [ "$prev" = --add-dir ] && cp -R "$a" "$L/adddir"
  prev=$a
done
if [ -f "$L/sleep" ]; then sleep 30 & echo $! > "$L/pid"; wait; fi
cat "$L/out" 2>/dev/null
exit $(cat "$L/rc" 2>/dev/null || echo 0)
"""

URL = "http://127.0.0.1:9/mcp?run=r1&token=t"
LOGIN = {"opencode": "OPENCODE_API_KEY", "agy": "GEMINI_API_KEY", "codex": "OPENAI_API_KEY"}
ADAPTERS = {"opencode": OpencodeAdapter, "agy": AntigravityAdapter, "codex": CodexAdapter}


def canned(tool, text, log):
    """Write the fake's reply in the tool's real output format."""
    if tool == "opencode":
        lines = [{"type": "step_start", "part": {}}, {"type": "text", "part": {"text": text}},
                 {"type": "step_finish", "part": {"cost": 0.01}}, {"type": "step_finish", "part": {"cost": 0.02}}]
        out = "\n".join(map(json.dumps, lines))
    elif tool == "agy":
        out = json.dumps({"status": "SUCCESS", "response": text, "usage": {"total_tokens": 5}})
    else:
        out = "codex banner noise\n"
        (log / "last").write_text(text)
    (log / "out").write_text(out)


@pytest.fixture
def fake(tmp_path, monkeypatch):
    bin_, log, wd = tmp_path / "bin", tmp_path / "log", tmp_path / "wd"
    for d in (bin_, log, wd):
        d.mkdir()
    for tool in ADAPTERS:
        (bin_ / tool).write_text(FAKE.format(log=log))
        (bin_ / tool).chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_}:{os.environ['PATH']}")
    monkeypatch.setenv("GRAPHTORY_UNSANDBOXED_OK", "1")
    return log, wd


def run(tool, wd, kind="build", model=None):
    return asyncio.run(ADAPTERS[tool]().run(Node(id="n", kind=kind, model=model), "do it", str(wd), URL))


def argv(log):
    return (log / "argv").read_text().split("\0")[:-1]


@pytest.mark.parametrize("tool", ADAPTERS)
def test_argv_env_cwd(fake, tool, monkeypatch):
    log, wd = fake
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "leak")
    monkeypatch.setenv("GRAPHTORY_DB", "/x/shared.db")
    monkeypatch.setenv(LOGIN[tool], "login-ok")
    canned(tool, "done", log)
    r = run(tool, wd, model="m1")
    assert (r.status, r.output) == ("pass", "done")
    env = dict(kv.split("=", 1) for kv in (log / "env").read_text().split("\0") if kv)
    assert "AWS_SECRET_ACCESS_KEY" not in env and "GRAPHTORY_DB" not in env
    assert env[LOGIN[tool]] == "login-ok" and "PATH" in env
    assert (log / "cwd").read_text().strip() == os.path.realpath(wd)
    a = argv(log)
    if tool == "opencode":
        assert a == ["run", "--standalone", "--auto", "--format", "json", "--model", "m1", "do it"]
        assert json.loads(env["OPENCODE_CONFIG_CONTENT"]) == {"mcp": {"graphtory": {"type": "remote", "url": URL}}}
        assert r.cost_usd == pytest.approx(0.03)
    elif tool == "agy":
        i = a.index("--add-dir")
        assert a[:5] == ["--print", "do it", "--sandbox", "--output-format", "json"] and a[-2:] == ["--model", "m1"]
        s = json.loads(a[a.index("--settings") + 1])
        assert s == {"toolPermission": "request-review", "permissions": {"allow": ["mcp(graphtory_graphtory/*)"]}}
        cfg = json.loads((log / "adddir/.agents/plugins/graphtory/mcp_config.json").read_text())
        assert cfg == {"mcpServers": {"graphtory": {"serverUrl": URL}}}
        assert not os.path.exists(a[i + 1])  # temp dir with the token is gone after the call
    else:
        o = a[a.index("-o") + 1]
        assert a == ["exec", "--sandbox", "workspace-write", "--cd", str(wd), "--skip-git-repo-check", "--ephemeral",
                     "-o", o, "-c", f'mcp_servers.graphtory.url="{URL}"', "--model", "m1", "-"]
        assert (log / "stdin").read_text() == "do it"


@pytest.mark.parametrize("tool", ADAPTERS)
def test_review_verdict(fake, tool):
    log, wd = fake
    for reply, want in [("ok\nVERDICT: PASS", "pass"), ("bad\nVERDICT: FAIL", "fail"), ("looks fine", "fail")]:
        canned(tool, reply, log)
        assert run(tool, wd, kind="review").status == want
    prompt = (log / "stdin").read_text() if tool == "codex" else next(x for x in argv(log) if x.startswith("do it"))
    assert prompt == "do it" + SUFFIX


@pytest.mark.parametrize("tool", ADAPTERS)
def test_nonzero_exit_and_empty_reply_fail(fake, tool):
    log, wd = fake
    canned(tool, "done\nVERDICT: PASS", log)
    (log / "rc").write_text("3")
    assert run(tool, wd).status == "fail"
    (log / "rc").write_text("0")
    canned(tool, "", log)
    assert run(tool, wd).status == "fail"


@pytest.mark.parametrize("tool", ADAPTERS)
def test_timeout_kills_process_group(fake, tool, monkeypatch):
    log, wd = fake
    monkeypatch.setenv("GRAPHTORY_NODE_TIMEOUT_S", "1")
    (log / "sleep").write_text("")
    t = time.monotonic()
    r = run(tool, wd)
    assert r.status == "fail" and "timed out" in r.output and time.monotonic() - t < 10
    pid = int((log / "pid").read_text())
    for _ in range(50):  # the grandchild `sleep 30` was in the killed group
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        pytest.fail("sleep child survived the timeout")


def test_opencode_needs_unsandboxed_ok(fake, monkeypatch):
    log, wd = fake
    canned("opencode", "done", log)
    monkeypatch.delenv("GRAPHTORY_UNSANDBOXED_OK")
    with pytest.raises(RuntimeError, match="GRAPHTORY_UNSANDBOXED_OK"):
        run("opencode", wd)
    assert not (log / "argv").exists()  # never started
    monkeypatch.setenv("GRAPHTORY_UNSANDBOXED_OK", "1")
    assert run("opencode", wd).status == "pass"


def test_opencode_error_event_fails(fake):
    log, wd = fake
    (log / "out").write_text(json.dumps({"type": "text", "part": {"text": "hi"}}) + "\n" +
                             json.dumps({"type": "error", "error": {"name": "ProviderAuthError"}}))
    r = run("opencode", wd)
    assert r.status == "fail" and "ProviderAuthError" in r.output


def test_cli_agent_choices_from_entry_points():
    from graphtory.cli import _parser
    p = _parser()
    for a in ("claude", "opencode", "agy", "codex", "fake"):
        assert p.parse_args(["run", "--repo", ".", "--agent", a]).agent == a
    assert p.parse_args(["plan", "--repo", ".", "--title", "t", "--test-cmd", "c", "--agent", "agy"]).agent == "agy"
    with pytest.raises(SystemExit):
        p.parse_args(["run", "--repo", ".", "--agent", "nope"])
