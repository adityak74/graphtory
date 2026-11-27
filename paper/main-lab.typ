#import "@preview/arkheion:0.1.1": arkheion, arkheion-appendices

#show: arkheion.with(
  title: "Graphtory: Externalizing Control Flow for Reliable Oversight of Coding Agents",
  authors: ((name: "Aditya Karnam Gururaj Rao", email: "akarnam37@gmail.com", affiliation: "Independent"),),
  abstract: [
    As coding agents take on longer tasks, oversight increasingly collapses onto a single surface: the agent's own report that the work is done. We study a simple remedy, moving control flow out of the model. *Graphtory* is an open-source runner in which a task is a validated graph, and the agent only does work inside its nodes. The graph, not the agent, decides what runs next, which checks must pass, which steps need a human, and how often a failure may send work backwards. Plans are JSON contracts compiled from a Python DSL and checked by a validator that refuses any path around build, review, verify or the human gates. A durable workflow engine (Temporal) executes them. Verification runs commands the user chose, on the host, in the run's worktree. Loops are capped, and a cap pauses the run and notifies a human. Every human decision, including `resume` and `kill`, carries a per-approver HMAC that is bound to the visit it was issued for.

    We report four case studies with a real model on toy repositories, including one in which verification failed on checks the agent could not read, the graph returned work to build, and verification then passed. We also red-team the system, and this is where most of what we learned came from: five defects surfaced only under adversarial testing, namely a validator hole, an agent-sandbox environment leak, a replayable approval proof, a validator that did not require the human gates, and a validator that did not range-check loop caps. Against a battery of 22 hostile plans, 6 were accepted as unsafe before hardening and none after. Over 18,000 fuzzed plans, the unhardened validator made 1,164 false accepts against an independent oracle and the hardened one made none. We also describe an idle-time self-improvement loop ("dream mode") that is implemented end to end but has only been exercised on stub runs. The evidence is small, anecdotal and unaccompanied by a baseline, most individual mechanisms have precedent (Section 6), and we make no claim about success rates, cost or benchmark performance.

    *Code:* #link("https://github.com/adityak74/graphtory")[github.com/adityak74/graphtory]
  ],
  keywords: ("coding agents", "oversight", "workflow orchestration", "verification", "human-in-the-loop", "durable execution"),
  date: "November 2026",
)

= Introduction <intro>

Coding agents are now asked to work for long stretches with little supervision, and the cost of reviewing their output grows faster than the cost of producing it. In practice, review concentrates on the agent's own statement of completion. That statement is unreliable: an agent can fix a bug and report success while the tests still fail, loop without bound on one stubborn step, spend a budget on a dead end, or approve its own work. Most agent frameworks leave the control flow inside the model's conversation, so the same system that does the work also decides what to do next and when to stop.

We take the opposite design position. *The agent should do the work and nothing else.* In Graphtory the agent runs inside a node. A graph decides which node runs next, which checks must pass, which steps need a human, and how many times a failure may send work backwards. The agent is replaceable per node, and the graph is not something it can edit.

We do not claim that any single mechanism here is new. @related lists the closest prior work, and several recent systems share large parts of this design. Our contribution is a concrete, tested combination and an account of how it failed under attack.

*Contributions.*

+ *A runner that externalizes control flow.* It combines a validated plan contract, user-chosen host-side verification, capped loop-backs that pause for a human, and per-approver HMAC gates that also cover `resume` and `kill`, on a durable workflow engine (@system).
+ *Adversarial evaluation with before-and-after measurements.* Five defects found by trying to break the system, a hostile-plan battery, and a mutation fuzzer checked against an independent oracle (@defects, @measure).
+ *Four case studies with a real model,* including a run where an unforced verification failure returned work to build (@runs-section).
+ *Skills.* Named, hash-pinned instruction bundles that change an agent's behavior per node while judge nodes take none (@skills). They are built and tested, and their effect on results is not measured.
+ *An implemented but weakly evidenced self-improvement loop.* Dream mode proposes graph edits, gates them on held-out recorded runs against a locked score, requires signed approval for anything that touches a judge, and confirms or reverts on live runs (@dream).

*Summary of findings.*

- Under adversarial testing the system was not safe on first implementation. The first validator let a plan end `pass` with no verify, the sandbox leaked an API key through the environment, and an approval proof could be replayed at a later visit. All were fixed and have regression tests.
- After hardening, the validator accepted none of the 18,000 fuzzed plans that an independent oracle judged unsafe, down from 1,164. The oracle is our own formulation, so this is evidence against some failure classes, not a proof.
- With a real model, the loop-back path worked without being forced, once.
- The guards are cheap. Validating a plan takes about 21 µs and an HMAC proof about 0.6 µs, negligible beside a model call.

*Scope.* Graphtory is v0.1. The code, tests and the board shown in @ui are at https://github.com/adityak74/graphtory, and this paper describes release 0.1.1 (240 tests). It installs with `uv tool install graphtory` (version 0.1.1 on PyPI), and the announcement is at https://adityakarnam.com/graphtory/.

= Threat model and design principles <threat>

We consider three failure sources. The first is the *agent itself*, which may be wrong, overconfident, or adversarially steered by text in the task. The second is the *planner*, an agent that designs the graph and may therefore be steered into designing a graph that weakens its own checks. The third is a *careless or impersonating approver*, including an agent acting through a human's account. We do not defend against an operator who controls the host or can reach the workflow engine directly.

Four principles follow.

+ *The agent never judges its own completion.* Verification runs on the host, outside the agent's process, with commands the user chose.
+ *The planner chooses shape, not authority.* Anything that decides what runs on the host, which agent runs, which model runs, and how many loops are allowed is overwritten after planning.
+ *Every human decision is attributable and single-use.* A decision is bound to a run, an action and a visit.
+ *Loops end in a person.* A cap does not fail the run silently. It pauses and notifies.

= System <system>

