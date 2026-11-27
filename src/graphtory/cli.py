import argparse
import asyncio
import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
from importlib import metadata

from temporalio.client import Client
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.common import WorkflowIDReusePolicy
from temporalio.worker import Worker, WorkerDeploymentConfig, WorkerDeploymentVersion
from temporalio.common import VersioningBehavior

from graphtory.mcp_server import build_server
from graphtory.repos import repo_arg
from graphtory.plan import Plan
from graphtory import skills as skills_mod
from graphtory.runner.activities import ACTIVITIES, approval_proof, approvers, db_path, graphtory_home
from graphtory.runner.workflow import TASK_QUEUE, TaskWorkflow
from graphtory.templates.bugfix import bugfix_plan, new_task_id
from graphtory.validate import validate


def _user() -> str:
    r = subprocess.run(["git", "config", "user.name"], capture_output=True, text=True)
    return r.stdout.strip() or "unknown"


def _build_id() -> str:
    """Worker deployment build id: $GRAPHTORY_BUILD_ID, else git short sha of the source tree, else package version, else "dev".
    To deploy a new version: start new workers with a new build id (set GRAPHTORY_BUILD_ID, or just a new commit), then make it
    current with `temporal worker deployment set-current-version --deployment-name graphtory --build-id <id>`. Running
    workflows are PINNED to the version they started on, so old workers must stay up until those runs drain. (No ramping here.)"""
    if v := os.environ.get("GRAPHTORY_BUILD_ID"):
        return v
    src = os.path.dirname(os.path.abspath(__file__))
    try:
        r = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=src, capture_output=True, text=True)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    except OSError:  # no git binary
        pass
    try:
        return metadata.version("graphtory")
    except metadata.PackageNotFoundError:
        return "dev"


def build_worker(client: Client, versioned: bool = True, queue: str = TASK_QUEUE, activities_only: bool = False,
                 max_activities: int | None = None) -> Worker:
    """activities_only = a build-pool worker: runs activities on `queue` but no workflows. max_activities caps how many
    run at once on this machine; the rest wait in Temporal's queue instead of thrashing the box."""
    kw = {}
    if max_activities:
        kw["max_concurrent_activities"] = max_activities
    if versioned:
        kw["deployment_config"] = WorkerDeploymentConfig(
            version=WorkerDeploymentVersion("graphtory", _build_id()), use_worker_versioning=True,
            default_versioning_behavior=VersioningBehavior.PINNED)
    return Worker(client, task_queue=queue, workflows=[] if activities_only else [TaskWorkflow], activities=ACTIVITIES, **kw)


def _parser() -> argparse.ArgumentParser:
    agents = sorted(e.name for e in metadata.entry_points(group="graphtory.agents"))
    p = argparse.ArgumentParser("graphtory")
    sub = p.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("worker")
    w.add_argument("--queue", default=TASK_QUEUE, help="task queue to serve (a build pool uses its own name)")
    w.add_argument("--activities-only", action="store_true", help="serve activities only, for a build pool on another machine")
    w.add_argument("--max-activities", type=int, help="most activities this worker runs at once")
    sub.add_parser("mcp")
    sub.add_parser("kill")
    ui = sub.add_parser("ui")
    ui.add_argument("--port", type=int, default=7802)
    sub.add_parser("approver-add").add_argument("name")
    sa = sub.add_parser("skill-add", help="add a skill (markdown) to the library the planner may attach to nodes")
    sa.add_argument("name")
    sa.add_argument("file")
    sub.add_parser("skill-list")
    for _n in ("skill-export", "skill-import"):
        sub.add_parser(_n, help="sync skills + SOUL (current files and content-addressed stores) to/from DIR").add_argument("dir")
    pr = sub.add_parser("prune", help="delete finished runs' events, cache and facts older than N days")
    pr.add_argument("--days", type=float, required=True)
    gc = sub.add_parser("gc", help="remove worktrees older than N days for finished runs, and old build-pool checkouts/refs")
    gc.add_argument("--days", type=float, required=True)
    gc.add_argument("--repo", default=".")
    dr = sub.add_parser("dream")
    dr.add_argument("--candidate", help="JSON file of template edits; read-only offline evaluation, ships nothing")
    dr.add_argument("--propose", metavar="OUT", help="ask a model for a candidate from the recorded runs; writes OUT, changes nothing")
    dr.add_argument("--mine", metavar="OUT", help="mine human gate rejections into a tighten-only candidate; writes OUT, changes nothing")
    dr.add_argument("--adopt", metavar="FILE", help="adopt a candidate: ship verdicts alone, judge-class ones need --user (signed when auth is on)")
    dr.add_argument("--user", default="")
    dr.add_argument("--confirm", metavar="SHA", help="check live runs since adoption; switches the edit off if they score worse")
    dr.add_argument("--revert", metavar="SHA")
    dr.add_argument("--agent", default="claude", choices=agents)
    dr.add_argument("--since", type=float, metavar="DAYS", help="only runs started in the last DAYS days")
    dr.add_argument("--limit", type=int, default=5000, help="at most the N most recent runs (default 5000)")
    pl = sub.add_parser("plan")
    pl.add_argument("--repo", required=True)
    pl.add_argument("--title", required=True)
    pl.add_argument("--test-cmd", required=True)
    pl.add_argument("--agent", default="claude", choices=[a for a in agents if a != "fake"])
    pl.add_argument("--out", default="plan.json")
    r = sub.add_parser("run")
    r.add_argument("--repo", required=True)
    r.add_argument("--title")
    r.add_argument("--prompt", help="free-text task (or - for stdin); an agent designs the graph from it")
    r.add_argument("--test-cmd")
    r.add_argument("--plan", dest="plan_file", help="run a plan written by `graphtory plan` instead of the bug-fix template")
    r.add_argument("--agent", default="claude", choices=agents)
    r.add_argument("--solo", action="store_true")
    r.add_argument("--build-queue", default="", help="run verify on this task queue (a build pool) instead of the agent worker")
    r.add_argument("--control-queue", default="", help="route record_event/verify_approval/notify to this task queue so heavy agent turns cannot starve them")
    for name in ("show", "resume"):
        sub.add_parser(name).add_argument("run_id")
    a = sub.add_parser("approve")
    j = sub.add_parser("reject")
    for x in (a, j):
        x.add_argument("run_id")
        x.add_argument("node")
        x.add_argument("--user", default=None)
    j.add_argument("--reason", required=True)
    return p


