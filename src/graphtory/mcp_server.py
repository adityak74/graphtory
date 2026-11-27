import hashlib
import hmac
import os
from contextlib import closing
import re
import secrets
import sqlite3
from urllib.parse import quote

try:  # mcp 2.x renamed FastMCP to MCPServer
    from mcp.server.mcpserver import Context, MCPServer as FastMCP
    from mcp.server.mcpserver.exceptions import ToolError
except ImportError:
    from mcp.server.fastmcp import Context, FastMCP
    from mcp.server.fastmcp.exceptions import ToolError

from graphtory.projection import Projection

AGENT_RE = re.compile(r"[a-z0-9_-]{1,40}")
RUN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
NODE_CHARS, TOTAL_CHARS = 4000, 64000


def _read_secret(path: str, create: bool = False) -> bytes | None:
    try:
        with open(path, "rb") as f:
            return f.read() or None
    except FileNotFoundError:
        if not create:
            return None
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:  # O_EXCL: two first users race, one wins, the other re-reads the winner's secret
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return _read_secret(path, create)
    with os.fdopen(fd, "wb") as f:
        f.write(secrets.token_hex(32).encode())
    return _read_secret(path)


def run_token(secret_path: str, run_id: str, create: bool = False) -> str | None:
    """Per-run bearer token: HMAC-SHA256(server_secret, run_id)."""
    sec = _read_secret(secret_path, create)
    return hmac.new(sec, run_id.encode(), hashlib.sha256).hexdigest() if sec else None


def scoped_url(url: str, home: str, run_id: str) -> str:
    """The MCP url the agent is given: carries its run and that run's token."""
    tok = run_token(os.path.join(home, "mcp_secret"), run_id, create=True)
    return f"{url}{'&' if '?' in url else '?'}run={quote(run_id)}&token={tok}"


def _request(ctx):
    try:
        return ctx.request_context.request
    except Exception:  # no HTTP request behind this call
        return None


def build_server(shared_db: str, notes_dir: str, secret_path: str | None = None) -> FastMCP:
    mcp = FastMCP("graphtory")
    secret_path = secret_path or os.path.join(os.path.dirname(os.path.abspath(notes_dir)), "mcp_secret")

    def creds(ctx) -> tuple[str, str]:
        req = _request(ctx)
        q = getattr(req, "query_params", None) or {}
        hdr = (getattr(req, "headers", None) or {}).get("authorization", "")
        tok = q.get("token") or (hdr[7:] if hdr.lower().startswith("bearer ") else "")
        return tok, q.get("run", "")

    def authorize(ctx, run_id: str | None = None) -> str:
        """Returns the run the caller is scoped to; refuses a token that is not for run_id."""
        tok, qrun = creds(ctx)
        run = run_id if run_id is not None else qrun
        if _read_secret(secret_path) is None and not tok:
            if os.environ.get("GRAPHTORY_MCP_OPEN") == "1":
                return run or "open"
            raise ToolError("mcp: no token and no server secret (set GRAPHTORY_MCP_OPEN=1 for an unauthenticated server)")
        want = run_token(secret_path, run) if run else None
        if not want or not hmac.compare_digest(tok.encode(), want.encode()):
            raise ToolError("mcp: token is not valid for this run")
        return run

    def proj() -> Projection:  # per-call: sync tools run in worker threads, sqlite conns are thread-bound
        return Projection(shared_db)

    def notes(agent: str, run: str) -> sqlite3.Connection:
        if not re.fullmatch(AGENT_RE, agent) or not re.fullmatch(RUN_RE, run):  # trust boundary: becomes a filename
            raise ValueError("invalid agent or run name")
        os.makedirs(notes_dir, exist_ok=True)
        db = sqlite3.connect(os.path.join(notes_dir, f"{run}--{agent}.db"))
        db.execute("CREATE TABLE IF NOT EXISTS notes(text TEXT)")
        return db

    @mcp.tool()
    def get_run_state(run_id: str, ctx: Context, node: str = "") -> dict:
        """Run state. Each node output is cut to 4000 chars and the total to ~64KB; pass node=<id> for one node's full output."""
        authorize(ctx, run_id)
        with closing(proj()) as p:
            outs = p.outputs(run_id)
            if node:
                return {"outputs": {node: outs.get(node, "")}}
            used, cut, shown, short = 0, [], {}, False
            for k, v in outs.items():
                v = str(v)
                if len(v) > NODE_CHARS:
                    v, short = v[:NODE_CHARS] + f"... [truncated, {len(v)} chars]", True
                if used + len(v) > TOTAL_CHARS:
                    cut.append(k)
                    continue
                shown[k] = v
                used += len(v)
            res = {"nodes": p.node_states(run_id), "facts": p.facts(run_id)[:200], "findings": p.findings(run_id)[:200],
                   "outputs": shown}
            if cut or short:
                res["note"] = "outputs were shortened; call get_run_state(run_id, node=<node id>) for one node's full output"
                res["omitted_nodes"] = cut
            return res

    @mcp.tool()
    def add_fact(run_id: str, text: str, source_node: str, ctx: Context) -> str:
        authorize(ctx, run_id)
        with closing(proj()) as p:
            p.apply({"seq": None, "run_id": run_id, "type": "fact", "node_id": None,
                     "data": {"text": text, "source_node": source_node}})
        return "fact added"

    @mcp.tool()
    def add_finding(run_id: str, node_id: str, severity: str, text: str, ctx: Context) -> str:
        authorize(ctx, run_id)
        with closing(proj()) as p:
            p.apply({"seq": None, "run_id": run_id, "type": "finding", "node_id": node_id,
                     "data": {"severity": severity, "text": text}})
        return "finding added"

    @mcp.tool()
    def note_write(agent: str, text: str, ctx: Context) -> str:
        with closing(notes(agent, authorize(ctx))) as db, db:  # notes belong to the token's run
            db.execute("INSERT INTO notes VALUES(?)", (text,))
        return "note saved"

    @mcp.tool()
    def note_search(agent: str, query: str, ctx: Context) -> list[str]:
        with closing(notes(agent, authorize(ctx))) as db:
            rows = db.execute("SELECT text FROM notes WHERE instr(lower(text), lower(?)) > 0 ORDER BY rowid LIMIT 200", (query,))
            return [r[0] for r in rows]

    return mcp