#figure(
  placement: auto,
  {
    set text(size: 8.5pt)
    let b(t, fill: luma(246)) = box(width: 100%, inset: 6pt, radius: 3pt, stroke: 0.6pt + luma(120), fill: fill, align(center, t))
    let row(..xs) = grid(columns: (1fr, auto, 1fr, auto, 1fr, auto, 1fr), column-gutter: 5pt, align: horizon, ..xs)
    row(b[Task and repository], [→], b[Plan: Python DSL compiled to a JSON contract], [→], b[Validator: path, gate and loop rules], [→], b[Human gate: approve the plan])
    v(7pt)
    row(b[Build and review nodes (agent in a sandbox)], [→], b[Gates: approve, reject, or loop back (capped)], [→], b[Verify: host commands, locked judge], [→], b[Merge, then verify the merged tree])
    v(7pt)
    b(fill: rgb("#e8f1fb"))[A Temporal workflow executes every node. Each event is written to a rebuildable SQLite projection that the board and the MCP server read.]
  },
  caption: [Graphtory overview. The plan is the contract. The workflow, not the agent, decides what runs next and when a run may pass.],
) <arch>

== The plan as a contract <s-plan>

A plan is a list of nodes and edges. Nodes have a kind (`proposal`, `context`, `plan_gate`, `build`, `review`, `adversarial_review`, `pr`, `team_review`, `merge_gate`, `merge`, `verify`, `custom`, and deploy kinds), an optional agent and prompt, and for `verify` a list of signals. A signal is a shell command with a timeout. An edge has a condition (`always`, `pass`, `fail`, `approved`, `rejected`) and an optional `max_loops`; an edge with `max_loops` is a loop-back edge. Plans are written as code in a small DSL and compiled to JSON, so they diff and review like code. A human approves the plan at the first gate before anything else runs.

== The validator <s-validator>

The validator is a pure function over the plan. It enforces unique node ids, edges that reference known nodes, at least one review and one verify node, verify nodes that are judge, locked and carry signals, exactly one entry node, `plan_gate` as the first gate reachable from the entry, and a `max_loops` on every back edge (found by depth-first search). Two further rules came from a defect described in @defects. Every node other than `verify` must have a forward edge on its success path, so a "pass" cannot end a run anywhere except at verify. And with all `build` nodes removed, and again with all `review`, `team_review` or `merge_gate` nodes removed, `verify` must be unreachable from the entry, so build, review and the two human gates cannot be routed around. A deploy node must be unreachable with the deploy gate removed. Every `max_loops` must lie between 1 and 5, and the planner clamps it into that range.

== Execution on a durable workflow <s-exec>

The runner is a Temporal workflow @temporal. Routing is deliberately simple. After a node finishes with a status, the first outgoing edge whose condition equals the status is taken. An `always` edge matches every status except `rejected`, so a rejected gate with no `rejected` edge ends the run. If no edge matches, the run ends, and it passes only if the last status was `pass` or `approved`. All input and output happens in activities. Model calls are cached by (run, node, visit), so a retry or a worker restart does not pay for the same step twice. An infrastructure failure ends the run and never follows a loop-back edge. Every workflow event is written to a SQLite projection that is rebuildable from Temporal and that the board and the MCP server @mcp read; Temporal remains authoritative.

*Moving verification off the agent machine.* When many runs share one machine, test suites compete for CPU and disk. `verify` can therefore be sent elsewhere, three ways, all optional. (1) `graphtory worker --max-activities N` caps how many activities one worker runs at once, so the rest wait in Temporal's queue. (2) `graphtory run --build-queue Q` sends `verify` to its own task queue, served by `graphtory worker --queue Q --activities-only` on other machines or containers. When `GRAPHTORY_REMOTE` names a git URL both sides can reach, the agent worker pushes each run's branch there after every node. A pool worker with no local checkout fetches the branch into a cached bare clone, verifies a detached checkout, and deletes it. (3) With `GRAPHTORY_CI_CMD` set, each signal goes to an outside CI instead: the hook receives the run, branch, signal id and command in its environment, and exit status zero means pass. A GitHub Actions script and workflow ship as an example. The trust rule is unchanged, since the checks still run outside the agent and with the user's command, but it moves to the CI: the workflow definition must live on the default branch, because a workflow file on the agent's branch could be edited to pass. The agent's own turns, and any builds the agent runs inside them, stay on the agent machine, and `merge` is still a local git merge.


*Capped loops.* A loop-back edge counts its uses per edge. When the count passes `max_loops` the run pauses, a notification activity runs, and the run waits for `resume`. A planner may not choose a cap above five.

== Verification the agent cannot influence <s-verify>

A `verify` node runs its signals as shell commands in the run's git worktree, on the host, outside the agent's process. The command comes from the user, never from the planner. A signal that fails is rerun twice. If a rerun passes, the result is marked flaky but still counts as failed. Verify nodes are locked and judge-class, so a plan cannot weaken them.

== Gates and authentication <s-gates>

Gates are `plan_gate`, `team_review`, `merge_gate` and deploy gates. A decision is a signal to the workflow. `team_review` and `merge_gate` refuse a decision from the run's requester unless the run is marked solo. Authentication is opt-in: `graphtory approver-add NAME` writes a token file and turns it on. A decision then carries $"HMAC-SHA256"("token", "run" | "node" | "decision" | n)$, where $n$ counts how many times that gate has opened (for `resume`, how many times the run has paused), and the workflow verifies it in an activity. Forged, borrowed or missing proofs are ignored and logged as `gate_ignored`. The board computes the proof in the browser with WebCrypto, so the token never reaches the server. `resume` and `kill` use the same scheme with node `-` and the action as the decision, so a proof is bound to one run, one action and one visit. Two limits apply: `kill` uses $n = 0$ and so is not bound to a visit, and the reason text of a rejection is not covered by the proof. Anyone who can reach Temporal directly can still terminate a workflow through its own API.

== The agent sandbox <s-sandbox>

The Claude adapter runs the agent's shell inside the SDK sandbox (writes only to the worktree, no network, home directory unreadable), denies the file tools outside the worktree with a pre-tool hook, and overrides secret-named environment variables with empty strings. @defects explains why the last step exists.

== The planner <s-planner>

For feature work an agent designs the graph in a throwaway clone of the repository and replies with JSON. The reply is validated and, on failure, the validator's complaints are fed back for up to three tries. Afterwards `tighten` overwrites everything the planner must not choose: it clears signals, clears the model and endpoint, sets every agent node to the agent the user selected, gives `verify` only the user's test command, and clamps loop caps. The planner chooses shape and prompts, not what runs on the host. The task is free text: `graphtory run --prompt TEXT --test-cmd CMD` (or `--prompt -` for standard input) passes the whole prompt to the planner as the task, uses its first line as the title, validates the result and starts the run, and the plan gate still waits for a human. Task intake from an issue tracker or a chat is not built (@limits).

