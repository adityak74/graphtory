import os
from contextlib import closing
import re
import sqlite3

try:  # mcp 2.x renamed FastMCP to MCPServer
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:
    from mcp.server.fastmcp import FastMCP

from graphtory.projection import Projection

AGENT_RE = re.compile(r"[a-z0-9_-]{1,40}")


def build_server(shared_db: str, notes_dir: str) -> FastMCP:
    mcp = FastMCP("graphtory")

    def proj() -> Projection:  # per-call: sync tools run in worker threads, sqlite conns are thread-bound
        return Projection(shared_db)

    def notes(agent: str) -> sqlite3.Connection:
        if not re.fullmatch(AGENT_RE, agent):  # trust boundary: becomes a filename
            raise ValueError("invalid agent name")
        os.makedirs(notes_dir, exist_ok=True)
        db = sqlite3.connect(os.path.join(notes_dir, f"{agent}.db"))
        db.execute("CREATE TABLE IF NOT EXISTS notes(text TEXT)")
        return db

    @mcp.tool()
    def get_run_state(run_id: str) -> dict:
        with closing(proj()) as p:
            return {"nodes": p.node_states(run_id), "facts": p.facts(run_id), "findings": p.findings(run_id),
                    "outputs": p.outputs(run_id)}

    @mcp.tool()
    def add_fact(run_id: str, text: str, source_node: str) -> str:
        with closing(proj()) as p:
            p.apply({"seq": None, "run_id": run_id, "type": "fact", "node_id": None,
                     "data": {"text": text, "source_node": source_node}})
        return "fact added"

    @mcp.tool()
    def add_finding(run_id: str, node_id: str, severity: str, text: str) -> str:
        with closing(proj()) as p:
            p.apply({"seq": None, "run_id": run_id, "type": "finding", "node_id": node_id,
                     "data": {"severity": severity, "text": text}})
        return "finding added"

    @mcp.tool()
    def note_write(agent: str, text: str) -> str:
        with closing(notes(agent)) as db, db:
            db.execute("INSERT INTO notes VALUES(?)", (text,))
        return "note saved"

    @mcp.tool()
    def note_search(agent: str, query: str) -> list[str]:
        with closing(notes(agent)) as db:
            rows = db.execute("SELECT text FROM notes WHERE instr(lower(text), lower(?)) > 0 ORDER BY rowid", (query,))
            return [r[0] for r in rows]

    return mcp
