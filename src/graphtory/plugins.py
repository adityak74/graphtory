import json
import os
import re
from dataclasses import dataclass
from importlib.metadata import entry_points
from typing import Literal, Protocol

from graphtory.plan import Node


@dataclass
class AgentResult:
    status: Literal["pass", "fail", "approved", "rejected"]
    output: str
    cost_usd: float = 0.0  # what the SDK reported for this call; 0 when unknown


# One agent call may not outlast this. The workflow's activity limit sits above it, so the adapter's timer always
# fires first and stops its own agent; the other way round Temporal starts a retry beside a still-running agent.
NODE_TIMEOUT_MAX_S = 4 * 3600


def node_timeout() -> float:
    return min(float(os.environ.get("GRAPHTORY_NODE_TIMEOUT_S") or 1800), NODE_TIMEOUT_MAX_S)


class CapExceeded(Exception):
    """Budget or SDK credit cap hit. A human must resume the run."""
    kind = "cap"


class RateLimited(CapExceeded):
    """429 / rate limit: transient, the workflow waits and retries on its own before pausing for a human."""
    kind = "rate_limit"


class AgentAdapter(Protocol):
    capabilities: set[str]

    async def run(self, node: Node, prompt: str, workdir: str, mcp_url: str) -> AgentResult: ...


_VERDICT = re.compile(r"VERDICT:\s*(PASS|FAIL)", re.I)


def parse_verdict(text: str) -> Literal["pass", "fail"]:
    """Last VERDICT line wins; missing verdict fails closed."""
    found = _VERDICT.findall(text)
    return "pass" if found and found[-1].upper() == "PASS" else "fail"


class FakeAdapter:
    """Deterministic test double scripted via env GRAPHTORY_FAKE_SCRIPT."""

    capabilities = {"build", "review"}
    calls: dict[str, int] = {}

    @classmethod
    def reset(cls) -> None:
        cls.calls.clear()

    async def run(self, node, prompt, workdir, mcp_url) -> AgentResult:
        i = self.calls.get(node.id, 0)
        self.calls[node.id] = i + 1
        script = json.loads(os.environ.get("GRAPHTORY_FAKE_SCRIPT") or "{}").get(node.id, [])
        status = script[i] if i < len(script) else "pass"
        if status == "cap":
            raise CapExceeded(node.id)
        if status == "rate":
            raise RateLimited(node.id)
        return AgentResult(status, f"fake:{node.id}", float(os.environ.get("GRAPHTORY_FAKE_COST") or 0))


def load_adapter(name: str) -> AgentAdapter:
    eps = {e.name: e for e in entry_points(group="graphtory.agents")}
    if name not in eps:
        raise KeyError(f"unknown adapter {name!r}; available: {sorted(eps)}")
    return eps[name].load()()
