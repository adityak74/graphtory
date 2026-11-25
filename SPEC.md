# Graphtory spec

Agent task graphs: prep, work, verify, loop.

Source: the [Graphtory whiteboard](https://claude.ai/artifact/SSWyLKELi2GtZ21A1uQwtH).

## Overview

Prep → Work (any agent / model) → Verification (QA / monitor) → PASS (signals + sign-off). Anything that fails verification becomes a follow-up task.

## 1. Prep

1. **Task**: intake from CLI, GitHub or Slack
2. **Write proposal**: feature or app spec; output is a prompt
3. **Assemble context**: shared SQLite + the agent's own SQLite + repo
4. **Plan as code**: compiled to a JSON plan + per-task PASS signals
5. **Validate plan**: schema, locked judge nodes, signals set
6. **Approve plan**: human gate on the plan + PASS signals (rejection goes back to proposal)

## 2. Agentic work

Any agent, model or provider per node. Sandboxed worktree per run. Loop until approved.

1. **Build**: tests first, then code
2. **Review**: against the proposal
3. **Adversarial review**
4. **PR**: code change
5. **Team review**: teammates + agent reviewers
6. **Changes requested?** yes → loop back to Build (capped); no → post work

## 3. Post work

1. **Approve merge**: team gate
2. **Merge**
3. **Approve deploy**: human gate
4. **Deploy**: scoped creds
5. **Monitor** → on alert, **Rollback** and open a follow-up task
6. **Verify**: runs code; per-task PASS signals, flaky-test check (re-check loop)
7. **PASS**: signals met + sign-off

## Shared state

- **Shared SQLite**: auxiliary projection of Temporal events. Holds plan + node state, status events, shared facts, review findings, handoffs between agents. The UI reads from here. Accessed only via the MCP server; rebuilt from Temporal if it drifts.
- **Agent SQLite**: each agent's private notes, via the MCP server only.
- **Graphtory UI**: live task graphs.
- **Kill switch**: stop all runs + dreams, revoke deploy creds.

## Design notes

- Spec is unopinionated; Python reference runner on Temporal
- Temporal events are the source of truth; SQLite is an auxiliary projection
- LLM steps cached, retries idempotent; all I/O in activities
- JSON plan; nodes added at runtime via signals
- Cap hit (incl. SDK credit): pause and notify
- Dream mode improves and compacts memory when idle
- Worker versioning; sandboxed runs, scoped secrets

## Decisions (v1)

- **Goal:** build features and full working apps (a bug fix is the first milestone)
- **Spec first, unopinionated:** users pick agents, model families and providers per node
- **Python reference runner on Temporal:** Temporal events are the source of truth; SQLite is auxiliary
- **Team mode:** PR approvals come from other team members
- **Validator runs code:** executes tests, verifies and judges; judge-class and locked
- **Judge or self changes:** shown to the user as a proposed improvement; accept to integrate, else skip
- **Memory only via MCP server;** sandboxes never touch SQLite files
- **Post-deploy signal:** defined per task at runtime
- **Worker versioning from day one;** only judge-class plugins hold credentials

## Gaps to close

1. **Task intake**: CLI, GitHub issues or Slack? Pick the first trigger.
2. **Flaky tests**: detect and quarantine them before they become signals.
3. **Milestone path**: bug fix, then feature, then full app. A milestone is done when a real model completes it on a repo it has not seen, with checks it cannot read:
   - **Bug fix** (proven): a vague report, strict tests held outside the worktree; verify fails first time, the run loops back to build, and verify passes.
   - **Feature** (proven on a toy repo): a planner-designed graph with two or more builds merges, every build commits separately, and the merged repo passes tests that cover the whole request.
   - **Full app** (not proven): from a one-paragraph brief, a planner-designed graph builds an app that starts, serves its main flow and passes an acceptance suite the agent never saw, with no human edit between plan approval and merge. Needs three or more builds and a long run first.
4. **Team gates**: route each approval to the right teammate; define solo-mode fallback.
5. **Self-set PASS**: the planner defines per-task signals, so plan approval must check them.
6. **Memory schema**: fact, source run, evidence, confidence, superseded_by. Decide who may write facts.

## Dream mode

_Built so far: `graphtory dream` (steps 1 and 7), a read-only morning report that proposes and changes nothing. Steps 2 to 6 need a locked score to judge a change against, so they are not built._

Self-improvement while idle (overnight); yields to real work.

1. **Dream mode wakes**: work idle or overnight; gathers signals (gates, loops + cost, outcomes, findings)
2. **Offline optimizer**: proposes notes, prompts, templates, models; compacts memory
3. **Snapshot replay**: sandbox, held-out + rotating sets; locked score, quality first
4. **Regression?** yes → **Auto-revert** and notify; no → continue
5. **Touches a judge?** yes → **Approve change** (human gate, queued for morning review); no → continue
6. **Confirm on live tasks**
7. **Ship, versioned** + morning report; keep learning

## Plugin factory

Small core (graph, events, gates); everything else is a plugin (Python entry points).

| Plugin kind | Examples |
|---|---|
| Agent adapters | Claude Agent SDK, Codex SDK, ACP; each declares capabilities |
| Node types | review, verify, deploy, custom steps; one node contract |
| Planners + templates | runtime planner or a fixed bug-fix template |
| Verifiers | tests, lint, types, LLM judges, canary checks |
| Memory backends | SQLite by default; Postgres or vector store later |
| Gates + notifiers | approve from UI, Slack, email or phone |
| Task intake | CLI, GitHub issues, Slack |
| Dream scorers + optimizers | judge-class: changing one needs owner approval |

## Dynamically Programmed Agents

Graphs and nodes written as code.

**Plan path:** Plan as code (planner writes the graph in a Python DSL) → Compile (to the JSON plan, the spec contract) → Validate (schema + required review and verify nodes) → Approve plan (human gate) → Run on Temporal (Python reference runner).

**Program-node loop:** Program node (agent writes Python against the typed Graphtory API) → Static check (imports, APIs, budget, required events) → Sandbox run (no network by default; every call recorded) → Skills library (programs that keep passing) → Dream mode promotes skills into node templates or plugins → back to Program node.
