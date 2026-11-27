import json
import os
import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS events(run_id TEXT, seq INTEGER, type TEXT, node_id TEXT, data TEXT, PRIMARY KEY(run_id, seq));
CREATE TABLE IF NOT EXISTS nodes(run_id TEXT, node_id TEXT, state TEXT, PRIMARY KEY(run_id, node_id));
CREATE TABLE IF NOT EXISTS facts(run_id TEXT, text TEXT, source_node TEXT);
CREATE TABLE IF NOT EXISTS findings(run_id TEXT, node_id TEXT, severity TEXT, text TEXT);
CREATE TABLE IF NOT EXISTS handoffs(run_id TEXT, node_id TEXT, data TEXT);
CREATE TABLE IF NOT EXISTS llm_cache(key TEXT PRIMARY KEY, value TEXT, run_id TEXT);
CREATE TABLE IF NOT EXISTS runs_summary(run_id TEXT PRIMARY KEY, title TEXT, requester TEXT, status TEXT,
  current_node TEXT, last_paused INTEGER DEFAULT 0, last_resumed INTEGER DEFAULT 0, finished_status TEXT,
  started_at REAL, finished_at REAL);
CREATE TABLE IF NOT EXISTS run_cost(run_id TEXT PRIMARY KEY, usd REAL NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS events_type ON events(type);
CREATE INDEX IF NOT EXISTS events_run_type ON events(run_id, type);
CREATE INDEX IF NOT EXISTS facts_run ON facts(run_id);
CREATE INDEX IF NOT EXISTS findings_run ON findings(run_id);
CREATE INDEX IF NOT EXISTS handoffs_run ON handoffs(run_id);
CREATE INDEX IF NOT EXISTS cache_run ON llm_cache(run_id);
"""
# derived from events and safe to clear and refill; `events` is the source and `llm_cache` is neither
DERIVED = ("nodes", "facts", "findings", "handoffs", "runs_summary")
_READY: set = set()  # (path, inode) already set up in this process
_READY_LOCK = threading.Lock()


class Projection:
    def __init__(self, path: str):
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        self._db = sqlite3.connect(path, timeout=5, isolation_level=None, check_same_thread=False)  # used from one thread at a time
        self._db.execute("PRAGMA busy_timeout=5000")
        self._db.execute("PRAGMA synchronous=NORMAL")
        try:
            key = (os.path.abspath(path), os.stat(path).st_ino)  # inode: a deleted-and-recreated file is set up again
        except FileNotFoundError:
            key = None
        if key is None or key not in _READY:  # schema work once per db file per process
            with _READY_LOCK:
                self._db.execute("PRAGMA journal_mode=WAL")  # persistent in the file; readers stop blocking the writer
                self._db.executescript(SCHEMA)
                self._migrate()
                _READY.add((os.path.abspath(path), os.stat(path).st_ino))


    def _migrate(self) -> None:
        if "run_id" not in [r[1] for r in self._db.execute("PRAGMA table_info(llm_cache)")]:
            self._db.execute("ALTER TABLE llm_cache ADD COLUMN run_id TEXT")  # old rows stay NULL: never pruned
        if not self._db.execute("SELECT 1 FROM runs_summary LIMIT 1").fetchone() and \
                self._db.execute("SELECT 1 FROM events WHERE type='run_started' LIMIT 1").fetchone():
            self._backfill()

    def _backfill(self) -> None:
        """Old database, no summary yet: replay the events once. finished_at is 'now', so old runs age out N days from now."""
        self._db.execute("BEGIN IMMEDIATE")
        try:
            for rid, seq, typ, nid, d in self._db.execute(
                    "SELECT run_id, seq, type, node_id, data FROM events ORDER BY rowid").fetchall():
                self._summarize(rid, typ, nid, seq, json.loads(d))
            self._db.execute("COMMIT")
        except BaseException:
            self._db.execute("ROLLBACK")
            raise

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
                self._derive(run_id, typ, node_id, data, seq)
            self._db.execute("COMMIT")
        except BaseException:
            self._db.execute("ROLLBACK")
            raise

    def _derive(self, run_id, typ, node_id, data, seq=None):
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
        self._summarize(run_id, typ, node_id, seq, data)

    def _summarize(self, run_id, typ, node_id, seq, data):
        """Keep runs_summary current as each event is applied, so the board never scans events."""
        if typ == "run_started":
            plan = json.loads(data.get("plan") or "{}")
            self._db.execute("INSERT OR IGNORE INTO runs_summary(run_id,title,requester,status,started_at) VALUES(?,?,?,?,?)",
                             (run_id, plan.get("title"), data.get("requester"), "running", time.time()))
        elif typ == "node_started":
            self._db.execute("UPDATE runs_summary SET current_node=? WHERE run_id=?", (node_id, run_id))
        elif typ in ("paused", "resumed") and seq and seq > 0:
            col = "last_paused" if typ == "paused" else "last_resumed"
            self._db.execute(f"UPDATE runs_summary SET {col}=MAX({col},?) WHERE run_id=?", (seq, run_id))
        elif typ == "run_finished":
            self._db.execute("UPDATE runs_summary SET finished_status=?, finished_at=? WHERE run_id=?",
                             (data["status"], time.time(), run_id))
        self._db.execute(
            "UPDATE runs_summary SET status=CASE WHEN finished_status IS NOT NULL THEN finished_status "
            "WHEN last_paused>last_resumed THEN 'paused' "
            "WHEN EXISTS(SELECT 1 FROM nodes WHERE run_id=runs_summary.run_id AND state='waiting') THEN 'waiting' "
            "ELSE 'running' END WHERE run_id=?", (run_id,))

    def rebuild(self, events) -> None:
        """Re-derive nodes, facts, findings, handoffs and runs_summary from an iterable of events (a list, or a generator
        over this very database: `events` and `llm_cache` are never dropped, so feeding it from the DB is safe).
        Events not already stored are inserted. It can only rebuild what the events carry: Temporal history holds the
        workflow's own events, but agent facts/findings/handoffs are written by agents straight to the projection and
        are NOT in Temporal history, so a rebuild from Temporal alone loses them. Run summaries get finished_at = now."""
        events = list(events)  # fully read before we clear anything, in case it is a cursor on this DB
        self._db.execute("BEGIN IMMEDIATE")
        try:
            for t in DERIVED:
                self._db.execute(f"DELETE FROM {t}")
            for e in events:
                run_id, typ, data = e["run_id"], e["type"], e.get("data") or {}
                node_id, seq = e.get("node_id"), e.get("seq")
                if seq is None:
                    (m,) = self._db.execute("SELECT COALESCE(MIN(seq),0) FROM events WHERE run_id=?", (run_id,)).fetchone()
                    seq = min(m, 0) - 1
                self._db.execute("INSERT OR IGNORE INTO events VALUES(?,?,?,?,?)", (run_id, seq, typ, node_id, json.dumps(data)))
                self._derive(run_id, typ, node_id, data, seq)
            self._db.execute("COMMIT")
        except BaseException:
            self._db.execute("ROLLBACK")
            raise

    def prune(self, days: float) -> int:
        """Delete finished runs older than `days` (events, nodes, facts, findings, handoffs, cache, summary). Unfinished
        runs are never touched. Cache rows written before run_id existed have no owner and stay. Returns runs removed."""
        cutoff = time.time() - days * 86400
        self._db.execute("BEGIN IMMEDIATE")
        try:
            ids = [r[0] for r in self._db.execute(
                "SELECT run_id FROM runs_summary WHERE finished_status IS NOT NULL AND finished_at<=?", (cutoff,))]
            for rid in ids:
                for t in ("events", "nodes", "facts", "findings", "handoffs", "llm_cache", "runs_summary"):
                    self._db.execute(f"DELETE FROM {t} WHERE run_id=?", (rid,))
            self._db.execute("COMMIT")
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        return len(ids)

    def change_token(self) -> str:
        """Cheap token that changes whenever events are added or pruned; the board uses it as an ETag."""
        (m, n) = self._db.execute("SELECT COALESCE(MAX(rowid),0), (SELECT COUNT(*) FROM runs_summary) FROM events").fetchone()
        return f"{m}-{n}"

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

    def runs(self, limit: int | None = None, offset: int = 0, since: float | None = None) -> list[dict]:
        """Runs, oldest first: id, title, status. limit/offset page from the newest end (offset 0 = the latest `limit`
        runs), returned oldest first within the page; limit=None returns everything."""
        sql = "SELECT run_id, title, status FROM runs_summary WHERE COALESCE(started_at, 0) >= ? ORDER BY rowid DESC LIMIT ? OFFSET ?"
        rows = self._db.execute(sql, (since or 0, -1 if limit is None else limit, offset)).fetchall()
        return [{"run_id": r, "title": t, "status": s} for r, t, s in reversed(rows)]

    def run_status(self, run_id) -> str | None:
        r = self._db.execute("SELECT status FROM runs_summary WHERE run_id=?", (run_id,)).fetchone()
        return r[0] if r else None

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

    def run_cost(self, run_id: str) -> float:
        r = self._db.execute("SELECT usd FROM run_cost WHERE run_id=?", (run_id,)).fetchone()
        return r[0] if r else 0.0

    def add_cost(self, run_id: str, usd: float) -> None:
        self._db.execute("INSERT INTO run_cost(run_id,usd) VALUES(?,?) ON CONFLICT(run_id) DO UPDATE SET usd=usd+excluded.usd",
                         (run_id, usd))

    def cache_get(self, key: str) -> str | None:
        r = self._db.execute("SELECT value FROM llm_cache WHERE key=?", (key,)).fetchone()
        return r[0] if r else None

    def cache_put(self, key: str, value: str, run_id: str | None = None) -> None:
        self._db.execute("INSERT OR REPLACE INTO llm_cache(key,value,run_id) VALUES(?,?,?)", (key, value, run_id))
