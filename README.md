# Graphtory

Agent task graphs: prep, work, verify, loop.

![Graphtory architecture](docs/assets/architecture.png)

Drawn from the Graphtory whiteboard. Vector copy: [docs/assets/architecture.svg](docs/assets/architecture.svg).

## Running

```bash
temporal server start-dev                     # Temporal dev server on localhost:7233
graphtory worker                              # runs workflows + activities
graphtory mcp                                 # MCP server on 127.0.0.1:7801
graphtory run --repo PATH --title "fix X" --test-cmd "pytest -q" [--agent claude] [--solo]
graphtory show RUN_ID                         # state, plan, PASS signals
graphtory approve RUN_ID plan_gate --user bob # also: reject --reason, resume
graphtory kill                                # stop all runs, revoke deploy-creds
```

- The worker and the MCP server must share the same `GRAPHTORY_HOME` / `GRAPHTORY_DB` (default `~/.graphtory`, `shared.db`), or agents will see an empty projection.
- The worker is versioned (deployment `graphtory`, build id = package version). On a fresh namespace the deployment version must be set as current before workflows run, e.g. `temporal worker deployment set-current-version --deployment-name graphtory --build-id <version>`. Not verified: the `temporal` CLI was not available when this was written, so check the command against `temporal worker deployment --help`.

## Known limits

- Gate identity is unauthenticated: `--user` is honour-system.
- The sandbox is a convention, not a boundary: an agent with Bash can reach the host.
- `git add -A` commits whatever the agent writes to the worktree branch.
- `kill` stops workflows at the next node boundary (stop the worker to hard-stop) but revokes creds immediately.
- The local MCP server on 127.0.0.1:7801 is unauthenticated.
- The projection is auxiliary; Temporal is authoritative.

See [SPEC.md](SPEC.md).
