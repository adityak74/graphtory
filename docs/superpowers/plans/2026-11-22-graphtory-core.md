# Graphtory Core Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Run the first milestone, a bug fix, through a Graphtory graph end to end: plan as code → compiled JSON plan → validated → human-approved → executed on Temporal with review loops, team gates, verify signals, and a SQLite projection served over MCP.

**Architecture:** The JSON plan (Pydantic models) is the contract. A Python DSL compiles to it, a validator enforces its rules, and a Temporal workflow walks its graph, running each node as an activity that dispatches to an agent-adapter plugin. Every state change is a workflow event; a SQLite projection is built from those events and served to agents only through an MCP server.

**Tech Stack:** Python 3.12, uv, pydantic v2, temporalio, mcp (FastMCP), claude-agent-sdk, stdlib sqlite3/subprocess, pytest.

**Spec:** `SPEC.md`

**Out of scope (later plans):** Graphtory UI, dream mode, program nodes / skills library, GitHub and Slack intake, real deploy/monitor/rollback, Codex/ACP adapters, Postgres/vector memory.

## Global Constraints

- Temporal events are the source of truth; SQLite is an auxiliary projection, rebuildable from Temporal.
- All I/O happens in activities; workflow code is deterministic.
- LLM steps cached, retries idempotent.
- JSON plan; nodes added at runtime via signals.
- Memory only via MCP server; sandboxes never touch SQLite files.
- Validator runs code: executes tests, verifies and judges; judge-class and locked.
- Cap hit (incl. SDK credit): pause and notify.
- Sandboxed worktree per run; scoped secrets.
- Worker versioning from day one; only judge-class plugins hold credentials.
- Team mode: PR approvals come from other team members.
- Plugins load via Python entry points.
- Kill switch: stop all runs, revoke deploy creds.

## Review Focus

1. **A gate signal for a gate that isn't waiting** (double approve, wrong node id, approve after reject): ignored with a logged event, no crash, no state change. Test in Task 8.
2. **A loop hits its cap**: the run is *paused* (not failed), a notification fires, and a `resume` signal continues it. Test in Task 8.
3. **The projection DB is deleted or drifts**: `rebuild()` from the event list produces identical state. Test in Task 4.
4. **A signal command hangs**: it times out and counts as a failed signal, never blocks the run. Test in Task 7.
5. **The worker restarts mid-node**: the retried activity returns the cached LLM result and doesn't call the adapter twice. Test in Task 9.

---

## File Structure

```
pyproject.toml                       # deps, entry points, pytest config
src/graphtory/
  plan.py                            # JSON plan models (the contract)
  dsl.py                             # Graph builder → Plan
  validate.py                        # plan rules
  templates/bugfix.py                # fixed bug-fix template
  projection.py                      # SQLite projection + rebuild + LLM cache
  mcp_server.py                      # MCP: shared state + per-agent notes
  plugins.py                         # AgentAdapter protocol, entry-point loading, FakeAdapter
  adapters/claude.py                 # Claude Agent SDK adapter
  verify.py                          # run PASS signals, flaky check
  runner/workflow.py                 # TaskWorkflow
  runner/activities.py               # run_node, run_verify, worktree, notify
  cli.py                             # run / approve / reject / resume / show / kill / worker / mcp
tests/                               # one test file per module
```

---

### Task 1: Project skeleton + plan contract

**Files:**
- Create: `pyproject.toml`, `src/graphtory/__init__.py`, `src/graphtory/plan.py`
- Test: `tests/test_plan.py`

**Interfaces:**
- Produces:
  - `NodeKind = Literal["proposal","context","plan_gate","build","review","adversarial_review","pr","team_review","merge_gate","merge","deploy_gate","deploy","monitor","verify","custom"]`
  - `class Signal(BaseModel): id: str; description: str; command: str; timeout_s: int = 600`
  - `class Node(BaseModel): id: str; kind: NodeKind; prompt: str = ""; agent: str = "fake"; model: str | None = None; provider: str | None = None; judge: bool = False; locked: bool = False; signals: list[Signal] = []`
  - `class Edge(BaseModel): src: str; dst: str; when: Literal["always","pass","fail","approved","rejected"] = "always"; max_loops: int | None = None`
  - `class Plan(BaseModel): v: Literal[1] = 1; task_id: str; title: str; nodes: list[Node]; edges: list[Edge]` with `node(id) -> Node` and `out_edges(id) -> list[Edge]`
  - `GATE_KINDS = {"plan_gate","team_review","merge_gate","deploy_gate"}`

