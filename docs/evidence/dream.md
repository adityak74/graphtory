# Dream mode evidence (2026-11-25)

Setup: `scripts/dream_evidence.py` runs 12 real `TaskWorkflow` executions in the Temporal test environment. Nodes are stubs and
the rejection reasons at `team_review` are written by hand, so this shows the pipeline works end to end, not that it helps
real teams. The model calls (`--mine`, `--propose`) were real `claude` runs on those recorded events.

## Idea 9: rejection mining (`graphtory dream --mine`)
- Training runs (9) held 8 rejection reasons, mostly "missing type hints" in several wordings; held-out runs (3) held one
  ("type annotations missing"). The model saw only the training reasons.
- Claude returned two ops (a `mypy --strict` + `ruff` signal on `verify`, and a `quality_review` node that loops back to
  `build`, cap 2) and triggers `type, hints, docstring, tests`.
- `--candidate`: `needs_human_gate`, tighten-only, triggers recur in 1 held-out rejection.
- `--adopt --user eve` (not an approver): refused. `--adopt --user bob` (approver, signed): adopted as `05669f31194d7145`.
- 3 later clean runs: `--confirm` -> `confirmed: live score 0.0 vs baseline 13.3`.
- Instead 3 later runs with 3 rejections each: `--confirm` -> `reverted: live score 60.0 is worse than baseline 13.3`, edit off.

## Idea 7: optimizer (`graphtory dream --propose`)
- Claude proposed one `set_prompt` edit on `build` (a checklist drawn from what `team_review` sends back).
- `--candidate`: `rejected, held-out score did not strictly improve (10.0 -> 10.0)`. The offline simulator cannot see what a
  changed prompt would do, so a prompt-only edit can never score as an improvement there. Such edits need live confirmation
  (`--adopt` with a named user, then `--confirm`), which is a human decision today.
