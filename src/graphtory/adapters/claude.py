import asyncio
import os
import re
import sys

from graphtory.plugins import AgentResult, CapExceeded, RateLimited, node_timeout, parse_verdict

REVIEW_KINDS = {"review", "adversarial_review"}
SUFFIX = "\n\nEnd your reply with a final line exactly `VERDICT: PASS` or `VERDICT: FAIL`."


def to_result(review: bool, messages) -> AgentResult:
    """Map SDK messages to an AgentResult; raise CapExceeded on cap conditions."""
    from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock

    texts: list[str] = []
    final = None
    for m in messages:
        if isinstance(m, AssistantMessage):
            # Cap mapping. rate_limit / 429 may be transient; they fail safe by pausing.
            if m.error == "rate_limit":
                raise RateLimited(m.error)
            if m.error == "billing_error":
                raise CapExceeded(m.error)
            texts += [b.text for b in m.content if isinstance(b, TextBlock)]
        elif isinstance(m, ResultMessage):
            final = m
            if m.subtype == "error_max_budget_usd":
                raise CapExceeded(f"node budget exceeded ({m.subtype}, ${m.total_cost_usd or 0:.2f} spent)")
            if m.api_error_status == 429:
                raise RateLimited(f"http {m.api_error_status}")
    out = "\n".join(texts)
    # oMLX reports a memory abort as ordinary reply text with no error flag; it would otherwise count as a pass
    if texts and texts[-1].lstrip().startswith("[Error: Request aborted"):
        raise RateLimited(texts[-1].strip()[:200])
    if final is None:
        return AgentResult("fail", out or "no result message from SDK")
    cost = final.total_cost_usd or 0.0
    if final.is_error:
        # a reply cut off by the output-token cap says nothing about the code; retry the same node, don't fail the run
        if "output token maximum" in (final.result or "") + out:
            raise RateLimited("model reply exceeded the output token cap (CLAUDE_CODE_MAX_OUTPUT_TOKENS)")
        return AgentResult("fail", out or "; ".join(final.errors or []) or final.result or final.subtype, cost)
    return AgentResult(parse_verdict(out) if review else "pass", out, cost)


def outside(workdir: str, tool_input: dict) -> str | None:
    """The first path in a file-tool call that resolves outside the worktree, else None."""
    root = os.path.realpath(workdir)
    cands = [tool_input.get(k) for k in ("file_path", "path", "notebook_path") if tool_input.get(k)]
    pat = tool_input.get("pattern")  # Glob patterns can be absolute or climb out
    if isinstance(pat, str) and (pat.startswith(("/", "~")) or ".." in pat.split("/")):
        cands.append(pat)
    for c in cands:
        p = os.path.realpath(os.path.join(root, os.path.expanduser(c)))
        if p != root and not p.startswith(root + os.sep):
            return c
    return None


def _guard(workdir: str):
    async def hook(input_data, tool_use_id, context):
        bad = outside(workdir, input_data.get("tool_input") or {})
        if bad is None:
            return {}
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                       "permissionDecisionReason": f"{bad} is outside the run's worktree"}}
    return hook


# The agent process gets only these (plus GRAPHTORY_AGENT_ENV_ALLOW); everything else on the host is blanked.
_ALLOW = re.compile(r"^(PATH|HOME|LANG|LC_.*|TERM|TMPDIR|ANTHROPIC_.*|CLAUDE_CODE_.*)$")


def _env() -> dict:
    """The SDK merges this over the host environment, so a variable is hidden by overriding it with ''."""
    extra = {n.strip() for n in os.environ.get("GRAPHTORY_AGENT_ENV_ALLOW", "").split(",") if n.strip()}
    hidden = {k: "" for k in os.environ if not _ALLOW.match(k) and k not in extra}
    # the login variables stay for the agent process; this flag strips them from the shell commands it runs
    return {**hidden, "GRAPHTORY_DB": "", "GRAPHTORY_HOME": "", "CLAUDE_CODE_SUBPROCESS_ENV_SCRUB": "1"}


def _require_tested_platform() -> None:
    if sys.platform != "darwin" and os.environ.get("GRAPHTORY_SANDBOX_UNTESTED_OK") != "1":
        raise RuntimeError(f"the Claude adapter's sandbox has only been verified on macOS (Seatbelt); this is {sys.platform}. "
                           "Set GRAPHTORY_SANDBOX_UNTESTED_OK=1 to run without that assurance.")


def build_options(node, workdir, mcp_url):
    from claude_agent_sdk import ClaudeAgentOptions, HookMatcher

    _require_tested_platform()
    # The SDK sandbox confines Bash (writes to the worktree, no reads under $HOME, no network; other host paths stay readable); it does not cover the
    # file tools, so a PreToolUse hook denies those outside the worktree. Seatbelt-tested on macOS only.
    # env-only on purpose: a plan (and so the planner) cannot raise the per-node dollar cap
    budget = float(os.environ.get("GRAPHTORY_NODE_BUDGET_USD") or 0) or None
    return ClaudeAgentOptions(
        max_budget_usd=budget,
        cwd=workdir,
        model=node.model,
        permission_mode="acceptEdits",
        setting_sources=[],  # don't inherit host user/project settings
        allowed_tools=["Read", "Write", "Edit", "Glob", "Grep", "Bash", "mcp__graphtory"],
        env=_env(),
        mcp_servers={"graphtory": {"type": "http", "url": mcp_url}},
        sandbox={"enabled": True, "allowUnsandboxedCommands": False, "autoAllowBashIfSandboxed": True,
                 "filesystem": {"denyRead": [os.path.expanduser("~")], "allowRead": [workdir]}},
        hooks={"PreToolUse": [HookMatcher(matcher="Read|Write|Edit|Glob|Grep|NotebookEdit", hooks=[_guard(workdir)])]},
    )


class ClaudeAdapter:
    capabilities = {"build", "review"}

    async def run(self, node, prompt, workdir, mcp_url) -> AgentResult:
        from claude_agent_sdk import query

        review = node.kind in REVIEW_KINDS
        options = build_options(node, workdir, mcp_url)
        async def collect():
            return [m async for m in query(prompt=prompt + (SUFFIX if review else ""), options=options)]

        limit = node_timeout()  # same knob as the CLI adapters
        try:
            msgs = await asyncio.wait_for(collect(), limit)
        except asyncio.TimeoutError:
            # a stalled model is not a verdict on the code: RateLimited makes the workflow wait and retry this same node
            raise RateLimited(f"model call timed out after {limit:g}s (GRAPHTORY_NODE_TIMEOUT_S)")
        return to_result(review, msgs)
