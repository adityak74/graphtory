# Running Graphtory on a local model

Graphtory's Claude adapter runs the Claude Code harness. That harness talks to anything that serves the Anthropic Messages API, so a local server such as [oMLX](https://github.com/jundot/omlx) works with environment variables and nothing else. Every node (proposal, context, build, review, adversarial review, PR) then runs on your model.

Tested with Qwen4-35B-A3B-4bit on oMLX 0.8.6 (Apple Silicon, remote over the LAN).

## Setup

Set these in the shell that starts `graphtory worker`. The worker, and every `claude` process it spawns, inherits them. The agent env filter already passes `ANTHROPIC_*` and `CLAUDE_CODE_*`.

```bash
export ANTHROPIC_BASE_URL=http://HOST:8000          # your oMLX server
export ANTHROPIC_API_KEY=...                        # its API key
export ANTHROPIC_MODEL=Qwen4-35B-A3B-4bit           # the model id from GET /v1/models
export ANTHROPIC_DEFAULT_SONNET_MODEL=$ANTHROPIC_MODEL
export ANTHROPIC_DEFAULT_HAIKU_MODEL=$ANTHROPIC_MODEL    # the harness makes small side calls on the haiku tier
export ANTHROPIC_DEFAULT_OPUS_MODEL=$ANTHROPIC_MODEL

# bounds for a model that can stall or ramble (see below)
export GRAPHTORY_NODE_TIMEOUT_S=3600
export CLAUDE_CODE_MAX_OUTPUT_TOKENS=32000
export CLAUDE_CODE_AUTO_COMPACT_WINDOW=160000
export CLAUDE_CODE_EXTRA_BODY='{"thinking":{"type":"enabled","budget_tokens":4096}}'
export GRAPHTORY_MAX_MODEL_CALLS=1

uv run graphtory worker
uv run graphtory run --repo PATH --title "fix the failing test" --test-cmd "pytest -q" --agent claude --solo
```

`omlx launch claude` is not needed. It opens an interactive session, while Graphtory starts the agent itself for each node.

The `usd` cost Graphtory records is Claude list pricing applied to your local token counts. It is not money spent; leave `GRAPHTORY_RUN_BUDGET_USD` and `GRAPHTORY_NODE_BUDGET_USD` unset, or they will count that figure.

## The three bounds

| Variable | What it bounds | Default | Local advice |
|---|---|---|---|
| `GRAPHTORY_NODE_TIMEOUT_S` | One agent call (a whole node's model session), at most 14400 | 1800 | 3600 for a real repo (600 suits a toy) |
| `CLAUDE_CODE_MAX_OUTPUT_TOKENS` | One model reply | the harness's own | 32000 |
| `GRAPHTORY_MAX_MODEL_CALLS` | Concurrent agent calls per worker process | 8 | 1 for one GPU (see below) |

A local model sometimes stalls or rambles. In our first multi-run attempt, a single request held the one model for about 6.5 minutes, then reported about 30k completion tokens, and the other runs queued behind it. Without a timeout the adapter would wait forever. With one, the call ends and the node raises `RateLimited`: the workflow waits on a durable timer, retries **the same node** (no loop back to build), and pauses for a human after 6 waits. The retry starts the node from scratch: the agent keeps no memory of the cut-off session. On a large repo (SWE-bench Lite instances) a single `build` ran over 40 minutes, so a 600 or 1500 s limit restarted it again and again, and an 8000-token reply cap ended one after 42 minutes. Size both limits for your slowest node, not for a stall.

Set `CLAUDE_CODE_AUTO_COMPACT_WINDOW` too. The harness does not know a local model's limit: one session reached 244k tokens without compacting, and oMLX (35B model, 58 GB cap) aborted the request with `process memory limit exceeded`. oMLX sends that as ordinary reply text, so the adapter looks for it and retries the node. The harness subtracts the output cap from this window: at 100000 (with 32000 for output) it compacted at about 68k, five times in one node, which never finished. 160000 compacts near 128k.

Cap the model's thinking with `CLAUDE_CODE_EXTRA_BODY`. Qwen4-35B can loop inside its thinking until the reply cap: in one `build` node, 6 of 36 replies each spent 32000 tokens on mostly repeated lines, about 45 of its 60 minutes, and it edited nothing. Claude Code sends `adaptive` thinking for a model it does not know, ignoring the SDK's budget and `MAX_THINKING_TOKENS`, so the budget has to go in the extra request body. oMLX honors it.

The cap on concurrent calls is per worker process. Two workers on one machine each get their own cap.

## What we measured

One bug-fix run (`scripts/local_bench.py`, toy repo, 1 slot, nothing else running): **517 s wall, all 11 nodes passed, no retries.** Seconds per node:

| proposal | context | build | review | adversarial review | pr | gates, merge, verify |
|---|---|---|---|---|---|---|
| 68 | 70 | 100 | 70 | 115 | 92 | under 1 each |

The slowest node was 115 s, which is why 600 s leaves room while still catching a stall.

Server-side (oMLX's own counters): the model held about 33.8 GB, 83% of prompt tokens were cache hits, and the averages were about 700 tokens/s for prefill and 64-69 tokens/s for generation.

## Running several runs at once on one box

We tried three runs at the same time against one model server, two ways. Neither beat running them one after another (3 x 517 s, about 26 min):

| Setup | Result |
|---|---|
| 3 runs, `GRAPHTORY_MAX_MODEL_CALLS=1`, 300 s timeout | one run merged (about 36 min); the other two kept timing out and looping |
| 3 runs, `GRAPHTORY_MAX_MODEL_CALLS=3`, 600 s timeout | one run merged in 21.5 min (alone: 8.6 min); after 30 min the other two had not finished, each stuck in repeated 600 s timeouts; stopped there |

On a single run, no node came near a timeout (0 of about 20 model nodes). With three runs, about 8 of about 35 hit one. We did not establish why: overlap may make a stall more likely, or it may be chance. So on one machine we recommend `GRAPHTORY_MAX_MODEL_CALLS=1` and one run at a time. We have not tried more than one model server; if you want more parallel agents, that is the direction to test, not more slots on one server.

When a call does time out, the retry handles it: the same node is tried again after a back-off, up to 6 times, and then the run pauses for a human (`graphtory resume`). In both experiments every timeout was retried this way and none looped a run back to build.

## Measure your own box

```bash
BENCH_N=3 GRAPHTORY_MAX_MODEL_CALLS=3 uv run python scripts/local_bench.py
```

It starts a throwaway Temporal dev server and worker, runs N bug-fix graphs on separate toy repos at once, approves every gate, and prints wall time, whether each repo got fixed, and the seconds each node took (`node_finished` events now carry `secs`). Needs the `temporal` CLI and the variables above.

## Known limits

- Tested on one model (Qwen4-35B-A3B-4bit) and one task (a one-line bug fix). Harder tasks are untested.
- Local models still stall occasionally (with three runs sharing one slot and a 300 s cap, 4 of roughly 20 model nodes ran to the cap). The retry handles it, but a stall is minutes lost.
- The `opencode`, `agy` and `codex` adapters keep their own timeout behaviour: a timeout fails the node. Only the Claude adapter retries.
- The Claude adapter's sandbox was only verified on macOS.