- [ ] **Step 1: Create `pyproject.toml`**: package `graphtory`, src layout, deps `pydantic>=2.7`, `temporalio>=1.7`, `mcp>=1.2`, `claude-agent-sdk`; dev dep `pytest`; script `graphtory = "graphtory.cli:main"`; entry point group `graphtory.agents` with `fake = "graphtory.plugins:FakeAdapter"` and `claude = "graphtory.adapters.claude:ClaudeAdapter"`. Run `uv sync`.
- [ ] **Step 2: Write failing tests**

```python
def test_plan_roundtrips_json():
    p = Plan(task_id="t1", title="x", nodes=[Node(id="a", kind="build")], edges=[])
    assert Plan.model_validate_json(p.model_dump_json()) == p

def test_unknown_kind_rejected():
    with pytest.raises(ValidationError):
        Node(id="a", kind="nope")

def test_out_edges():
    p = Plan(task_id="t", title="x", nodes=[Node(id="a", kind="build"), Node(id="b", kind="review")],
             edges=[Edge(src="a", dst="b")])
    assert [e.dst for e in p.out_edges("a")] == ["b"]
```

- [ ] **Step 3: Run** `uv run pytest tests/test_plan.py -v`. Expected: FAIL (import error).
- [ ] **Step 4: Implement `plan.py`** per Interfaces.
- [ ] **Step 5: Run** the same. Expected: PASS.
- [ ] **Step 6: Commit** `feat: JSON plan contract`

### Task 2: DSL compile + validator

**Files:**
- Create: `src/graphtory/dsl.py`, `src/graphtory/validate.py`
- Test: `tests/test_dsl.py`, `tests/test_validate.py`

**Interfaces:**
- Consumes: `Plan`, `Node`, `Edge`, `Signal`, `GATE_KINDS` (Task 1)
- Produces:
  - `class Graph: __init__(task_id: str, title: str); node(id: str, kind: NodeKind, **fields) -> str; edge(src: str, dst: str, when="always", max_loops=None) -> None; compile() -> Plan`
  - `validate(plan: Plan) -> list[str]` (empty list = valid)

Validator rules (each one gets one error string):
1. Every edge references existing node ids.
2. Node ids are unique.
3. At least one `review` node and one `verify` node.
4. A `plan_gate` node exists, and it is the first gate reachable from the entry node.
5. Every `verify` node has `judge=True`, `locked=True`, and ≥1 signal.
6. Every edge that targets a node earlier in the graph (a back edge, found by DFS from the first node) has `max_loops` set.
7. Exactly one node with no incoming edges (the entry node).

