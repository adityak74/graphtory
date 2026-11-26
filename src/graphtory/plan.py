from typing import Literal

from pydantic import BaseModel, field_validator

NodeKind = Literal["proposal", "context", "plan_gate", "build", "review", "adversarial_review", "pr",
                   "team_review", "merge_gate", "merge", "deploy_gate", "deploy", "monitor", "verify", "custom"]

GATE_KINDS = {"plan_gate", "team_review", "merge_gate", "deploy_gate"}


class Signal(BaseModel):
    id: str
    description: str
    command: str
    timeout_s: int = 600


class SkillRef(BaseModel):
    """A skill a node uses: a name from the user's library and the sha256 of the text the plan was approved with."""
    name: str
    sha: str = ""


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
    skills: list[SkillRef] = []
    soul: str = ""  # sha256 of {home}/SOUL.md when the plan was pinned; empty = none

    @field_validator("skills", mode="before")
    @classmethod
    def _names(cls, v):
        return [{"name": x} if isinstance(x, str) else x for x in v]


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
