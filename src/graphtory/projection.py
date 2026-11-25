import json
import os
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS events(run_id TEXT, seq INTEGER, type TEXT, node_id TEXT, data TEXT, PRIMARY KEY(run_id, seq));
CREATE TABLE IF NOT EXISTS nodes(run_id TEXT, node_id TEXT, state TEXT, PRIMARY KEY(run_id, node_id));
CREATE TABLE IF NOT EXISTS facts(run_id TEXT, text TEXT, source_node TEXT);
CREATE TABLE IF NOT EXISTS findings(run_id TEXT, node_id TEXT, severity TEXT, text TEXT);
CREATE TABLE IF NOT EXISTS handoffs(run_id TEXT, node_id TEXT, data TEXT);
CREATE TABLE IF NOT EXISTS llm_cache(key TEXT PRIMARY KEY, value TEXT);
"""
DERIVED = ("events", "nodes", "facts", "findings", "handoffs")


class Projection:
    def __init__(self, path: str):
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        self._db = sqlite3.connect(path, timeout=5, isolation_level=None)
        self._db.execute("PRAGMA busy_timeout=5000")
        self._db.executescript(SCHEMA)

    def close(self) -> None:
        self._db.close()

    def _set_state(self, run_id, node_id, state):
        self._db.execute(
            "INSERT INTO nodes VALUES(?,?,?) ON CONFLICT(run_id,node_id) DO UPDATE SET state=excluded.state",
            (run_id, node_id, state),
        )

    def apply(self, event: dict) -> None:
        run_id, typ, data = event["run_id"], event["type"], event.get("data") or {}
        node_id, seq = event.get("node_id"), event.get("seq")
        self._db.execute("BEGIN IMMEDIATE")
        try:
            if seq is None:
                (m,) = self._db.execute("SELECT COALESCE(MIN(seq),0) FROM events WHERE run_id=?", (run_id,)).fetchone()
                seq = min(m, 0) - 1
            cur = self._db.execute(
                "INSERT OR IGNORE INTO events VALUES(?,?,?,?,?)",
                (run_id, seq, typ, node_id, json.dumps(data)),
            )
            if cur.rowcount:
                self._derive(run_id, typ, node_id, data)
            self._db.execute("COMMIT")
        except BaseException:
            self._db.execute("ROLLBACK")
            raise

    def _derive(self, run_id, typ, node_id, data):
        if typ == "node_started":
            self._set_state(run_id, node_id, "running")
        elif typ == "node_finished":
            self._set_state(run_id, node_id, data["status"])
        elif typ == "gate_waiting":
            self._set_state(run_id, node_id, "waiting")
        elif typ == "gate_decided":
            self._set_state(run_id, node_id, data["decision"])
        elif typ == "node_added":
            self._set_state(run_id, node_id or data["id"], "pending")
        elif typ == "fact":
            self._db.execute("INSERT INTO facts VALUES(?,?,?)", (run_id, data["text"], data.get("source_node")))
        elif typ == "finding":
            self._db.execute(
                "INSERT INTO findings VALUES(?,?,?,?)", (run_id, node_id, data.get("severity"), data["text"])
            )
        elif typ == "handoff":
            self._db.execute("INSERT INTO handoffs VALUES(?,?,?)", (run_id, node_id, json.dumps(data)))

    def rebuild(self, events: list[dict]) -> None:
        for t in DERIVED:
            self._db.execute(f"DROP TABLE IF EXISTS {t}")
        self._db.executescript(SCHEMA)
        for e in events:
            self.apply(e)

    def node_states(self, run_id) -> dict[str, str]:
        rows = self._db.execute("SELECT node_id, state FROM nodes WHERE run_id=?", (run_id,))
        return dict(rows.fetchall())

    def outputs(self, run_id) -> dict[str, str]:
        """node_id -> latest node_finished output text."""
        rows = self._db.execute("SELECT node_id, data FROM events WHERE run_id=? AND type='node_finished' "
                                "ORDER BY seq", (run_id,))
        out = {}
        for nid, data in rows:
            o = json.loads(data).get("output")
            if o is not None:
                out[nid] = o if isinstance(o, str) else json.dumps(o)
        return out

    def _rows(self, sql, run_id, cols):
        return [dict(zip(cols, r)) for r in self._db.execute(sql, (run_id,))]

    def runs(self) -> list[dict]:
        """Every run, oldest first: id, title, and a status derived from its events."""
        out = []
        for rid, data in self._db.execute("SELECT run_id, data FROM events WHERE type='run_started' ORDER BY rowid").fetchall():
            kinds = dict(self._db.execute("SELECT type, MAX(seq) FROM events WHERE run_id=? AND seq>0 GROUP BY type", (rid,)))
            fin = self._db.execute("SELECT data FROM events WHERE run_id=? AND type='run_finished'", (rid,)).fetchone()
            if fin:
                status = json.loads(fin[0])["status"]
            elif kinds.get("paused", 0) > kinds.get("resumed", 0):
                status = "paused"
            else:
                status = "waiting" if "waiting" in self.node_states(rid).values() else "running"
            out.append({"run_id": rid, "title": json.loads(json.loads(data)["plan"])["title"], "status": status})
        return out

    def run_started(self, run_id) -> dict | None:
        r = self._db.execute("SELECT data FROM events WHERE run_id=? AND type='run_started'", (run_id,)).fetchone()
        return json.loads(json.loads(r[0])["plan"]) if r else None

    def events(self, run_id) -> list[dict]:
        rows = self._db.execute("SELECT seq, type, node_id, data FROM events WHERE run_id=? AND seq>0 ORDER BY seq", (run_id,))
        return [{"seq": q, "type": t, "node_id": n, "data": json.loads(d)} for q, t, n, d in rows]

    def facts(self, run_id) -> list[dict]:
        return self._rows("SELECT run_id,text,source_node FROM facts WHERE run_id=? ORDER BY rowid", run_id,
                          ("run_id", "text", "source_node"))

    def findings(self, run_id) -> list[dict]:
        return self._rows("SELECT run_id,node_id,severity,text FROM findings WHERE run_id=? ORDER BY rowid", run_id,
                          ("run_id", "node_id", "severity", "text"))

    def cache_get(self, key: str) -> str | None:
        r = self._db.execute("SELECT value FROM llm_cache WHERE key=?", (key,)).fetchone()
        return r[0] if r else None

    def cache_put(self, key: str, value: str) -> None:
        self._db.execute("INSERT OR REPLACE INTO llm_cache VALUES(?,?)", (key, value))
