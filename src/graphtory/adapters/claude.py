import os
import re

from graphtory.plugins import AgentResult, CapExceeded, parse_verdict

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
            if m.error in ("billing_error", "rate_limit"):
                raise CapExceeded(m.error)
            texts += [b.text for b in m.content if isinstance(b, TextBlock)]
        elif isinstance(m, ResultMessage):
            final = m
            if m.subtype == "error_max_budget_usd":
                raise CapExceeded(m.subtype)
            if m.api_error_status == 429:
                raise CapExceeded(f"http {m.api_error_status}")
    out = "\n".join(texts)
    if final is None:
        return AgentResult("fail", out or "no result message from SDK")
    if final.is_error:
        return AgentResult("fail", out or "; ".join(final.errors or []) or final.result or final.subtype)
    return AgentResult(parse_verdict(out) if review else "pass", out)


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


_SECRET = re.compile(r"TOKEN|KEY|SECRET|PASSW|CREDENTIAL", re.I)
_LOGIN = re.compile(r"^(ANTHROPIC_|CLAUDE_CODE_)")  # the agent process itself logs in with these


def _env() -> dict:
    """The SDK merges this over the host environment, so a secret is hidden by overriding it with ''."""
    hidden = {k: "" for k in os.environ if _SECRET.search(k) and not _LOGIN.match(k)}
    # the login variables stay for the agent process; this flag strips them from the shell commands it runs
    return {**hidden, "GRAPHTORY_DB": "", "GRAPHTORY_HOME": "", "CLAUDE_CODE_SUBPROCESS_ENV_SCRUB": "1"}


def build_options(node, workdir, mcp_url):
    from claude_agent_sdk import ClaudeAgentOptions, HookMatcher

    # The SDK sandbox confines Bash (writes to the worktree, no host reads, no network); it does not cover the
    # file tools, so a PreToolUse hook denies those outside the worktree. Seatbelt-tested on macOS only.
    return ClaudeAgentOptions(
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
        # ponytail: max_budget_usd not wired yet (Node has no budget field); error_max_budget_usd mapping is inert until it is.
        options = build_options(node, workdir, mcp_url)
        msgs = [m async for m in query(prompt=prompt + (SUFFIX if review else ""), options=options)]
        return to_result(review, msgs)
