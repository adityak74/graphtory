"""Agents that are command-line programs: opencode, Antigravity (`agy`) and Codex.

Each runs in the run's worktree with a small environment allowlist and the sandbox its own tool offers.
Codex and agy ship an OS sandbox and we turn it on. opencode has none, so it refuses to run until
GRAPHTORY_UNSANDBOXED_OK=1 says you know that. A non-zero exit, a timeout or no output fails the node;
review nodes must end with VERDICT: PASS/FAIL like the Claude adapter, and a missing verdict fails closed.
"""
import asyncio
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
        os.killpg(p.pid, signal.SIGKILL)
        await p.wait()
        return -1, "timed out (GRAPHTORY_NODE_TIMEOUT_S)"
    return p.returncode, out.decode(errors="replace")


class _CliAdapter:
    capabilities = {"build", "review"}
    sandboxed = True

    def _argv(self, node, prompt, workdir, mcp_url) -> tuple[list[str], str | None, dict]:
        raise NotImplementedError

    def _parse(self, rc: int, out: str, outfile: str | None) -> tuple[str, float]:
        """(final text, cost_usd). Raise ValueError with the reason when the call did not succeed."""
        raise NotImplementedError

    async def run(self, node, prompt, workdir, mcp_url) -> AgentResult:
        if not self.sandboxed and os.environ.get("GRAPHTORY_UNSANDBOXED_OK") != "1":
            raise RuntimeError(f"{type(self).__name__} has no OS sandbox: the agent can read and write anywhere you can. "
                               "Set GRAPHTORY_UNSANDBOXED_OK=1 to run it anyway.")
        review = node.kind in REVIEW_KINDS
        with tempfile.TemporaryDirectory() as tmp:
            argv, stdin, env = self._argv(node, prompt + (SUFFIX if review else ""), workdir, mcp_url)
            outfile = os.path.join(tmp, "last.txt")
            rc, out = await _exec([a.replace("{OUT}", outfile) for a in argv], workdir, env, stdin)
            try:
                text, cost = self._parse(rc, out, outfile)
            except ValueError as e:
                return AgentResult("fail", str(e))
        return AgentResult(parse_verdict(text) if review else "pass", text, cost)


class OpencodeAdapter(_CliAdapter):
    sandboxed = False

    def _argv(self, node, prompt, workdir, mcp_url):
        argv = ["opencode", "run", "--auto", "--format", "json"] + (["--model", node.model] if node.model else []) + [prompt]
        cfg = json.dumps({"mcp": {"graphtory": {"type": "remote", "url": mcp_url}}})
        return argv, None, _env(r"OPENCODE_.*|OPENAI_.*|ANTHROPIC_.*|OLLAMA_.*|XDG_.*", {"OPENCODE_CONFIG_CONTENT": cfg})

    def _parse(self, rc, out, outfile):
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
        if rc or not texts:
            raise ValueError(f"opencode exited {rc} with no reply: {out[-500:]}")
        return "\n".join(texts), cost


class AntigravityAdapter(_CliAdapter):
    """Google Antigravity's `agy` in print mode with its terminal sandbox on."""

    def _argv(self, node, prompt, workdir, mcp_url):
        settings = json.dumps({"mcpServers": {"graphtory": {"httpUrl": mcp_url}}})
        argv = ["agy", "--print", prompt, "--sandbox", "--output-format", "json", "--settings", settings]
        if node.model:
            argv += ["--model", node.model]
        return argv, None, _env(r"GEMINI_.*|GOOGLE_.*|AGY_.*|ANTIGRAVITY_.*|XDG_.*")

    def _parse(self, rc, out, outfile):
        try:
            j = json.loads(out[out.index("{"):])
        except ValueError:
            raise ValueError(f"agy exited {rc} without JSON: {out[-500:]}")
        if rc or j.get("status") != "SUCCESS" or not (j.get("response") or "").strip():
            raise ValueError(f"agy {j.get('status')}: {(j.get('response') or out)[-500:]}")
        return j["response"], 0.0  # agy reports tokens, not dollars


class CodexAdapter(_CliAdapter):
    """OpenAI Codex `exec` with its workspace-write sandbox (writes only in the worktree, no network)."""

    def _argv(self, node, prompt, workdir, mcp_url):
        argv = ["codex", "exec", "--sandbox", "workspace-write", "--cd", workdir, "--skip-git-repo-check", "--ephemeral",
                "-o", "{OUT}", "-c", f'mcp_servers.graphtory.url="{mcp_url}"'] + (["--model", node.model] if node.model else []) + ["-"]
        return argv, prompt, _env(r"CODEX_.*|OPENAI_.*")

    def _parse(self, rc, out, outfile):
        text = open(outfile).read().strip() if os.path.exists(outfile) else ""
        if rc or not text:
            raise ValueError(f"codex exited {rc} with no reply: {out[-500:]}")
        return text, 0.0