async def _amain(args, client: Client | None) -> int:
    cmd = args.cmd
    if cmd == "kill":
        return await _kill(client)
    client = client or await Client.connect(os.environ.get("TEMPORAL_ADDRESS", "localhost:7233"))
    if cmd == "worker":
        await build_worker(client, queue=args.queue, activities_only=args.activities_only,
                           max_activities=args.max_activities).run()
    elif cmd == "run":
        plan = args.plan
        wid = f"graphtory-{plan.task_id}"
        try:
            await client.start_workflow(
                TaskWorkflow.run, args=[plan.model_dump_json(), _user(), args.solo, repo_arg(args.repo),
                                        "http://127.0.0.1:7801/mcp", args.build_queue, args.control_queue],
                id=wid, task_queue=TASK_QUEUE, id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE)
        except WorkflowAlreadyStartedError:
            print(f"run id {plan.task_id} already exists (finished or running); ids are never reused. "
                  f"Use a different task_id in the plan.", file=sys.stderr)
            return 2
        print(wid)
    elif cmd == "show":
        h = client.get_workflow_handle(args.run_id)
        print(json.dumps(await h.query(TaskWorkflow.state)))
        with sqlite3.connect(db_path()) as db:
            row = db.execute("SELECT data FROM events WHERE run_id=? AND type='run_started'", (args.run_id,)).fetchone()
        if row:
            plan = Plan.model_validate_json(json.loads(row[0])["plan"])
            print(plan.model_dump_json(indent=2))
            for n in plan.nodes:
                for s in n.signals:
                    print(f"PASS signal {n.id}/{s.id}: {s.description} ({s.command})")
    elif cmd in ("approve", "reject"):
        h = client.get_workflow_handle(args.run_id)
        user = args.user or _user()
        decision = "approved" if cmd == "approve" else "rejected"
        proof = _proof(user, args.run_id, args.node, decision, (await h.query("state"))["gate_n"].get(args.node, 0))
        if cmd == "approve":
            await h.signal("approve", args=[args.node, user, proof])
        else:
            await h.signal("reject", args=[args.node, user, args.reason, proof])
    elif cmd == "resume":
        user = _user()
        h = client.get_workflow_handle(args.run_id)
        await h.signal("resume", args=[user, _proof(user, args.run_id, "-", "resume", (await h.query("state"))["pause_n"])])
    return 0


def _proof(user: str, run_id: str, node: str, decision: str, n: int = 0) -> str:
    token = os.environ.get("GRAPHTORY_TOKEN") or (approvers() or {}).get(user)
    return approval_proof(token, run_id, node, decision, n) if token else ""