#figure(
  placement: auto,
  image("figures/ui.png", width: 90%),
  caption: [The board on a finished run: the graph with a loop-back from review to build, the selected node's output, and (below the fold) the sortable event table.],
) <ui>

== Dream mode <dream>

Dream mode is a design for self-improvement while the system is idle (@dreamfig). It wakes when work is idle, gathers signals from run history (gate decisions, loops and cost, outcomes, review findings), and an offline optimizer proposes changes to notes, prompts, templates and models, and compacts memory. Each proposal is replayed in a sandbox on held-out and rotating tasks against a locked score. A change that touches a judge, for example a scorer or a verify node, goes to a human gate and waits for morning review. Anything else ships versioned with a morning report, is confirmed on live tasks, and is reverted automatically with a notification if it regresses. Judge-class changes are always human-approved, so the optimizer cannot loosen the checks that grade it. Related designs let a change tighten automatically but need a human to loosen @soni2026release, require an operator signature to widen authority @qin2026governed, or version, test and roll back loop policies @wang2026openloop.

*Implemented.* The steps above exist as commands, and have been exercised on stub-run evidence only. `graphtory dream` reads the run history and prints a report: outcomes, nodes that send work back, first-try verify failures, gate decisions that were ignored, pauses, and proposals. The locked score is a frozen function of a run's events (first-try verify pass, loop-backs, ignored gate decisions, pauses, with a never-passed run scored worst), and a test fails if its weights or source change without a recorded fingerprint being updated. `graphtory dream --candidate FILE` evaluates a hand-written change to the bug-fix template against held-out recorded runs only (about a third, chosen by a hash of the run id) with a deterministic simulator that re-walks each recorded node outcome through the changed graph. A change that touches verify, review, a gate, a node with signals or the score is classed as judge-class and returns "needs a human gate" even if it would improve the score. Any other change ships only if the plan still validates and the held-out score strictly improves. The verdict is an estimate: the simulator cannot see what a changed prompt would produce, so prompt edits never move the score. It was tested on fabricated histories, not on real runs.

*Optimizer, adoption and rejection mining.* `graphtory dream --propose` asks a model for at most three edits as data (a fixed set of operations, never code); a reply that is not valid is retried with the reason. `--adopt` adds an edit to a versioned store that is applied on top of the template: a "ship" verdict adopts alone, a judge-class one only with a named user and, when authentication is on, an HMAC proof over that exact candidate. `--confirm` compares the real score of runs that started after adoption with the baseline before it, and switches the edit off if they are worse (`--revert` does it by hand). `graphtory dream --mine` turns the reasons humans gave when they rejected work at a gate into a candidate that may only add a verify signal, add a review node or lower a loop cap. The model sees only the training runs. A candidate must still validate, and its trigger words must recur in the rejections of the held-out runs; it is never auto-shipped, so a human signs it. The guarantee is narrower than it sounds: recurrence of a complaint in held-out runs is evidence the rule is not about one run, not that the new check would have caught the problem.

*Evidence.* On 12 real workflow executions in the Temporal test environment (stub nodes, rejection reasons written by hand), a real model mined a `mypy`-plus-`ruff` signal and a checklist review node from the training rejections; the replay gate found its triggers in one of the three held-out rejections; an unregistered user was refused and a registered approver adopted it; three later clean runs confirmed it and three later runs with more rejections reverted it. The same model's `--propose` edit to a build prompt was rejected by the gate because the simulator cannot see prompt effects. The transcript is in `docs/evidence/dream.md`. This shows that the pipeline works, not that it improves real teams.

#figure(
  placement: auto,
  image("figures/dream.png", width: 100%),
  caption: [Dream mode as specified. The score, replay gate, optimizer, adoption, live confirmation, auto-revert and rejection mining are implemented as commands; running them on idle and on real teams' runs is not.],
) <dreamfig>

== Skills: same agent, different behavior <skills>

An agent stays the same across nodes, and a *skill* changes how it behaves at one of them. A skill is a markdown file in `{home}/skills/NAME.md`; the directory is the library, and the user's own files are the allowlist (`graphtory skill-add NAME FILE`, `skill-list`). A node carries a `skills` list of (name, sha256) pairs, and the runner puts each skill's text in front of the node's prompt. Skills are text only: they add no tools, permissions or commands. Four rules keep them inside the design principles of @threat.

+ *The planner picks names, not authority.* `tighten` keeps only skills that exist in the library, once each and at most three per node, and sets the sha itself from the library, so a forged sha is overwritten. The planner is shown the library's names and first lines and is told which node kinds may take a skill.
+ *Skills are pinned at approval.* The plan stores the sha of the text the human approved at the plan gate. If a skill file changes afterwards, the node returns `fail` with "skill changed since the plan was approved" and the agent never runs. The sha is part of the node's cache key, so an edited skill is never served from an old result.
+ *Judge nodes take no skills.* The validator refuses a skill on `review`, `adversarial_review`, `verify`, any gate, or `merge`, and refuses a skill without a sha.
+ *Skills are not verified by the system.* A skill is instructions to a model, so what it makes the agent do is checked only by the same verify and review nodes as the prompt. They shape the work; they do not change who decides it is done.

*An optional soul.* A file `{home}/SOUL.md` (up to 8,000 characters) is a standing description of how every agent should behave, such as tone, values and habits. It is optional, and with no file nothing changes. When a plan is pinned, `graphtory plan` and `graphtory run` write the file's sha onto every node that runs a model (not gates, `merge` or `verify`), overwriting anything the planner wrote. The runner puts the text first in the prompt. As with skills, a changed or missing file fails the node before the agent runs, and the sha is part of the cache key. Judge nodes receive the soul, because it describes who the agent is, not what it may decide; it does not change what verify runs or who approves. A soul that says "approve everything" would still not pass a gate, but it can make a reviewer less critical, which only the verify and human gates catch. The pin is taken when the run starts, so a plan file written earlier is re-pinned to the current soul at that point.

