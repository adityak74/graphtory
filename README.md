<div align="center">

# Graphtory

**The software factory for local AI.**

Run coding agents as durable task graphs on your own hardware. Plans are code, every gate is a human, nothing passes until real tests say so. Built and tested on **Qwen4** with [oMLX](https://github.com/jundot/omlx).

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

[Run on Qwen4](#run-on-qwen4-in-five-minutes) · [Results](#what-we-measured) · [Enterprise controls](#built-for-teams-that-have-to-answer-for-it) · [Quickstart](#quickstart) · [Architecture](#how-it-works) · [Known limits](#known-limits)

</div>

<p align="center"><img src="docs/assets/demo-claude.gif" alt="A Graphtory bug-fix run: failing test, three gates approved, merged, verify passes" width="820"></p>

<p align="center"><sub>A real run on a toy repo: the agent fixes <code>a - b</code> to <code>a + b</code>, three gates are approved, the branch merges to <code>main</code> and verify passes. The GIF is the captured output (recorded with Claude as the agent; the Qwen4 numbers are below). Regenerate with <code>uv run --with pillow python docs/demo/record_real.py</code>; <code>docs/demo/record.py</code> does the same with the scripted <code>fake</code> agent.</sub></p>

![Graphtory architecture](docs/assets/architecture.png)

## Why local

- **Your code never leaves the machine.** Every node (proposal, context, build, review, adversarial review, PR) runs on the model you host. No code goes to a model vendor.
- **No per-token bill.** Run it all night. The `usd` Graphtory records is Claude list pricing applied to your local token counts, so it shows what the run would have cost, not what you spent.
- **Unattended by design.** Local models stall and ramble. Graphtory bounds every call, retries a stall on a timer without redoing finished work, and pauses for a human when a cap is hit, so a run you leave overnight ends in a known state.
- **No fork, no proxy.** Graphtory's Claude adapter runs the Claude Code harness, which speaks the Anthropic Messages API. oMLX serves that API, so setup is environment variables.

## Run on Qwen4 in five minutes

Needs Python 3.12+, [uv](https://docs.astral.sh/uv/), the [Temporal CLI](https://docs.temporal.io/cli), and an oMLX server with `Qwen4-35B-A3B-4bit` loaded.

```bash
git clone https://github.com/adityak74/graphtory && cd graphtory && uv sync
temporal server start-dev &                          # Temporal on localhost:7233

export ANTHROPIC_BASE_URL=http://HOST:8000           # your oMLX server
export ANTHROPIC_API_KEY=...                         # its API key
export ANTHROPIC_MODEL=Qwen4-35B-A3B-4bit
export ANTHROPIC_DEFAULT_SONNET_MODEL=$ANTHROPIC_MODEL
export ANTHROPIC_DEFAULT_HAIKU_MODEL=$ANTHROPIC_MODEL
export ANTHROPIC_DEFAULT_OPUS_MODEL=$ANTHROPIC_MODEL
export GRAPHTORY_NODE_TIMEOUT_S=3600                 # end a stuck node; a retry starts it over, so be generous
export CLAUDE_CODE_MAX_OUTPUT_TOKENS=32000           # cap one reply
export CLAUDE_CODE_AUTO_COMPACT_WINDOW=160000        # compact before the context outgrows the machine
export GRAPHTORY_MAX_MODEL_CALLS=1                   # one request at a time on one box

uv run graphtory worker &  uv run graphtory mcp &  uv run graphtory ui &
uv run graphtory run --repo PATH --title "fix the failing test" \
    --test-cmd "pytest -q" --agent claude --solo
```

Approve the three gates from the board at http://127.0.0.1:7802 or with `graphtory approve`. The full guide, with what each setting does and what is not yet covered, is [docs/local-models.md](docs/local-models.md).

## What we measured

Qwen4-35B-A3B-4bit on oMLX 0.8.6, Apple Silicon, one bug-fix task.

| Measure | Result |
|---|---|
| Full graph, proposal to verify (11 nodes, three gates) | **517 s wall, all nodes passed, no retries** |
| Slowest node | 115 s (adversarial review) |
| oMLX prompt processing / generation | about 700 / 64 to 69 tok/s on a single run; 581.8 / 55.4 tok/s session average with other traffic |
| Prompt cache efficiency | 83% on the single run, 89% over the longer session |

Seconds per node on the 517 s run:

| proposal | context | build | review | adversarial review | pr | gates, merge, verify |
|---|---|---|---|---|---|---|
| 68 | 70 | 100 | 70 | 115 | 92 | under 1 each |

What we learned, and what Graphtory now does about it:

- **A stalled call can't stall the run.** `GRAPHTORY_NODE_TIMEOUT_S` ends a call that never returns. The node raises `RateLimited`, the workflow waits on a durable timer and retries the same node, and after 6 waits it pauses for a human. A retry starts that node from scratch, so set the limit well above your longest node: 600 s suited a toy repo and cut real builds off. Seen in live runs: a 600 s timeout, a 37 s wait, then the same node ran again.
- **One machine, one model.** Three runs at once on one box were not faster than three in a row (about 26 minutes serial; with three at once one run finished in 21.5 minutes and the others were still timing out at 30). Run one at a time with `GRAPHTORY_MAX_MODEL_CALLS=1`.
- **You can see where time goes.** Every finished node records its wall seconds, and `scripts/local_bench.py` measures your own box.

Honest scope: one model and one small task so far. Other local models should work through the same adapter but are not measured, and the three-at-once result is for one server.

## Why a graph

Coding agents are good at writing code and bad at knowing when they are done. Graphtory puts the agent inside a graph that decides that for it:

- **A plan is a contract.** A planner writes the graph in a small Python DSL. It compiles to a JSON plan with per-task PASS signals, is validated, and is approved by a human before anything runs.
- **Verification is not the agent's opinion.** A verify node runs real code (tests, lint, types) in the run's worktree, reruns to catch flaky tests, and only a clean pass counts.
- **Loops are capped, not infinite.** Hit a loop cap or a model credit cap and the run pauses and notifies. `resume` continues it.
- **Durable by default.** Temporal events are the source of truth. LLM steps are cached by run, node and visit, so a worker restart never pays for the same step twice.
- **Any agent, per node.** Agents are plugins behind one small contract. Claude ships today; others are an entry point away. Local models work too: point the Claude adapter at an Anthropic-compatible server such as oMLX (tested with Qwen4-35B), see [docs/local-models.md](docs/local-models.md).
- **You can stop it.** `graphtory kill` signals every run and revokes deploy credentials first, even if Temporal is down.

## Built for teams that have to answer for it

Everything below exists today and is covered by tests.

| Need | What Graphtory does |
|---|---|
| **Approvals you can audit** | Plan, merge and deploy gates are human. With `graphtory approver-add`, each approval carries an HMAC of the approver's token for that run, node and decision; forged, borrowed or missing proofs are ignored and logged. |
| **A record of what happened** | Temporal event history is the source of truth. A rebuildable SQLite projection feeds the board and `graphtory dream`, a read-only morning report from run history. |
| **Survives restarts** | Runs are durable Temporal workflows. Agent steps are cached by run, node and visit, so a worker restart never repeats a finished step. |
| **Bounded blast radius** | The agent works in a git worktree per run. Bash runs in the SDK sandbox (writes only to the worktree, no network, no reads under your home directory), file tools are denied outside the worktree, and host secrets are blanked from the agent's environment. |
| **Hard stops** | Loop caps (clamped to 5), credit caps and node timeouts pause the run and notify. `graphtory kill` stops every run and revokes deploy credentials first, even if Temporal is down. |
| **Verification that is not the agent's opinion** | Verify runs only your `--test-cmd`, reruns to catch flaky tests, and only a clean pass counts. |
| **Replaceable agents** | Agents are plugins behind one small contract, chosen per node. |

Read [Known limits](#known-limits) before a pilot: gate authentication is opt-in, the sandbox is verified on macOS only, and Temporal's own access control is yours to configure.

## How it works

```
Task → Proposal → Context → Plan (as code) → Validate → ✋ Approve plan
   → Build → Review → Adversarial review → PR → Team review ─┐
   ▲                                                   changes? ┘ (capped)
   → ✋ Approve merge → Merge → ✋ Approve deploy → Deploy → Monitor → Verify → PASS
```

| Piece | What it does |
|---|---|
| `plan` / `dsl` / `validate` | The JSON plan contract, the Python DSL that compiles to it, and the validator (schema, locked judge nodes, signals set) |
| `templates.bugfix` | The first milestone: a ready-made bug-fix graph |
| `runner.workflow` | The Temporal workflow: gates, loop caps, pause and resume, runtime `add_node`, kill |
| `runner.activities` | All I/O: agent calls with an idempotent cache, a git worktree sandbox per run, verification |
| `projection` | A rebuildable SQLite projection of workflow events (the UI reads this) |
| `ui` | A React board (TanStack Query, Router, Table) over the projection: a live dashboard of every run's graph, per-run node states, loop-backs, outputs, a sortable event table, and approve/reject for waiting gates |
| `mcp_server` | Shared run state and per-agent notes, over MCP |
| `adapters` | Agent plugins (`claude`, plus a scripted `fake` for tests) |
| `cli` | `graphtory worker / mcp / ui / plan / run / show / approve / reject / resume / kill / approver-add / dream` |

### The board

<p align="center"><img src="docs/assets/demo-ui.gif" alt="The board live: a run starts, its graph fills in, and each gate is approved from the page" width="820"></p>

<p align="center"><sub>A scripted-agent run, recorded from the real board in a real browser: the run appears, the graph fills in, and each of the three gates is approved from the page. Regenerate with <code>uv run --with playwright --with pillow python docs/demo/record_ui.py REPO</code> (needs the stack running).</sub></p>

![The dashboard: three runs live, each with its own graph](docs/assets/dashboard.png)

![The Graphtory board showing a finished run with a review failure and a loop back to build](docs/assets/ui.png)

<sub>`/` is a live overview of every run (live ones as full graphs, finished ones as a list); a run opens to its graph, where `?node=review` deep-links a selection. A waiting gate shows Approve and Reject. With gate authentication on, the browser computes the HMAC proof itself and the token never reaches the server. The screenshot is the real forced-review-fail run: the review failed once, the run looped back to `build`, then merged and verified. The built app is committed under `src/graphtory/ui_dist`; to change it, `cd ui && npm ci && npm run dev` (proxies `/api` to `graphtory ui`), then `npm run build`. The interface direction follows [unslop](https://github.com/heydamir/unslop) by Damir Sokolovsky (CC BY 4.0): quiet graphite chrome, one status dot, color only where something is live or failed.</sub>

## Quickstart

Requires Python 3.12+, [uv](https://docs.astral.sh/uv/) and the [Temporal CLI](https://docs.temporal.io/cli).

```bash
git clone https://github.com/adityak74/graphtory && cd graphtory
uv sync
uv run pytest -q                              # the whole suite, no services needed

temporal server start-dev                     # Temporal on localhost:7233
uv run graphtory worker                       # workflows + activities
uv run graphtory mcp                          # MCP server on 127.0.0.1:7801
uv run graphtory ui                           # live board on http://127.0.0.1:7802

uv run graphtory run --repo PATH --title "fix the failing test" \
    --test-cmd "pytest -q" --agent claude --solo
uv run graphtory plan --repo PATH --title "add feature X" --test-cmd "pytest -q" --out plan.json   # an agent designs the graph
uv run graphtory run --repo PATH --plan plan.json --solo                                              # run the plan you reviewed
uv run graphtory run --repo PATH --prompt "add feature X; it must ..." --test-cmd "pytest -q"           # free-text task: plan it and start (use - to read stdin)
uv run graphtory show RUN_ID                  # state, plan, PASS signals
uv run graphtory approve RUN_ID plan_gate --user bob
uv run graphtory approver-add bob            # optional: require a per-approver token on gates, resume and kill
uv run graphtory dream                       # morning report from the run history (read-only, proposes only)
```

- Use `--agent fake` to walk the whole graph without calling a model.
- The worker and MCP server must share the same `GRAPHTORY_HOME` / `GRAPHTORY_DB` (default `~/.graphtory`, `shared.db`), or agents will see an empty projection.
- The worker is versioned (deployment `graphtory`, build id = package version). On a fresh namespace, set that version as current before workflows run, for example `temporal worker deployment set-current-version --deployment-name graphtory --build-id <version> --yes`. Verified against Temporal CLI 1.10.

## Writing a plan

Plans are code, so they diff, review and test like code. The bug-fix template is the reference: it wires the nodes, the gates, the loop caps and the PASS signals, then the validator refuses to start anything malformed (`graphtory run` exits 2 before touching Temporal).

For feature work, `graphtory plan` has an agent design the graph in a throwaway clone of your repo, retries with the validator's complaints, and writes `plan.json` for you to read before `graphtory run --plan`. The planner chooses the shape and the prompts, never what runs on your machine: verify always runs only your `--test-cmd`, every node uses the agent you chose, and loop caps are clamped to 5.

## Status

**v0.1, early.** The bug-fix flow runs end to end against real activities, and the workflow, projection, activities, validator and CLI are covered by 258 tests. It has passed with real Claude on toy repos. Proven with a real model: a forced review failure; an unforced adversarial-review failure that looped back to build; an unforced verify failure (strict tests hidden from the agent) that looped back to build and then passed; and a planner-designed two-build plan run end to end. Each run used a live dev server and the versioned worker, with gates approved by hand or from the board. Not yet proven: loop caps and `resume` against a real model, three or more builds, and a long run. Feature work has started (`graphtory plan`); a board ships (`graphtory ui`): a live dashboard, and gates can be approved from it or the CLI. Dream mode has its first slice (`graphtory dream`, a read-only report); the optimizer, replay and auto-revert, and full apps, are next. See [SPEC.md](SPEC.md) for the design and the open gaps.

## Known limits

- Gate authentication is opt-in. `graphtory approver-add NAME` turns it on: approvals then carry an HMAC of the approver's token (per run, node and decision), and forged, borrowed or missing proofs are ignored. With no `approvers.json`, `--user` is honour-system. `resume` and `kill` carry the same proof (per run and per action), so with authentication on a forged or missing proof is ignored and logged. A `kill` from someone who is not an approver does nothing, so to stop everything without a token, stop the worker. Anyone who can reach Temporal can still terminate a workflow through its own API; put Temporal's auth in front of it.
- The Claude adapter runs Bash inside the SDK sandbox (writes only to the worktree, no network, no reads under your home directory), denies the file tools outside the worktree, and blanks host secrets (names containing TOKEN, KEY, SECRET, PASSW or CREDENTIAL, except the agent's own login) in the agent's environment. `uv run python scripts/sandbox_drill.py` has the agent try ten routes out and judges by what lands on disk; it passes on macOS (the first run found the environment leak, now fixed). Not tested on Linux: run the script there. The sandbox's own proxy credential (`CLOUDSDK_PROXY_PASSWORD`) is still visible inside the agent's shell. Other adapters bring their own isolation.
- `git add -A` commits whatever the agent writes to the worktree branch.
- The sandbox hides your home directory from the agent's Bash, but other host paths (for example `/private/tmp` and `/etc`) are still readable there. We hit this while running a benchmark: an agent listed a directory outside `$HOME` and read answer files kept in it. Keep anything the agent must not see under `$HOME`, or run the worker in a container.
- `kill` stops workflows at the next node boundary (stop the worker to hard-stop) but revokes creds immediately.
- The local MCP server (127.0.0.1:7801) and the board (127.0.0.1:7802) have no login. The board refuses any `Host` or `Origin` other than itself and its only write is approving or rejecting a waiting gate, which the workflow still checks (requester, and the HMAC proof when gate authentication is on). With it off, `--user` is honour-system on the board just as on the CLI. Anything that outputs say is shown to whoever can reach it.
- The projection is auxiliary; Temporal is authoritative.

## Contributing

Issues and PRs are welcome. Run `uv run pytest -q` before you push; every behaviour in the workflow has a test, and new ones should too.

The architecture diagram was drawn from the [Graphtory whiteboard](https://claude.ai/artifact/SSWyLKELi2GtZ21A1uQwtH); a vector copy is at [docs/assets/architecture.svg](docs/assets/architecture.svg).

## License

[MIT](LICENSE)

## Running on more than one machine

What works: Temporal is the shared coordinator, so workers on other hosts can poll the same namespace.
`--repo` may be a git URL (https, ssh, `file://`, or `user@host:path`); each worker keeps its own cached clone under
`$GRAPHTORY_HOME/repos/<hash>` (cloned on first use, `git fetch --prune` after). Each worker host sets `GRAPHTORY_MCP_URL`
to an MCP endpoint reachable from that host (the `mcp_url` run argument is only a fallback). Skills and SOUL are stored
content-addressed, and `graphtory skill-export DIR` / `skill-import DIR` copy them between hosts so a pinned plan finds
the same bytes everywhere.

What is not built: a networked projection store. The SQLite projection (`GRAPHTORY_DB`, default
`$GRAPHTORY_HOME/shared.db`) is per host. Pointing `GRAPHTORY_DB` at a shared path only works with WAL-safe file
semantics, which NFS does not provide, so do not. Recommended: one projection-writer host, with the other workers
sending events there through `record_event` on the control queue (the `--control-queue` run argument already exists).
The per-run MCP token secret (`mcp_secret`) and the approvers file are also per-host; the MCP server and workers that
talk to it must share the same `$GRAPHTORY_HOME/mcp_secret`. Merging still happens in whatever checkout the merging worker has.
