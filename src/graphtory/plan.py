from typing import Literal

from pydantic import BaseModel

NodeKind = Literal["proposal", "context", "plan_gate", "build", "review", "adversarial_review", "pr",
                   "team_review", "merge_gate", "merge", "deploy_gate", "deploy", "monitor", "verify", "custom"]

GATE_KINDS = {"plan_gate", "team_review", "merge_gate", "deploy_gate"}


class Signal(BaseModel):
    id: str
    description: str
    command: str
    timeout_s: int = 600


class Node(BaseModel):
    id: str
    kind: NodeKind
    prompt: str = ""
    agent: str = "fake"
    model: str | None = None
    provider: str | None = None
    judge: bool = False
    locked: bool = False
    signals: list[Signal] = []


class Edge(BaseModel):
    src: str
    dst: str
    when: Literal["always", "pass", "fail", "approved", "rejected"] = "always"
    max_loops: int | None = None


class Plan(BaseModel):
    v: Literal[1] = 1
    task_id: str
    title: str
    nodes: list[Node]
    edges: list[Edge]

    def node(self, id: str) -> Node:
        for n in self.nodes:
            if n.id == id:
                return n
        raise KeyError(id)

    def out_edges(self, id: str) -> list[Edge]:
        return [e for e in self.edges if e.src == id]