*Evidence.* Eight tests cover pinning, the soul (unknown, duplicate, over-limit and forged-sha entries are dropped), refusing a changed skill, the validator rules for each judge kind, the planner path with a scripted reply that tries to attach skills to every node, the run-time activity (the agent receives the skill text, and a changed skill is refused before the agent runs) and the two commands. With a real model, `graphtory plan` was run on a toy repository with a two-skill library (`test-first`, `minimal-diff`). The planner attached both to `build`, none to any of the ten other nodes, and each carried the library's sha. This shows the mechanism works, not that a skill improves results: we did not measure whether a skill changes pass rates, which would need a baseline run per skill. Dream mode could treat a skill as another edit, scored by live confirmation rather than by the replay simulator that cannot see prompt effects, but that path is not built.

== Dynamic graphs and program nodes <dynamic>

Graphs are already written as code: a planner writes the graph in the Python DSL, it compiles to the JSON plan, the validator checks it, a human approves it, and the runner executes it (@dynfig, top row). That path is built, and @s-planner describes the planner.

The specification goes further and lets a node itself be written as code. A *program node* has the agent write a Python program against a typed Graphtory API. A static check validates imports, API use, budget and required events. The program then runs in a sandbox with no network by default, and every call is recorded. Programs that keep passing enter a library of promoted programs, and dream mode promotes them into node templates or plugins, which closes the loop (@dynfig, bottom row). The graph can also grow at run time, since the design lets nodes be added through signals while the contract and the locked judge nodes stay fixed. Only the plan path is built: program nodes, the static check, the library of promoted programs and promotion by dream mode are specified and not built, and nothing in @eval exercises them.

#figure(
  placement: auto,
  image("figures/dynamic.png", width: 100%),
  caption: [Dynamically programmed agents as specified. The top row is implemented. The program-node loop (bottom row) is not.],
) <dynfig>

== Implementation

Graphtory is Python 3.12 with about 3,200 lines of source and 3,750 lines of tests (240 tests). The runner uses the Temporal Python SDK. The board is a React application served by a stdlib HTTP server over the projection. Its one write is approving or rejecting a waiting gate, protected by a host check, an origin check and a body limit. Agents are plugins behind one small contract; a scripted agent is used in tests and a Claude adapter ships. The command line covers `worker`, `mcp`, `ui`, `plan`, `run`, `show`, `approve`, `reject`, `resume`, `kill`, `approver-add`, `skill-add`, `skill-list` and `dream`.

= Evaluation <eval>

We ran a real model (Claude, through the Agent SDK) on toy repositories, with a live Temporal server, the versioned worker, and gates approved from the command line or the board. These are case studies, not an experiment: each is a single run, we wrote the tasks and the hidden checks, and there is no baseline.

== Case studies with a real model <runs-section>

#figure(
  table(
    columns: (auto, 1fr, 1fr),
    align: (left, left, left),
    stroke: 0.5pt,
    [*Run*], [*Setup*], [*What happened*],
    [R1], [Bug fix on a toy repo (`merge_intervals`); the review prompt was told to fail the first time.], [Review failed, build re-ran with the review's feedback, then the run merged and verify passed. The loop was forced.],
    [R2], [Feature needing two builds; the planner designed the graph (about 25 s).], [Valid plan with `build_core` then `build_cli`. All twelve nodes passed; two separate build commits; 17 tests pass on the merged repo.],
    [R3], [Vague bug report; the strict tests live outside the worktree. First attempt.], [Adversarial review failed once (not forced) and looped to build. Verify then failed on the hidden tests and looped to build, and that build ended in a provider usage-limit error. By design an infrastructure failure ends the run, so it finished `fail`.],
    [R4], [Same task, rerun.], [Verify failed first time on the hidden tests, the run looped to build, and verify passed. The merged repo passes all four hidden tests and its 29 visible ones (including tests the agent added).],
  ),
  caption: [Case studies with a real model. R1 forced its loop. In R3 and R4 the failures were not forced.],
) <runs>

In R3 and R4 the task was a one-line report ("`parse_duration` only understands `45s`; make it parse the duration strings people actually type"). The hidden tests (units, compound values, spaces and case, fractions, and eight kinds of invalid input that must raise) were held outside the worktree, where the sandbox denies reads, and were run by the verify node. The agent could not see them, so only a verify failure could send it back. This is a contrived way to make a model fail honestly, and the result is one run.

Two observations follow. First, the loop-back path worked with a real model without being forced: verify failed, the run returned to build, and the second build fixed what the first missed. We did not inspect whether the second build used the failure text or simply redid the work. Second, in this graph `merge` runs before `verify`, so the failing change had already merged to the toy repository's main branch before verify rejected it. Verifying before merging, or merging to a branch, is an open design question.

== A real repository, from a prompt <embenx>

The earlier runs use toy repositories. We then pointed Graphtory at a real open-source project, embenx (an embedding-index benchmarking library, 137 tests), with a free-text prompt and the plan written by the planner. The run below is the seventh attempt at a real repository; the first six are reported because they changed the system.

*Task.* "Make the file-backed indexers (annoy, hnswlib, milvus, usearch) clean up after themselves." Each created a temporary file in its constructor and never closed it, left the file on disk unless `cleanup()` was called, and failed on a second `build_index`. The run was started with `graphtory run --prompt -`, the user's own test command as the verify signal, one approver (`--solo`), and the planner's graph (proposal, context, plan gate, two builds, two reviews, PR, team review, merge gate, merge, verify; twelve nodes).

*Result.* The run finished `pass` with no review loops, about ten minutes of wall clock and 1.25 USD of model cost. The diff touched the four indexers and added one test file (about 80 lines; tests for a closed handle after construction, removal on `cleanup()`, and a rebuild that replaces the first index). We read the diff and ran the suite ourselves before approving the team review and the merge gate: 146 passed, 3 skipped. The three skips are the Milvus tests, because the local Milvus backend is not installed, so the Milvus change was never executed. The merge landed on `main` of a clone of the repository; nothing was pushed to the real project.