- [ ] **Step 1: Write failing tests**: `test_compile_builds_plan` (two nodes, one edge → `Plan` with the same ids). In `test_validate.py`, one test per rule, each building a plan that breaks exactly that rule and asserting `len(validate(p)) == 1`, plus `test_bugfix_shape_is_valid` (built inline with `Graph`) asserting `validate(p) == []`.
- [ ] **Step 2: Run** `uv run pytest tests/test_dsl.py tests/test_validate.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** `Graph` (it appends to lists; `compile()` returns `Plan`) and `validate`.
- [ ] **Step 4: Run** the same. Expected: PASS.
- [ ] **Step 5: Commit** `feat: plan DSL and validator`

### Task 3: Bug-fix template

**Files:**
- Create: `src/graphtory/templates/__init__.py`, `src/graphtory/templates/bugfix.py`
- Test: `tests/test_bugfix.py`

**Interfaces:**
- Consumes: `Graph`, `validate`, `Signal`
- Produces: `bugfix_plan(task_id: str, title: str, test_cmd: str, agent: str = "claude") -> Plan`

Graph (node ids fixed, since tests and the CLI use them):
`proposal → context → plan_gate → build → review → adversarial_review → pr → team_review`
`team_review --rejected (max_loops=3)--> build`, `team_review --approved--> merge_gate → merge → verify`, `verify --fail (max_loops=2)--> build`.
`verify` gets `judge=True, locked=True, signals=[Signal(id="tests", description="test suite passes", command=test_cmd)]`.

- [ ] **Step 1: Write failing tests**: `validate(bugfix_plan("t","fix x","pytest")) == []`; the edge `team_review→build` has `when=="rejected"` and `max_loops==3`; the `verify` node's signal command is `"pytest"`.
- [ ] **Step 2: Run** `uv run pytest tests/test_bugfix.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** with `Graph`.
- [ ] **Step 4: Run** the same. Expected: PASS.
- [ ] **Step 5: Commit** `feat: bug-fix template`

### Task 4: SQLite projection

**Files:**
- Create: `src/graphtory/projection.py`
- Test: `tests/test_projection.py`

**Interfaces:**
- Produces:
  - Event dict shape: `{"seq": int, "run_id": str, "type": str, "node_id": str | None, "data": dict}`
  - Event types: `run_started`, `node_started`, `node_finished` (data: `status`, `output`), `gate_waiting`, `gate_decided` (data: `decision`, `user`), `gate_ignored`, `paused` (data: `reason`), `resumed`, `node_added` (data: node json), `fact`, `finding`, `handoff`, `run_finished` (data: `status`)
  - `class Projection: __init__(path: str); apply(event: dict) -> None; rebuild(events: list[dict]) -> None; node_states(run_id) -> dict[str, str]; facts(run_id) -> list[dict]; findings(run_id) -> list[dict]; cache_get(key: str) -> str | None; cache_put(key: str, value: str) -> None`
  - Tables: `events`, `nodes(run_id, node_id, state)`, `facts`, `findings`, `handoffs`, `llm_cache(key PRIMARY KEY, value)`. `apply` is idempotent on `(run_id, seq)` (`INSERT OR IGNORE` on events; skip if already present). `rebuild` drops every table except `llm_cache`, then applies all events.

- [ ] **Step 1: Write failing tests**: `test_node_state_follows_events` (started → `running`, finished pass → `pass`); `test_apply_is_idempotent` (same event twice → one `events` row); `test_rebuild_matches_live` (**Review Focus 3**: apply 6 mixed events to db A; build db B with `rebuild` from the same list after deleting its file; `node_states`, `facts`, `findings` are equal); `test_cache_roundtrip`.
- [ ] **Step 2: Run** `uv run pytest tests/test_projection.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** with stdlib `sqlite3`.
- [ ] **Step 4: Run** the same. Expected: PASS.
- [ ] **Step 5: Commit** `feat: SQLite projection rebuilt from events`

### Task 5: MCP memory server

**Files:**
- Create: `src/graphtory/mcp_server.py`
- Test: `tests/test_mcp_server.py`

**Interfaces:**
- Consumes: `Projection`
- Produces: `build_server(shared_db: str, notes_dir: str) -> FastMCP` with tools:
  - `get_run_state(run_id: str) -> dict` (`{"nodes":…, "facts":…, "findings":…}`)
  - `add_fact(run_id: str, text: str, source_node: str) -> str`
  - `add_finding(run_id: str, node_id: str, severity: str, text: str) -> str`
  - `note_write(agent: str, text: str) -> str` / `note_search(agent: str, query: str) -> list[str]`: per-agent private SQLite at `{notes_dir}/{agent}.db`; `agent` must match `^[a-z0-9_-]{1,40}$`, otherwise raise `ValueError` (it's a trust boundary because it becomes a path).
  - Facts and findings from agents go in as `fact`/`finding` events through `Projection.apply`.

- [ ] **Step 1: Write failing tests**: call the tool functions directly (FastMCP `call_tool`): add a fact, then `get_run_state` shows it; `note_write("a", …)` then `note_search("b", …)` is empty (privacy); `note_write("../x", "t")` raises.
- [ ] **Step 2: Run** `uv run pytest tests/test_mcp_server.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the same. Expected: PASS.
- [ ] **Step 5: Commit** `feat: MCP server for shared state and agent notes`

