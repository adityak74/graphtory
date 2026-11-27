"""Agents that are command-line programs: opencode, Antigravity (`agy`) and Codex.

Each runs in the run's worktree with a small environment allowlist and the sandbox its own tool offers.
Codex and agy ship an OS sandbox and we turn it on. opencode has none, so it refuses to run until
GRAPHTORY_UNSANDBOXED_OK=1 says you know that. A non-zero exit, a timeout or no output fails the node;
review nodes must end with VERDICT: PASS/FAIL like the Claude adapter, and a missing verdict fails closed.
"""
import asyncio
import contextlib
import json
import os
import re
import signal
import tempfile

from graphtory.adapters.claude import REVIEW_KINDS, SUFFIX
from graphtory.plugins import AgentResult, parse_verdict

_BASE = r"PATH|HOME|LANG|LC_.*|TERM|TMPDIR|USER|LOGNAME|SHELL"


def _env(login: str, extra: dict | None = None) -> dict:
    """Host env reduced to the allowlist, the tool's own login variables (`login` is a regex) and GRAPHTORY_AGENT_ENV_ALLOW."""
    allow = re.compile(rf"^({_BASE}|{login})$")
    more = {n.strip() for n in os.environ.get("GRAPHTORY_AGENT_ENV_ALLOW", "").split(",") if n.strip()}
    return {k: v for k, v in os.environ.items() if allow.match(k) or k in more} | (extra or {})