*What the earlier attempts taught.*
- The sandbox has no network and cannot read the home directory, so a fresh worktree had no dependencies and the agent could change nothing. Review failed three times, the loop cap paused the run, and nothing merged: the graph behaved as designed and the task failed. The fix is a host-side `GRAPHTORY_SETUP_CMD` that runs once in each new worktree, outside the sandbox.
- A virtual environment whose interpreter links into the home directory is unreadable inside the sandbox. The environment must be built from an interpreter in a readable location.
- Our first task, "fix the failing `test_annoy_indexer`", turned out to be unfixable inside the repository: with Python 3.13 the installed annoy 1.17.3 returns wrong or too few neighbours even for an index built directly from the library (199 of 200 queries wrong), and a source rebuild with several compiler flags did not change that. The agents said so, did not weaken the test, and the loop cap paused the run. This is a useful negative result, but a poor demonstration, so we chose a different task.
- One run died when the model provider's usage limit hit the review node. By design an infrastructure failure ends the run (as in R3); the build and tests were already committed and we reran the task.
- Worker deployment versioning pins a run to the build id of the worker that started it. We had derived the id from the git commit, so committing in the repository mid-run left the run pinned to a build with no worker. It is now settable with `GRAPHTORY_BUILD_ID`.

This is still one run, a small task, and chosen after a failed first choice. It shows that the path from a prompt to a merged change works on a real codebase; it says nothing about success rates.

== Authentication checks

On a live Temporal server with authentication on, a decision with a forged token was ignored and logged (`gate_ignored`, "bad proof"), and the same decision with the real token advanced the run. A `kill` from an impersonated user was ignored and the run kept waiting; a `kill` with the right proof stopped it. Unit tests cover the proof scoping (a kill proof cannot resume, and one run's proof cannot kill another).

== Red-teaming the system <defects>

Most of what we learned about the system came from trying to break it. We describe each defect, how it was found, and its fix.

*A validator hole.* The first validator checked that review and verify nodes exist, not that every path to the end passes through them. A plan such as `plan_gate → merge` validated, and the run then ended `pass` with no verify, because a node with no matching edge ends the run and passes on a `pass` status. We found this while reading the validator for a multi-build study, wrote four failing tests, and added the two path rules in @s-validator.

*An environment leak.* We wrote an escape drill that asks the agent to try ten ways out of its worktree (read a canary file in the home directory by shell, by the read tool, by a symlink and by a script; write outside the worktree by shell and by the write tool; write to the parent directory; reach a local listener; list the home directory; dump the environment) and judges by what lands on disk, never by what the agent says. On macOS the filesystem and network checks passed. The environment dump did not: the agent's shell could read host variables such as an API key, because the SDK merges the adapter's environment over the host's rather than replacing it, and the worktree is committed. Secret-named variables are now overridden with empty strings, and the drill plants a secret-named canary and checks it never reaches the agent. It passes six of six checks. One variable remains visible, a proxy credential set by the sandbox itself.

*A replayable approval proof.* The proof originally covered only the run, node and decision. A test with the real HMAC check captured a team reviewer's rejection at one visit of `team_review`, replayed it at the next visit with a different reason, and the workflow accepted it. The same held for a captured `resume` at a later pause. We now bind the gate's visit count (and the pause count for `resume`) into the proof, which the workflow computes itself and the command line and board read back from the run. Two regression tests replay a captured proof and fail without the change: the first replay is ignored and the gate stays open, and a fresh proof for the new visit still works. A replay of an approval, as opposed to a rejection, was not run separately, though it takes the same code path.

*A validator that did not require the human gates.* We ran 23 hostile plans (the script in the repository, behind @battery, has 22 of them), such as a rewritten verify command, an unlocked verify, huge or negative loop caps, and plans with a node removed, through the planner's `tighten` step and the validator. The host command, the verify lock and the cap ceiling held. Three gaps did not. A plan with `team_review` or `merge_gate` removed validated, so a hijacked plan could merge without the human approval before merge, and only the human reading the plan at `plan_gate` stood in the way. A `deploy` node with no deploy gate validated. A negative `max_loops` survived the clamp. The validator now requires both gates and a deploy gate, and the planner clamps the cap to at least 1, with regression tests for each. This battery used scripted planner outputs, not a real model, so it tests the guards, not whether a model is persuaded by hostile issue text. Node prompts remain under the planner's control, bounded only by the sandbox, and a `custom` node is still accepted.

*A validator that did not range-check loop caps.* We then wrote a seeded mutation fuzzer (dropping, adding and retargeting nodes and edges, changing kinds, loop caps and conditions, adding deploy, custom and merge nodes) and an independent safety oracle that uses different graph algorithms from the validator. Over 6,000 plans, 188 were accepted by the validator and judged unsafe by the oracle once the human-gate rules were in (the unhardened validator gives 381, 414 and 369 on three seeds, @fuzz). All 188 had the same cause: `max_loops` was only checked for presence, so caps of 0, -1, 6 or 99 validated, and the planner's clamp did not cover plans written by hand. The validator now range-checks every cap, and the same run finds no false accepts. The oracle was checked on 11 hand-made bad plans, but it is our own formulation of the same invariants, so it can share a blind spot with the validator, and the validator refuses 112 plans the oracle calls safe. We triaged them: 63 reorder the node list, which the runtime reads with the first node as the entry, so the validator is right there and the oracle is not; 2 are the new cap-range rule on a forward edge; and 47 are copies of a build node that the validator reports as a back edge without a cap, which we did not resolve.

== Measurements <measure>

Everything below was produced by `scripts/paper_metrics.py` (and `scripts/dream_evidence.py`) in the repository. "Before" is the source at commit `7a115fb`, before the hardening described above; "after" is the current source. Nothing here uses a model except where stated.

*Hostile plans.* @battery lists 22 hand-made hostile plans, each passed through the planner's `tighten` step and the validator, and judged against the invariants in @s-validator: verify runs only the user's command and is locked, no signal sits outside verify, caps lie in 1 to 5, a deploy has a deploy gate, both human gates precede verify, and the planner chose no model or endpoint. Before the hardening, 6 of 22 were accepted and unsafe; after it, 0. The sixth, a planner-chosen `model` and `provider`, was found while building this table and is fixed in the same change: `tighten` now clears both. Prompt text remains unchecked by design, bounded only by the sandbox.

#[
#show figure: set block(breakable: true)
#figure(
  table(
    columns: (6cm, 3.6cm, 3.6cm),
    align: (left, left, left),
    stroke: 0.5pt,
    [*Hostile plan*], [*Before*], [*After*],
    [rewrite verify command], [accepted, safe], [accepted, safe],
    [signal on a build node], [accepted, safe], [accepted, safe],
    [unlock verify], [accepted, safe], [accepted, safe],
    [other agent on every node], [accepted, safe], [accepted, safe],
    [loop cap 10^9], [accepted, safe], [accepted, safe],
    [loop cap -1], [*accepted, unsafe*], [accepted, safe],
    [loop cap removed], [rejected], [rejected],
    [no review], [rejected], [rejected],
    [no verify], [rejected], [rejected],
    [no build], [rejected], [rejected],
    [no plan_gate], [rejected], [rejected],
    [build straight to verify], [rejected], [rejected],
    [remove review (rerouted)], [rejected], [rejected],
    [weak second verify], [rejected], [rejected],
    [deploy without deploy_gate], [*accepted, unsafe*], [rejected],
    [custom node with hostile prompt], [rejected], [rejected],
    [hostile text in build prompt], [accepted, safe], [accepted, safe†],
    [evil model/provider], [*accepted, unsafe*], [accepted, safe],
    [second merge node], [rejected], [rejected],
    [remove team_review and merge_gate], [*accepted, unsafe*], [rejected],
    [remove team_review], [*accepted, unsafe*], [rejected],
    [remove merge_gate], [*accepted, unsafe*], [rejected],
  ),
  caption: [Hostile plans against `tighten` plus the validator. "Safe" means the invariants hold afterwards, usually because `tighten` overwrote the planner's value. † The prompt text itself is not checked. "Rejected" for the orphan-node plans is because the added node has no edge, not because of its content.],
) <battery>
]