### Task 6: Agent adapter plugins

**Files:**
- Create: `src/graphtory/plugins.py`, `src/graphtory/adapters/__init__.py`, `src/graphtory/adapters/claude.py`
- Test: `tests/test_plugins.py`

**Interfaces:**
- Produces:
  - `@dataclass class AgentResult: status: Literal["pass","fail","approved","rejected"]; output: str`
  - `class CapExceeded(Exception)` (budget or SDK credit cap hit)
  - `class AgentAdapter(Protocol): capabilities: set[str]; async def run(self, node: Node, prompt: str, workdir: str, mcp_url: str) -> AgentResult`
  - `load_adapter(name: str) -> AgentAdapter` (from entry-point group `graphtory.agents`; unknown name raises `KeyError` naming the available ones)
  - `class FakeAdapter`: a deterministic test double. It reads the scripted outcome from env `GRAPHTORY_FAKE_SCRIPT` (JSON `{node_id: [status, …]}`), pops one status per call, defaults to `"pass"`, and counts calls in `FakeAdapter.calls: dict[str,int]`.
  - `ClaudeAdapter`: `claude_agent_sdk.query` with `cwd=workdir`, `mcp_servers={"graphtory": {"type":"http","url": mcp_url}}`, model from `node.model`. For review and gate kinds the prompt asks for a final line `VERDICT: PASS|FAIL`, which is parsed into status. It raises `CapExceeded` on the SDK's budget/credit error.

- [ ] **Step 1: Write failing tests**: `load_adapter("fake")` returns a `FakeAdapter`; `load_adapter("nope")` raises `KeyError`; with `GRAPHTORY_FAKE_SCRIPT='{"review":["fail","pass"]}'` two runs return fail then pass; `parse_verdict("…\nVERDICT: FAIL") == "fail"`.
- [ ] **Step 2: Run** `uv run pytest tests/test_plugins.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.** `ClaudeAdapter.run` is not unit-tested (it makes a network call); `parse_verdict` is.
- [ ] **Step 4: Run** the same. Expected: PASS.
- [ ] **Step 5: Commit** `feat: agent adapter plugins`

### Task 7: Verify signals + flaky check

**Files:**
- Create: `src/graphtory/verify.py`
- Test: `tests/test_verify.py`

**Interfaces:**
- Consumes: `Signal`
- Produces: `@dataclass class SignalResult: id: str; passed: bool; flaky: bool; output: str` and `run_signals(signals: list[Signal], workdir: str, reruns: int = 2) -> list[SignalResult]`
- Runs each command with `subprocess.run(shell=True, cwd=workdir, timeout=signal.timeout_s)` and a minimal env (`PATH`, `HOME`, no inherited secrets). A failing signal is re-run up to `reruns` times; if any re-run passes, the result is `passed=False, flaky=True`. A flaky signal is never a PASS. `# ponytail: rerun heuristic; real quarantine is spec gap 2.`