async def _exec(argv: list[str], workdir: str, env: dict, stdin: str | None = None) -> tuple[int, str]:
    p = await asyncio.create_subprocess_exec(
        *argv, cwd=workdir, env=env, start_new_session=True, stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        out, _ = await asyncio.wait_for(p.communicate(stdin.encode() if stdin is not None else None),
                                        float(os.environ.get("GRAPHTORY_NODE_TIMEOUT_S") or 1800))
    except asyncio.TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(p.pid, signal.SIGKILL)
        await p.wait()
        return -1, "timed out (GRAPHTORY_NODE_TIMEOUT_S)"
    return p.returncode, out.decode(errors="replace")


class _CliAdapter:
    capabilities = {"build", "review"}
    sandboxed = True

    def _argv(self, node, prompt, workdir, mcp_url, tmp) -> tuple[list[str], str | None, dict]:
        """(argv, stdin, env). `tmp` is a private scratch dir that lives for this one call."""
        raise NotImplementedError

    def _parse(self, rc: int, out: str, tmp: str) -> tuple[str, float]:
        """(final text, cost_usd). Raise ValueError with the reason when the call did not succeed."""
        raise NotImplementedError

    async def run(self, node, prompt, workdir, mcp_url) -> AgentResult:
        if not self.sandboxed and os.environ.get("GRAPHTORY_UNSANDBOXED_OK") != "1":
            raise RuntimeError(f"{type(self).__name__} has no OS sandbox: the agent can read and write anywhere you can. "
                               "Set GRAPHTORY_UNSANDBOXED_OK=1 to run it anyway.")
        review = node.kind in REVIEW_KINDS
        with tempfile.TemporaryDirectory() as tmp:
            argv, stdin, env = self._argv(node, prompt + (SUFFIX if review else ""), workdir, mcp_url, tmp)
            rc, out = await _exec(argv, workdir, env, stdin)
            try:
                text, cost = self._parse(rc, out, tmp)
            except ValueError as e:
                return AgentResult("fail", str(e))
        return AgentResult(parse_verdict(text) if review else "pass", text, cost)


class OpencodeAdapter(_CliAdapter):
    """`opencode run`. No OS sandbox (opencode has none): --auto approves its tools, which can touch anything you can."""
    sandboxed = False

    def _argv(self, node, prompt, workdir, mcp_url, tmp):
        # --standalone: else `run` hands the turn to opencode's background service, which has the host's full environment
        # and its own config, so our env allowlist and MCP config would never reach the agent
        argv = ["opencode", "run", "--standalone", "--auto", "--format", "json"] + (["--model", node.model] if node.model else []) + [prompt]
        cfg = json.dumps({"mcp": {"graphtory": {"type": "remote", "url": mcp_url}}})
        return argv, None, _env(r"OPENCODE_.*|OPENAI_.*|ANTHROPIC_.*|OLLAMA_.*|XDG_.*", {"OPENCODE_CONFIG_CONTENT": cfg})

    def _parse(self, rc, out, tmp):
        texts, cost = [], 0.0
        for line in out.splitlines():
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            part = ev.get("part") or {}
            if ev.get("type") == "text":
                texts.append(part.get("text", ""))
            elif ev.get("type") == "step_finish":
                cost += part.get("cost") or 0
            elif ev.get("type") == "error":
                raise ValueError(f"opencode error: {json.dumps(ev.get('error'))[:500]}")
        text = "\n".join(texts).strip()
        if rc or not text:
            raise ValueError(f"opencode exited {rc} with no reply: {out[-500:]}")
        return text, cost


class AntigravityAdapter(_CliAdapter):
    """Google Antigravity's `agy` in print mode with its terminal sandbox on.

    toolPermission is pinned to request-review: under a user's `always-proceed` the agent may run a command outside the
    terminal sandbox without asking (seen live: it wrote outside the worktree); under request-review print mode denies
    that and in-worktree shell and git still run. agy's --settings rejects `mcpServers`, so the MCP server goes in a
    workspace plugin (`.agents/plugins/<name>/mcp_config.json`) in a temp dir added with --add-dir, keeping the run's
    token out of the worktree. The agent can write that temp dir too; it holds nothing else. Plugin servers are named
    <plugin>_<server>, and request-review denies MCP calls unless allowed, hence `mcp(graphtory_graphtory/*)`."""

    def _argv(self, node, prompt, workdir, mcp_url, tmp):
        plugin = os.path.join(tmp, ".agents", "plugins", "graphtory")
        os.makedirs(plugin)
        with open(os.path.join(plugin, "plugin.json"), "w") as f:
            json.dump({"name": "graphtory", "description": "graphtory run state"}, f)
        with open(os.path.join(plugin, "mcp_config.json"), "w") as f:
            json.dump({"mcpServers": {"graphtory": {"serverUrl": mcp_url}}}, f)
        argv = ["agy", "--print", prompt, "--sandbox", "--output-format", "json", "--add-dir", tmp,
                "--settings", json.dumps({"toolPermission": "request-review", "permissions": {"allow": ["mcp(graphtory_graphtory/*)"]}})]
        if node.model:
            argv += ["--model", node.model]
        return argv, None, _env(r"GEMINI_.*|GOOGLE_.*|AGY_.*|ANTIGRAVITY_.*|XDG_.*")

    def _parse(self, rc, out, tmp):
        try:
            j = json.loads(out[out.index("{"):])
        except ValueError:
            raise ValueError(f"agy exited {rc} without JSON: {out[-500:]}")
        if rc or j.get("status") != "SUCCESS" or not (j.get("response") or "").strip():
            raise ValueError(f"agy {j.get('status')}: {(j.get('response') or out)[-500:]}")
        return j["response"], 0.0  # agy reports tokens, not dollars


class CodexAdapter(_CliAdapter):
    """OpenAI Codex `exec` with its workspace-write sandbox (writes only in the worktree, no network)."""

    def _argv(self, node, prompt, workdir, mcp_url, tmp):
        argv = ["codex", "exec", "--sandbox", "workspace-write", "--cd", workdir, "--skip-git-repo-check", "--ephemeral",
                "-o", os.path.join(tmp, "last.txt"), "-c", f"mcp_servers.graphtory.url={json.dumps(mcp_url)}"]
        return argv + (["--model", node.model] if node.model else []) + ["-"], prompt, _env(r"CODEX_.*|OPENAI_.*")

    def _parse(self, rc, out, tmp):
        p = os.path.join(tmp, "last.txt")
        text = open(p).read().strip() if os.path.exists(p) else ""
        if rc or not text:
            raise ValueError(f"codex exited {rc} with no reply: {out[-500:]}")
        return text, 0.0