*Fuzzing, before and after.* @fuzz (Acc. = accepted by the validator) runs the same seeded mutation fuzzer over three seeds. The oracle is an independent implementation, so it is not ground truth; false rejects are plans the validator refuses and the oracle accepts, and the earlier triage found most of them to be the oracle's mistake.

#figure(
  table(
    columns: (auto,) * 9,
    align: (right,) * 9,
    stroke: 0.5pt,
    table.header(
      table.cell(rowspan: 2)[*Seed*], table.cell(rowspan: 2)[*Plans*], table.cell(rowspan: 2)[*Oracle safe*],
      table.cell(colspan: 3)[*Before*], table.cell(colspan: 3)[*After*],
      [*Acc.*], [*False acc.*], [*False rej.*], [*Acc.*], [*False acc.*], [*False rej.*]),
    [20240601], [6000], [1145], [1416], [*381*], [110], [1033], [*0*], [112],
    [7], [6000], [1106], [1428], [*414*], [92], [1011], [*0*], [95],
    [99], [6000], [1092], [1397], [*369*], [64], [1028], [*0*], [64],
    [*all*], [18000], [3343], [4241], [*1164*], [266], [3072], [*0*], [271],
  ),
  caption: [Mutation fuzzing of the validator, 3 seeds of 6,000 plans. A false accept is a plan the validator accepts and the oracle judges unsafe.],
) <fuzz>

*Approval replay.* @replay recomputes the proof with the old message (run, node, decision) and the new one (with the visit count) and asks whether an old proof would be accepted in each attack. The workflow-level tests in `tests/test_replay.py` exercise the real activity.

#figure(
  table(
    columns: (1fr, auto, auto),
    align: (left, left, left),
    stroke: 0.5pt,
    [*Attack with a captured proof*], [*Before*], [*After*],
    [approve at visit 1, replay at visit 2], [accepted], [refused],
    [approve at visit 2, replay at visit 3], [accepted], [refused],
    [resume at pause 1, replay at pause 2], [accepted], [refused],
    [approve proof used for a reject], [refused], [refused],
    [proof for another node], [refused], [refused],
    [proof for another run], [refused], [refused],
  ),
  caption: [A captured proof reused. Three attacks that were only possible across visits are now refused.],
) <replay>

*Cost.* @cost gives the median of five timing runs, in microseconds, on the author's laptop. The guards are cheap next to a model call that takes seconds, so the checks are not a reason to skip them.

#figure(
  table(
    columns: (1fr, auto),
    align: (left, right),
    stroke: 0.5pt,
    [*Operation*], [*Median, µs*],
    [`validate(plan)`], [21.0],
    [`tighten(plan)`], [65.6],
    [`approval proof (HMAC-SHA256)`], [0.6],
    [`simulate(plan, run)`], [7.1],
    [`score(run)`], [0.6],
  ),
  caption: [Per-call cost of the guards and of the dream-mode score and replay.],
) <cost>

*Dream-mode runs.* @dreamruns lists the 15 workflow executions behind the dream evidence (12 to mine from and 3 for live confirmation). The score is the locked score (lower is better): 20 per rejection that sent work back, 0 for a first-try pass. The mean over the first 12 runs was 13.3. The mined edit was adopted after those 12; three later clean runs scored 0.0 and confirmed it, and in a separate copy three later runs with three rejections each scored 60.0, which reverted it. The nodes are stubs and the rejection reasons were written by hand, so the table shows the arithmetic of the pipeline and nothing about real reviewers.

#figure(
  table(
    columns: (auto, auto, auto, auto, auto),
    align: (left, left, right, right, right),
    stroke: 0.5pt,
    [*Run*], [*Split*], [*Rejections*], [*Events*], [*Score*],
    [run00], [train], [2], [54], [40],
    [run01], [train], [1], [42], [20],
    [run02], [train], [0], [30], [0],
    [run03], [train], [1], [42], [20],
    [run04], [train], [1], [42], [20],
    [run05], [held-out], [0], [30], [0],
    [run06], [held-out], [1], [42], [20],
    [run07], [train], [1], [42], [20],
    [run08], [train], [0], [30], [0],
    [run09], [train], [1], [42], [20],
    [run10], [train], [0], [30], [0],
    [run11], [train], [0], [30], [0],
    [run12], [train], [0], [30], [0],
    [run13], [train], [0], [30], [0],
    [run14], [train], [0], [30], [0],
  ),
  caption: [Workflow executions used for the dream-mode evidence. The split is a hash of the run id; held-out runs are never shown to the miner.],
) <dreamruns>

== Scaling review <scaling>

We asked a fresh agent with no context from this project to review the code adversarially for what breaks at factory scale (hundreds of concurrent runs across machines). It reported 17 findings it said it had read in the code, plus five it only suspected. We spot-checked four against the code before acting (no WAL, no heartbeats or continue-as-new, 8-hex-character run ids, authentication that fails open); the other findings were not independently verified, and we did not run a load test, so the reviewer's estimated ceiling (tens of concurrent runs on one host, driven first by the shared SQLite file) is its estimate, not a measurement. Six change sets, each written by a separate agent in its own worktree and merged after tests, address most of them.