async def _kill(client: Client | None) -> int:
    rc = 0
    creds = os.path.join(graphtory_home(), "deploy-creds")
    try:  # revoke credentials first: must not depend on Temporal being reachable
        if os.path.isdir(creds) and not os.path.islink(creds):
            shutil.rmtree(creds)
        elif os.path.lexists(creds):
            os.remove(creds)
    except OSError as e:
        rc = 1
        print(f"deleting {creds} failed: {e}", file=sys.stderr)
    try:
        client = client or await Client.connect(os.environ.get("TEMPORAL_ADDRESS", "localhost:7233"))
        async for wf in client.list_workflows('WorkflowType = "TaskWorkflow" AND ExecutionStatus = "Running"'):
            try:
                await client.get_workflow_handle(wf.id).signal("kill", args=[_user(), _proof(_user(), wf.id, "-", "kill")])
            except Exception as e:
                rc = 1
                print(f"kill signal failed for {wf.id}: {e}", file=sys.stderr)
    except Exception as e:
        rc = 1
        print(f"temporal unavailable: {e}", file=sys.stderr)
    return rc


def _approver_add(name: str) -> int:
    import fcntl
    home = graphtory_home()
    os.makedirs(home, exist_ok=True)
    path = os.path.join(home, "approvers.json")
    with open(os.path.join(home, "approvers.lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # read-modify-write is one critical section across processes
        keys = approvers() or {}
        if name in keys:
            print(f"{name} already exists", file=sys.stderr)
            return 2
        keys[name] = secrets.token_hex(16)
        fd, tmp = tempfile.mkstemp(dir=home, prefix=".approvers.")  # 0600; replace is atomic, a crash keeps the old file
        with os.fdopen(fd, "w") as f:
            json.dump(keys, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        open(os.path.join(home, "require_auth"), "a").close()  # from now on a missing approvers file refuses, never opens
    print(f"{name}: token {keys[name]}  (set GRAPHTORY_TOKEN to approve from another machine)")
    return 0


def _dream(args) -> int:
    from graphtory import dream as D
    from graphtory import mine as M
    from graphtory.dream import report
    from graphtory.plugins import load_adapter
    from graphtory.projection import Projection
    from graphtory.replay import Candidate, evaluate

    p = Projection(db_path())
    try:
        meta = p.runs(limit=args.limit, since=time.time() - args.since * 86400 if args.since else None)
        # events are only gathered for the commands that replay them; the report and --revert read one run at a time or none
        runs = {} if args.revert or not (args.confirm or args.mine or args.candidate or args.adopt) else {r["run_id"]: p.events(r["run_id"]) for r in meta}
        base = D.current_plan(bugfix_plan("template", "template", "<test command>"))
        show = lambda v: print(f"verdict: {v['verdict']}\n" + "".join(f"- {x}\n" for x in v["reasons"]))
        if args.revert:
            hit = D.revert(args.revert)
            print("reverted" if hit else "no such active edit")
            return 0 if hit else 2
        if args.confirm:
            v = D.confirm(args.confirm, runs)
            print(f"{v['status']}: " + "; ".join(v["reasons"]))
            return 0
        if args.propose or args.mine:
            try:
                if args.mine:
                    c, trig = asyncio.run(M.mine(base, runs, load_adapter(args.agent)))
                    doc = {"ops": c.ops, "triggers": trig}
                else:
                    doc = {"ops": asyncio.run(D.propose(base, p, load_adapter(args.agent))).ops}
            except ValueError as e:
                print(e, file=sys.stderr)
                return 2
            with open(args.propose or args.mine, "w") as f:
                json.dump(doc, f, indent=1)
            print(f"wrote {args.propose or args.mine}: {len(doc['ops'])} op(s); evaluate it with --candidate, nothing was changed")
            return 0
        if args.candidate or args.adopt:
            path = args.candidate or args.adopt
            doc = json.load(open(path))
            c = Candidate(doc["ops"])
            v = M.evaluate_mined(base, c, doc["triggers"], runs) if "triggers" in doc else evaluate(base, c, runs)
            if not args.adopt:
                show(v)
                print("(an estimate from recorded runs; nothing was changed)")
                return 0
            keys = approvers()
            proof = D.adopt_proof(keys[args.user], D.digest(c)) if keys and args.user in keys else ""
            r = D.adopt(base, c, runs, args.user, proof, verdict=v)
            show(r)
            print(f"adopted {r['sha']}" if r["adopted"] else "not adopted")
            return 0 if r["adopted"] else 2
        print(report(p, meta), end="")
    finally:
        p.close()
    return 0


def _plan(args) -> int:
    from graphtory.planner import PlanError, make_plan

    try:
        plan = asyncio.run(make_plan(repo_arg(args.repo), args.title, args.test_cmd, args.agent))
    except PlanError as e:
        print(e, file=sys.stderr)
        return 2
    with open(args.out, "w") as f:
        f.write(plan.model_dump_json(indent=2))
    print(f"wrote {args.out}: {len(plan.nodes)} nodes, verify runs only `{args.test_cmd}`")
    for n in plan.nodes:
        print(f"  {n.id:<20}{n.kind:<20}-> " + ", ".join(f"{e.dst}[{e.when}]" for e in plan.out_edges(n.id)))
    print(f"review it, then: graphtory run --repo {args.repo} --plan {args.out}")
    return 0


def _ui(port: int) -> int:
    from graphtory.ui import make_server

    srv = make_server(db_path(), port)
    print(f"graphtory board on http://127.0.0.1:{port} (reads {db_path()}; approves waiting gates via Temporal)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


def _mcp() -> int:
    home = graphtory_home()
    srv = build_server(db_path(), os.path.join(home, "notes"))
    srv.run(transport="streamable-http", host="127.0.0.1", port=7801)  # ponytail: fixed port
    return 0


def main(argv: list[str] | None = None, client: Client | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.cmd == "mcp":
        return _mcp()
    if args.cmd == "skill-add":
        from graphtory import skills
        try:
            print(f"{args.name}: {skills.add(args.name, open(args.file).read())}")
        except (skills.SkillError, OSError) as e:
            print(e, file=sys.stderr)
            return 2
        return 0
    if args.cmd in ("skill-export", "skill-import"):
        from graphtory import skills
        try:
            (skills.export_to if args.cmd == "skill-export" else skills.import_from)(args.dir)
        except (skills.SkillError, OSError) as e:
            print(e, file=sys.stderr)
            return 2
        return 0
    if args.cmd == "skill-list":
        from graphtory import skills
        for n, d in skills.describe():
            print(f"{n:<24}{skills.library()[n][0][:12]}  {d}")
        return 0
    if args.cmd == "prune":
        from graphtory.projection import Projection
        p = Projection(db_path())
        try:
            print(f"pruned {p.prune(args.days)} finished run(s) older than {args.days:g} days")
        finally:
            p.close()
        return 0
    if args.cmd == "gc":
        from graphtory import gitops
        from graphtory.projection import Projection
        p = Projection(db_path())
        try:
            res = gitops.gc(os.path.abspath(args.repo), args.days, graphtory_home(),
                            lambda rid: p.run_status(rid) in ("running", "paused", "waiting"))
        finally:
            p.close()
        print(f"swept {len(res['worktrees'])} worktree(s), {len(res['refs'])} pool ref(s)")
        return 0
    if args.cmd == "approver-add":
        return _approver_add(args.name)
    if args.cmd == "ui":
        return _ui(args.port)
    if args.cmd == "dream":
        return _dream(args)
    if args.cmd == "plan":
        return _plan(args)
    if args.cmd == "run":  # validate before touching Temporal
        keys = approvers()
        if keys is not None and _user() not in keys:
            print(f"gate authentication is on and {_user()!r} is not an approver (graphtory approver-add)", file=sys.stderr)
            return 2
        if args.plan_file:
            try:
                plan = args.plan = Plan.model_validate_json(open(args.plan_file).read())
            except (OSError, ValueError) as e:
                print(f"cannot load plan: {e}", file=sys.stderr)
                return 2
        elif args.prompt and args.test_cmd:
            from graphtory.planner import PlanError, make_plan
            text = (sys.stdin.read() if args.prompt == "-" else args.prompt).strip()
            if not text:
                print("empty prompt", file=sys.stderr)
                return 2
            try:  # ponytail: plans in a throwaway clone; the plan gate still needs your approval
                plan = args.plan = asyncio.run(make_plan(repo_arg(args.repo), text.splitlines()[0][:80],
                                                         args.test_cmd, args.agent, task=text))
            except PlanError as e:
                print(e, file=sys.stderr)
                return 2
        elif args.title and args.test_cmd:
            plan = args.plan = bugfix_plan(new_task_id(), args.title, args.test_cmd, args.agent)
        else:
            print("give --plan FILE, or --prompt/--title with --test-cmd", file=sys.stderr)
            return 2
        try:
            skills_mod.pin_soul(plan)
        except skills_mod.SkillError as e:
            print(e, file=sys.stderr)
            return 2
        errs = validate(plan)
        if errs:
            print("\n".join(errs), file=sys.stderr)
            return 2
    return asyncio.run(_amain(args, client))


if __name__ == "__main__":
    sys.exit(main())
