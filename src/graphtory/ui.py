"""Board over the SQLite projection: `graphtory ui`. Reads only, except one write: approve or reject a waiting gate."""
import asyncio
import json
import os
import mimetypes
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from graphtory.projection import Projection
from graphtory.runner.activities import approvers

DIST = (Path(__file__).parent / "ui_dist").resolve()  # the built React board: `cd ui && npm ci && npm run build`
_RUN = re.compile(r"^/api/runs/([A-Za-z0-9_.-]+)$")
_GATE = re.compile(r"^/api/runs/([A-Za-z0-9_.-]+)/gates/([A-Za-z0-9_.-]+)$")
_USER = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_PROOF = re.compile(r"^[0-9a-f]{0,64}$")
CLIP = 4000
DEFAULT_LIMIT, MAX_LIMIT = 200, 1000
MAX_BODY = 4096


def _temporal_signal(run_id: str, name: str, args: list) -> None:
    from temporalio.client import Client

    async def go():
        c = await Client.connect(os.environ.get("TEMPORAL_ADDRESS", "localhost:7233"))
        await c.get_workflow_handle(run_id).signal(name, args=args)
    asyncio.run(go())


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
            "events": events, "status": p.run_status(run_id)}


def make_server(db_path: str, port: int = 7802, signal=_temporal_signal) -> ThreadingHTTPServer:
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json", etag=None):
            self.send_response(code)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            if etag:  # no-cache = revalidate every time, so an unchanged poll is a 304
                self.send_header("ETag", etag)
            self.send_header("Cache-Control", "no-cache" if etag else "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:")
            self.end_headers()
            self.wfile.write(body)

        def _static(self, path):
            f = (DIST / path.lstrip("/")).resolve()
            if not (f.is_relative_to(DIST) and f.is_file()):
                if "." in path.rsplit("/", 1)[-1]:  # a missing asset is a 404; client routes (/runs/x) get the app
                    return self._send(404, b'{"error":"not found"}')
                f = DIST / "index.html"
            if not f.is_file():
                return self._send(503, b'{"error":"board not built: cd ui && npm ci && npm run build"}')
            self._send(200, f.read_bytes(), mimetypes.guess_type(f.name)[0] or "application/octet-stream")

        def _host_ok(self):
            # a browser tab on another site can reach 127.0.0.1 by DNS rebinding; only answer to our own name
            return self.headers.get("Host", "").split(":")[0] in ("127.0.0.1", "localhost")

        def do_POST(self):
            """The board's one write: approve or reject a gate that is waiting. The workflow still checks the proof."""
            if not self._host_ok():
                return self._send(403, b'{"error":"bad host"}')
            m = _GATE.match(urlsplit(self.path).path)
            if not m:
                return self._send(404, b'{"error":"not found"}')
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                self.close_connection = True
                return self._send(413, b'{"error":"too large"}')
            raw = self.rfile.read(n)  # read before any refusal so the client is not reset mid-send
            # CSRF: a cross-site form cannot send JSON, and a cross-site fetch sends a foreign Origin
            if self.headers.get("Origin") != f"http://{self.headers.get('Host')}":
                return self._send(403, b'{"error":"bad origin"}')
            if not self.headers.get("Content-Type", "").startswith("application/json"):
                return self._send(415, b'{"error":"json only"}')
            try:
                body = json.loads(raw)
                decision, user, proof, reason = body["decision"], body["user"], body.get("proof", ""), body.get("reason", "")
                ok = (decision in ("approve", "reject") and isinstance(user, str) and _USER.match(user)
                      and isinstance(proof, str) and _PROOF.match(proof) and isinstance(reason, str) and len(reason) <= 500)
            except (ValueError, KeyError, TypeError):
                ok = False
            if not ok:
                return self._send(400, b'{"error":"bad request"}')
            run_id, node = m.groups()
            p = Projection(db_path)
            try:
                if p.run_started(run_id) is None:
                    return self._send(404, b'{"error":"not found"}')
                if p.node_states(run_id).get(node) != "waiting":
                    return self._send(409, b'{"error":"that gate is not waiting"}')
            finally:
                p.close()
            try:
                signal(run_id, decision, [node, user, proof] if decision == "approve" else [node, user, reason, proof])
            except Exception:
                return self._send(502, b'{"error":"could not reach Temporal"}')
            self._send(202, b'{"sent":true}')  # the outcome (or "gate_ignored") shows up in the event timeline

        def do_GET(self):
            if not self._host_ok():
                return self._send(403, b'{"error":"bad host"}')
            u = urlsplit(self.path)
            path = u.path
            if not path.startswith("/api/"):
                return self._static(path)
            if path == "/api/config":
                return self._send(200, json.dumps({"auth": approvers() is not None}).encode())
            p = Projection(db_path)
            try:
                q = parse_qs(u.query)
                try:
                    limit = min(max(int(q.get("limit", [DEFAULT_LIMIT])[0]), 1), MAX_LIMIT)
                    offset = max(int(q.get("offset", [0])[0]), 0)
                except ValueError:
                    return self._send(400, b'{"error":"bad limit or offset"}')
                etag = f'"{p.change_token()}-{limit}-{offset}"'
                same = self.headers.get("If-None-Match") == etag
                if path == "/api/runs":
                    if same:
                        return self._send(304, b"", etag=etag)
                    return self._send(200, json.dumps(p.runs(limit, offset)).encode(), etag=etag)
                m = _RUN.match(path)
                if m and same and p.run_status(m.group(1)):
                    return self._send(304, b"", etag=etag)
                view = run_view(p, m.group(1)) if m else None
                if view is None:
                    return self._send(404, b'{"error":"not found"}')
                return self._send(200, json.dumps(view).encode(), etag=etag)
            finally:
                p.close()

    class Server(ThreadingHTTPServer):
        request_queue_size = 128  # the default of 5 overflows on a burst of quick connections and the client gets a reset

    return Server(("127.0.0.1", port), H)  # ponytail: localhost only, no auth; it is read-only