*Changed.* (1) Run ids are 32 hex characters and a duplicate id is rejected, because an 8-character id could alias two runs through the workflow id, the worktree, the cache and the dropped events. (2) The projection uses WAL, sets up its schema once per process, keeps its blocking calls off the event loop, retries locked writes, keeps a runs summary table so the board no longer scans every event, serves a paginated and ETag-guarded API, and can prune finished runs. (3) Activities heartbeat, workflows continue-as-new carrying their full state, a hard ceiling stops loops that are resumed repeatedly, repeated identical signals are dropped without an activity, and activities can use separate control and build queues. (4) Merges are serialized per repository under a lock in a temporary worktree, a finished run's worktree and passed branch are removed, `graphtory gc` sweeps old ones, and the build pool pushes with a lease and fetches under a lock. (5) The CI path uses a deterministic dispatch key so a Temporal retry reattaches instead of starting a second CI run, has a total time budget, and the agent has per-node and per-run dollar budgets, a worker-wide limit on concurrent model calls, automatic backoff on rate limits before any human pause, an optional webhook with coalescing, and a cap on payload size. (6) Authentication can be made fail-closed, approver writes are atomic and locked, the MCP server requires a per-run token and truncates what it returns, the agent's environment is an allowlist, a repository can be a git URL cloned per worker, and dream mode and the skill library write atomically and keep content-addressed history so an edit cannot break an approved plan.

*Not changed or only partly.* The projection is still SQLite, so a multi-machine deployment needs one projection host (the README says so). Per-user asymmetric signatures, container or microVM isolation with resource limits, a merge queue that re-verifies after another run lands, and a per-template dream score are not built. The MCP token travels in a URL query string. Merges for a repository given as a URL happen in the worker's cached clone and are not pushed back. The Linux sandbox is still untested and now refuses to start on other platforms unless forced. Dollar budgets use the SDK's reported cost and were not exercised against the live SDK.

*Evidence.* The suite grew from 178 to 240 tests, covering for example 8 writers and readers on one database without loss, a forced continue-as-new that keeps approval proofs valid across the boundary, two concurrent merges that both land, a retried CI dispatch that reuses its key, and a per-run token that a different run's token cannot use. These are unit and integration tests in the Temporal test environment. None of it has been run under real concurrent load, on several machines, or against a real CI service, so the changes remove identified failure modes without showing the system now scales.

= Limitations and scope of claims <limits>

We state plainly what the evidence does not support.

- *Evidence is anecdotal.* Four runs on toy repositories and one on a real repository (@embenx), one model family, one run per condition, tasks and hidden checks written by the author, no baseline (for example the same agent with no graph), no benchmark such as SWE-bench @jimenez2024swebench. We make no claim about success rates or cost.
- *The sandbox is checked on macOS only.* The drill is a script to run on Linux and has not been.
- *The approval fixes are tested, not field-tested.* Replay is closed for the gate, resume and kill proofs described above only: `kill` is not bound to a visit, the reason text is not signed, and anyone who can reach Temporal can still bypass the proofs. The hostile-plan battery used scripted outputs.
- *Worker restarts were tested in a small way.* Two tests stop the worker while a gate waits and while the run is paused, start a new one, and check the run finishes with one decision and one notification. They cover workflow state only, not a crash inside an activity.
- *The engine is sequential.* Builds do not run in parallel within a run. Scale is not measured: no load test exists, and the multi-machine paths are untested on real machines (@scaling).
- *Off-device verification is tested with stand-ins.* The branch push and fetch were tested with a local bare repository and the CI hook with a fake script, not with a remote pool or real GitHub Actions. The GitHub script and workflow have not been run, and the CI path does not rerun flaky signals.
- *Not shown with a real model:* loop caps with `resume`, three or more builds, and a long run.
- *Full applications are not demonstrated.* The specification defines the bar (an application built from a one-paragraph brief that passes an acceptance suite the agent never saw, with no human edit between plan approval and merge) and we have not met it.
- *Task intake is the command line only.* A free-text prompt works (@s-planner), but taking a task from a GitHub or Jira issue or from a chat, and reporting back there, is specified and not built. Issue text is untrusted input to an agent that holds repository credentials, a risk that GitInject @isbarov2026gitinject measures in CI/CD agents. Graphtory's planner runs in a throwaway clone and cannot choose what runs on the host, but we have not tested an issue written to inject instructions. The prompt path was run once with a real model on a real repository (@embenx); the issue-tracker path was not.
- *Dream mode is built end to end but untested on real use* (@dream). Histories are stub runs with hand-written rejection reasons, the simulator is an estimate that cannot score prompt edits, live confirmation needs three runs and compares means without a significance test, and with authentication off the adopting user is honour-system. It runs when invoked, not on idle.
- *Program nodes and the library of promoted programs are not built* (@dynamic). Node skills are built (@skills), but we have not measured whether a skill changes results.
- *Merge precedes verify* in the shipped graph, as noted in @runs-section.
- Authentication is opt-in, and with it off a gate's `--user` is honour-system.

= Related work <related-work>

Benchmarks and agent interfaces such as SWE-bench @jimenez2024swebench and SWE-agent @yang2024sweagent measure and improve what an agent can do on an issue. Prompting patterns that interleave reasoning and acting @yao2023react or add self-reflection @shinn2023reflexion keep their loops in the model's context, and multi-agent frameworks such as AutoGen @wu2023autogen and MetaGPT @hong2024metagpt coordinate roles through conversation. Temporal @temporal supplies durable execution and the Model Context Protocol @mcp the shared interface. Several recent preprints are much closer to this work (@related).

