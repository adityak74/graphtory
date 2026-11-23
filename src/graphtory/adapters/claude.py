from graphtory.plugins import AgentResult, CapExceeded, parse_verdict

REVIEW_KINDS = {"review", "adversarial_review"}
SUFFIX = "\n\nEnd your reply with a final line exactly `VERDICT: PASS` or `VERDICT: FAIL`."


class ClaudeAdapter:
    capabilities = {"build", "review"}

    async def run(self, node, prompt, workdir, mcp_url) -> AgentResult:
        from claude_agent_sdk import AssistantMessage, ClaudeAgentOptions, ResultMessage, TextBlock, query

        review = node.kind in REVIEW_KINDS
        options = ClaudeAgentOptions(
            cwd=workdir,
            model=node.model,
            mcp_servers={"graphtory": {"type": "http", "url": mcp_url}},
        )
        texts: list[str] = []
        async for m in query(prompt=prompt + (SUFFIX if review else ""), options=options):
            if isinstance(m, AssistantMessage):
                # Cap mapping: billing_error / rate_limit on an assistant message.
                if m.error in ("billing_error", "rate_limit"):
                    raise CapExceeded(m.error)
                texts += [b.text for b in m.content if isinstance(b, TextBlock)]
            elif isinstance(m, ResultMessage):
                # Cap mapping: error_max_budget_usd subtype, or HTTP 429 on the final call.
                if m.subtype == "error_max_budget_usd" or m.api_error_status == 429:
                    raise CapExceeded(m.subtype)
        out = "\n".join(texts)
        return AgentResult(parse_verdict(out) if review else "pass", out)