- [ ] **Step 1: Write failing tests**: `"true"` passes; `"false"` fails with `flaky=False`; a command that fails on its first call and passes after (counter file in `tmp_path`) gives `flaky=True, passed=False`; **Review Focus 4**: `Signal(command="sleep 5", timeout_s=1)` gives `passed=False` and the output contains `"timeout"`; `env` inside the command doesn't contain a parent var set by `monkeypatch.setenv("SECRET_X","1")`.
- [ ] **Step 2: Run** `uv run pytest tests/test_verify.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the same. Expected: PASS.
- [ ] **Step 5: Commit** `feat: verify signals with flaky detection`

### Task 8: Temporal workflow

**Files:**
- Create: `src/graphtory/runner/__init__.py`, `src/graphtory/runner/workflow.py`
- Test: `tests/test_workflow.py`

**Interfaces:**
- Consumes: `Plan`, `GATE_KINDS`; activity names from Task 9 (`run_node`, `run_verify`, `record_event`, `notify`), called by name string so this task can stub them.
- Produces: `@workflow.defn class TaskWorkflow` with:
  - `@workflow.run async def run(self, plan_json: str, requester: str, solo: bool = False) -> str` (final status `"pass" | "fail" | "killed"`)
  - Signals: `approve(node_id: str, user: str)`, `reject(node_id: str, user: str, reason: str)`, `resume()`, `add_node(node_json: str, after: str)`, `kill()`
  - Query: `state() -> dict` (`{"current": node_id, "waiting_gate": node_id | None, "paused": bool, "loops": {edge_key: n}}`)
  - Task queue constant `TASK_QUEUE = "graphtory"`

Behavior:
- Start at the entry node. Run each node, then follow the first out-edge whose `when` matches the result (`always` always matches).
- Gate nodes: emit `gate_waiting`, then `workflow.wait_condition` until a matching decision arrives. A decision for a different node, or when no gate is waiting, emits `gate_ignored` and changes nothing (**Review Focus 1**). For `team_review` and `merge_gate`, an approval with `user == requester` is ignored unless `solo=True` (`# ponytail: solo fallback is spec gap 4`).
- `verify` runs `run_verify`. Other nodes run `run_node`. A `CapExceeded` activity failure pauses the run.
- Loop cap: count each traversal of an edge that has `max_loops`. Once the count goes over the cap: emit `paused`, call `notify`, wait for `resume`, reset that edge's count, and continue (**Review Focus 2**).
- `add_node` inserts the node and rewires `after → new → after's old targets`.
- `kill` ends the run with `"killed"`.
- Every transition is sent through `record_event` (the projection's feed).

- [ ] **Step 1: Write failing tests** using `WorkflowEnvironment.start_time_skipping()` with stub activities registered under the same names (stub `run_node` reads a scripted dict):
  - `test_happy_path`: the bugfix plan with all nodes passing; approve `plan_gate` as `alice`, `team_review` as `bob`, `merge_gate` as `bob` → `"pass"`.
  - `test_self_approval_ignored`: approving `team_review` as the requester leaves `waiting_gate == "team_review"`; `solo=True` accepts it.
  - `test_stray_signal_ignored` (**RF1**): approve `merge_gate` while `plan_gate` waits → state unchanged, `gate_ignored` recorded.
  - `test_loop_cap_pauses` (**RF2**): `team_review` rejected 4 times → `paused` true and `notify` called once; `resume` and then approve → `"pass"`.
  - `test_add_node_runs_it`: add a `custom` node after `review` → the stub saw it called.
  - `test_kill`: `kill` → `"killed"`.
- [ ] **Step 2: Run** `uv run pytest tests/test_workflow.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.** Keep workflow code free of I/O; time and ids only come from `workflow.*` APIs.
- [ ] **Step 4: Run** the same. Expected: PASS.
- [ ] **Step 5: Commit** `feat: Temporal task workflow with gates, loops, pause`

### Task 9: Activities + worktree sandbox

**Files:**
- Create: `src/graphtory/runner/activities.py`
- Test: `tests/test_activities.py`

**Interfaces:**
- Consumes: `load_adapter`, `CapExceeded`, `Projection`, `run_signals`, `Plan`
- Produces (all `@activity.defn`, args as JSON-able dicts):
  - `run_node(req: dict) -> dict` (`req = {"run_id","node": node_json,"repo","mcp_url"}`, returns `{"status","output"}`). Cache key = `sha256(run_id + node_id + attempt-independent prompt)`; on a hit it returns the cached value without calling the adapter. A `CapExceeded` is re-raised as a non-retryable `ApplicationError(type="CapExceeded")`.
  - `run_node` for kind `merge` skips the adapter and runs `git -C {repo} merge --no-ff graphtory/{run_id}` (deterministic and not cached). A failed merge returns `fail`.
  - `run_verify(req: dict) -> dict` (`{"status": "pass"|"fail", "results": [...]}`)
  - `record_event(event: dict) -> None` (`Projection.apply`)
  - `notify(msg: dict) -> None` (`# ponytail: logs + stderr; notifier plugins come with the UI plan`)
  - `ensure_worktree(repo: str, run_id: str) -> str`: `git worktree add {repo}/.graphtory/worktrees/{run_id} -b graphtory/{run_id}`; idempotent if it already exists.
  - Projection path from env `GRAPHTORY_DB` (default `~/.graphtory/shared.db`). The adapter gets only the worktree path and the MCP URL, never the DB path.

- [ ] **Step 1: Write failing tests** (`ActivityEnvironment`): **Review Focus 5**: call `run_node` twice with the same req using `FakeAdapter` → `FakeAdapter.calls["build"] == 1`; `ensure_worktree` on a `tmp_path` git repo creates the dir and a second call returns the same path; a fake adapter that raises `CapExceeded` → `ApplicationError` with `non_retryable=True`.
- [ ] **Step 2: Run** `uv run pytest tests/test_activities.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the same. Expected: PASS.
- [ ] **Step 5: Commit** `feat: node activities with LLM cache and worktree sandbox`

### Task 10: CLI, worker, kill switch + end-to-end

**Files:**
- Create: `src/graphtory/cli.py`
- Test: `tests/test_e2e.py`

**Interfaces:**
- Consumes: everything above.
- Produces: `main(argv: list[str] | None = None) -> int` with argparse subcommands:
  - `worker`: starts a Temporal `Worker` on `TASK_QUEUE` with `TaskWorkflow` and all activities, `build_id` from package version, `use_worker_versioning=True`
  - `mcp`: serves `build_server(...)` over streamable HTTP on `127.0.0.1:7801`
  - `run --repo PATH --title TEXT --test-cmd CMD [--agent claude] [--solo]`: builds `bugfix_plan`; if `validate` fails it prints the errors and exits 2 without starting anything; otherwise it starts `TaskWorkflow` (id `graphtory-{task_id}`) and prints the id
  - `show RUN_ID`: prints the `state()` query plus the plan and PASS signals (what `plan_gate` approves)
  - `approve RUN_ID NODE [--user U]`, `reject RUN_ID NODE --reason R [--user U]`, `resume RUN_ID`: send the signals (default user = `git config user.name`)
  - `kill`: sends `kill` to every running `TaskWorkflow` and deletes `~/.graphtory/deploy-creds` if it exists (kill switch)
  - Temporal address from env `TEMPORAL_ADDRESS` (default `localhost:7233`)

- [ ] **Step 1: Write the failing e2e test** (`WorkflowEnvironment.start_time_skipping()` + a real `Worker` with real activities, `FakeAdapter`, a `tmp_path` git repo containing `test_ok.py`): start through `main(["run", …, "--agent","fake","--test-cmd","pytest -q"])`, approve the three gates as two users, assert the result is `"pass"`, the projection shows `verify` = `pass`, and the worktree exists. Second test: `main(["run", …])` on an invalid plan (monkeypatch `bugfix_plan` to drop `verify`) returns `2`.
- [ ] **Step 2: Run** `uv run pytest tests/test_e2e.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** `cli.py`; let `main` take an optional Temporal `client` for tests.
- [ ] **Step 4: Run** `uv run pytest -v` (full suite). Expected: all PASS.
- [ ] **Step 5: Manual smoke**: `temporal server start-dev`, then `graphtory worker` and `graphtory mcp` in two shells, then `graphtory run --repo <toy repo> --title "fix failing test" --test-cmd "pytest -q" --agent claude --solo`, approving gates with `graphtory show` / `graphtory approve`. Expected: the run ends `pass` and a `graphtory/<id>` branch has the fix.
- [ ] **Step 6: Commit** `feat: CLI, worker, kill switch; bug-fix runs end to end`
