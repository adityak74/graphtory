"""Read-only board over the SQLite projection: `graphtory ui`. It cannot change a run."""
import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from graphtory.projection import Projection

PAGE = (Path(__file__).parent / "ui.html").read_bytes()
_RUN = re.compile(r"^/api/runs/([A-Za-z0-9_.-]+)$")
CLIP = 4000


def run_view(p: Projection, run_id: str) -> dict | None:
    plan = p.run_started(run_id)
    if plan is None:
        return None
    clip = lambda t: t if len(t) <= CLIP else t[:CLIP] + f"\n… ({len(t) - CLIP} more characters)"
    events = p.events(run_id)
    for e in events:  # outputs are shown per node, not repeated in the timeline
        e["data"] = {k: v for k, v in e["data"].items() if k not in ("output", "plan")}
    return {"run_id": run_id, "plan": plan, "states": p.node_states(run_id),
            "outputs": {k: clip(v) for k, v in p.outputs(run_id).items()},
            "events": events, "status": next(r["status"] for r in p.runs() if r["run_id"] == run_id)}


def make_server(db_path: str, port: int = 7802) -> ThreadingHTTPServer:
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json"):
            self.send_response(code)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            # a browser tab on another site can reach 127.0.0.1 by DNS rebinding; only answer to our own name
            if self.headers.get("Host", "").split(":")[0] not in ("127.0.0.1", "localhost"):
                return self._send(403, b'{"error":"bad host"}')
            if self.path == "/":
                return self._send(200, PAGE, "text/html")
            p = Projection(db_path)
            try:
                if self.path == "/api/runs":
                    return self._send(200, json.dumps(p.runs()).encode())
                m = _RUN.match(self.path)
                view = run_view(p, m.group(1)) if m else None
                if view is None:
                    return self._send(404, b'{"error":"not found"}')
                return self._send(200, json.dumps(view).encode())
            finally:
                p.close()

    return ThreadingHTTPServer(("127.0.0.1", port), H)  # ponytail: localhost only, no auth; it is read-only
