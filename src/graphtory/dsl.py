from graphtory.plan import Edge, Node, NodeKind, Plan


class Graph:
    def __init__(self, task_id: str, title: str):
        self.task_id, self.title = task_id, title
        self.nodes: list[Node] = []
        self.edges: list[Edge] = []

    def node(self, id: str, kind: NodeKind, **fields) -> str:
        self.nodes.append(Node(id=id, kind=kind, **fields))
        return id

    def edge(self, src: str, dst: str, when="always", max_loops=None) -> None:
        self.edges.append(Edge(src=src, dst=dst, when=when, max_loops=max_loops))

    def compile(self) -> Plan:
        return Plan(task_id=self.task_id, title=self.title, nodes=self.nodes, edges=self.edges)