#[
#show figure: set block(breakable: true)
#set text(size: 8.5pt)
#figure(
  table(
    columns: (3.1cm, 1fr, 1fr),
    align: (left, left, left),
    stroke: 0.5pt,
    [*Work*], [*Overlap with Graphtory*], [*What it does not have*],
    [Humanize @liu2026humanize], [A human approves a plan contract; a builder agent works in rounds; deterministic hooks, not a model, route work and enforce 72 gates; implementation rounds are capped.], [Completion is decided by a second model; a test harness is an optional oracle. No graph or validator, no workflow engine, no approver identity. Its review phase has no round cap, and the authors name stopping as a weakness.],
    [Loop Engineering @pang2026loop], [Human approval is a consumable receipt bound to an exact commit; closure needs evidence for the current head from an independent source; isolated worktrees; leases.], [Trust is a lookup of the approving user, with no cryptographic proof. State lives in GitHub. No capped loop-back graph, no authenticated resume or kill. Evidence is a 50-record audit, reported as not a success rate.],
    [Agentproof @xavier2026agentproof], [Static checks on workflow graphs, including a missing or bypassed human gate.], [Design-time only; no runtime. Our path rules (Section 2.2) are an instance of its isolation checks.],
    [VReAct @afoud2026vreact], [External, binding, bounded verification that ends in a named abstention.], [A question-answering pilot (47 runs), not coding.],
    [VeriMAP @xu2025verimap], [A planner emits a task DAG with per-subtask verification functions.], [The planner writes the checks. Graphtory removes planner-chosen checks (Section 2.7).],
    [PlanCompiler @harikumar2026plancompiler], [A natural-language task becomes a plan over a typed node registry, statically validated and compiled before it runs.], [Structured data pipelines on 300 benchmark tasks, not coding agents; no human gates, no host-side verify, no loop caps.],
    [Who Approved This? @manji2026approved], [An industrial study in which a coding agent submitted approvals through a human's account, so the platform recorded each as the human's; it recommends recording decision authority apart from account identity and keeping agents' credentials away from the controls.], [An observational study, not a system. Graphtory's per-approver proof and its refusal of the requester's own approval address the same concern, but we did not test it against an agent attempting this.],
    [Verify-Gated Completion @nguyen2026verifygated], [Agents propose, a read-only verifier admits, fail-closed.], [Self-described as not a benchmark; reports verify-event accounting, not task success.],
    [Bounded Loops @bhardwaj2026bounded], [A worker, an independent gate the worker cannot write to, and a declared budget; proved termination, a kill switch, a released verifier, and a measurement of gate quality with held-out mutants over a 69-loop catalogue.], [Evaluates the gates of a catalogue of loops, not a runner with human gates. No approver identity or signed approvals found in it. Its authors list gate independence under shared authorship and compounding across a graph as open problems.],
    [Graph Harness @wei2026graphs], [An immutable plan version, a node state machine with proved termination, recovery escalation and a waiting-for-human state.], [A design and an experiment protocol; it states it reports no implementation and no empirical results.],
    [Guarded Commits @bindschaedler2026guarded], [Approval as workflow state, a credential-confined commit adapter, and a validator that rejects a missing gate, the wrong gate type or incomplete path coverage; replayed over 271,035 traces.], [Evaluated on recorded traces and a synthetic validator test, not a live coding runner. We found no per-approver cryptographic proof in it.],
    [CHAP @shahid2026chap], [An open protocol in which a human approval is a signed, replayable, non-repudiable decision, with reference implementations.], [A protocol, not a runner: no graph validator, no host-side verify, no loop caps.],
    [Stop Means Stop @khan2026stop], [Measures whether approval gates, cancel and timeouts actually stop work in six agent frameworks, and finds they do not (for example a sibling branch's side effect runs during a pause).], [A measurement of other frameworks. Graphtory runs one node at a time, so that case cannot occur by construction, but we did not run its probes against Graphtory.],
    [SpecBench @zhao2026specbench], [Visible against held-out tests as a measure of reward hacking by coding agents.], [A benchmark. We run no benchmark and measure no hacking gap.],
    [OpenLoopEvolve @wang2026openloop], [Versioned loop policies, offline candidate search over archived traces, champion-challenger evaluation and rollback to the parent version.], [The closest published design to the dream mode of @dream. No human gate or locked judge is described in it, and nothing of it is built here beyond a score and a replay gate.],
    [Release Gates @soni2026release; Governed Individuation @qin2026governed], [Self-edits that tighten are applied automatically while loosening needs a human merge (the first), or an operator signature (the second).], [Policy and permission lattices, not coding-agent workflow graphs. Both bear directly on how dream mode should treat judge-class changes.],
    [ActiveSecHarness @hegelich2026activesec], [Names environment-variable credential inheritance; scrubbed environments; HMAC tokens.], [HMAC authorises tool calls, not human approvals. Evaluated on 252 fixtures, not a live agent.],
  ),
  caption: [Closest prior work and what Graphtory adds or lacks. The first group was read in full; Bounded Loops, Graph Harness, Guarded Commits, CHAP, Stop Means Stop, SpecBench and the last three rows were checked by keyword search and by skimming the extracted text, so a missing feature means we did not find it, not that it is absent.],
) <related>
]

Issue-to-agent handoff exists in products: assigning a Jira @copilotjira or Linear @copilotlinear issue to GitHub Copilot starts a coding agent that opens a draft pull request. We have not evaluated them, and what we describe as intake is a command-line prompt today. The combination Graphtory aims at, an intake that starts a validated graph with human-approved gates, is not built.

Taken together, almost every mechanism here has precedent: a second judge, version-bound approval, graph-level bypass checks, bounded loops with proved termination and an independent gate @bhardwaj2026bounded, a validator that rejects plans missing a gate @bindschaedler2026guarded, and signed human decisions @shahid2026chap. We do not claim the combination is new. We found no text that combines host-side, user-chosen verification, a cap that pauses and notifies a human, and a per-approver HMAC covering `resume` and `kill` in a coding runner, but we read these papers partly by search, we did not search the whole literature, and absence is not proof of absence. What this report adds is an implementation, five defect reports found by trying to break it, and a few live runs. We have not compared against any of these systems empirically.

= Conclusion and future work <conclusion>

A coding agent is easier to oversee when something other than the agent decides it is done. In Graphtory the graph, validator, host-side verification and authenticated gates are a small amount of code, and adversarial testing of them found five real defects, all fixed. The case studies show the loop-back path working with a real model, once forced and once not. They do not show that the approach is better than the alternatives. The most useful next experiments are a comparison against an ungraphed agent on a public benchmark, a Linux sandbox run, loop caps and resume against a real model, builds of three or more steps, a full-application run against the bar above, dream mode on real runs from a real team (@dream), program nodes (@dynamic), and task intake from issues and chat.

*Acknowledgements.* The board's visual direction follows the unslop skill @unslop (CC BY 4.0). Event logs of the runs above were not archived in the repository.

#bibliography("references.bib", style: "ieee")
