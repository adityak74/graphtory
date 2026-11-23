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


class ClaudeAdapter:
    capabilities = {"build", "review"}

    async def run(self, node, prompt, workdir, mcp_url) -> AgentResult:
        from claude_agent_sdk import ClaudeAgentOptions, query

        review = node.kind in REVIEW_KINDS
        # ponytail: max_budget_usd not wired yet (Node has no budget field); error_max_budget_usd mapping is inert until it is.
        options = ClaudeAgentOptions(
            cwd=workdir,
            model=node.model,
            permission_mode="acceptEdits",
            setting_sources=[],  # don't inherit host user/project settings
            allowed_tools=["Read", "Write", "Edit", "Glob", "Grep", "Bash", "mcp__graphtory"],
            env={"GRAPHTORY_DB": "", "GRAPHTORY_HOME": ""},
            mcp_servers={"graphtory": {"type": "http", "url": mcp_url}},
        )
        msgs = [m async for m in query(prompt=prompt + (SUFFIX if review else ""), options=options)]
        return to_result(review, msgs)
