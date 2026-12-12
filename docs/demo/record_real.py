"""Record a run with real Claude and render it to docs/assets/demo-claude.gif.

    uv run --with pillow python docs/demo/record_real.py

Starts a local Temporal dev server, worker and MCP server in a temp dir, runs the
bug-fix graph on a toy repo with `--agent claude`, approves the gates, and renders
the captured output. Needs the `temporal` CLI and Claude auth. Takes a few minutes.
"""
import asyncio, contextlib, io, os, socket, subprocess, sys, tempfile, time
from pathlib import Path

from temporalio.client import Client

import graphtory.cli as cli
from graphtory.projection import Projection
from graphtory.runner.workflow import TaskWorkflow
sys.path.insert(0, str(Path(__file__).parent))
from record import ORDER, render

OUT = Path(__file__).resolve().parents[1] / "assets" / "demo-claude.gif"


def call(argv):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        assert cli.main(argv) == 0, argv
    return buf.getvalue().strip()


def sh(cmd, cwd):
    return subprocess.run(cmd, shell=True, cwd=cwd, capture_output=True, text=True).stdout.strip().splitlines()


async def main():
    tmp = Path(tempfile.mkdtemp())
    env = {**os.environ, "GRAPHTORY_HOME": str(tmp / "home"), "GRAPHTORY_DB": str(tmp / "shared.db"), "GRAPHTORY_BUILD_ID": "demo",
           "PATH": f"{Path(sys.executable).parent}:{os.environ['PATH']}"}  # so `pytest -q` finds the venv's pytest
    os.environ.update(env)
    cli._user = lambda: "alice"
    repo = tmp / "toy-repo"
    repo.mkdir()
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    (repo / "test_calc.py").write_text("from calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n")
    for a in (["init", "-q", "-b", "main"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"]):
        subprocess.run(["git", *a], cwd=repo, check=True)
    procs = []
    spawn = lambda *a: procs.append(subprocess.Popen(a, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    try:
        spawn("temporal", "server", "start-dev", "--headless", "--db-filename", str(tmp / "t.db"))
        while socket.socket().connect_ex(("127.0.0.1", 7233)):
            await asyncio.sleep(0.5)
        spawn(sys.executable, "-m", "graphtory.cli", "worker")
        spawn(sys.executable, "-m", "graphtory.cli", "mcp")
        await asyncio.sleep(6)
        subprocess.run(["temporal", "worker", "deployment", "set-current-version", "--deployment-name", "graphtory",
                        "--build-id", "demo", "--yes"], env=env, check=True, capture_output=True)
        client = await Client.connect("localhost:7233")
        t0 = time.time()
        steps = [("pytest -q   # the toy repo's test fails before the run", sh("pytest -q 2>&1 | tail -3", repo))]
        rid = await asyncio.to_thread(call, ["run", "--repo", str(repo), "--title", "fix the failing test",
                                             "--test-cmd", "pytest -q", "--agent", "claude", "--solo"])
        steps.append(('graphtory run --repo toy-repo --title "fix the failing test" --test-cmd "pytest -q" --agent claude --solo', [rid]))
        h = client.get_workflow_handle(rid)
        for node in ("plan_gate", "team_review", "merge_gate"):
            while (await h.query(TaskWorkflow.state))["waiting_gate"] != node:
                await asyncio.sleep(1)
            if node == "plan_gate":
                shown = await asyncio.to_thread(call, ["show", rid])
                keep = [l for l in shown.splitlines() if l.startswith('{"current"') or l.startswith("PASS signal")]
                keep.insert(1, "... (plan JSON omitted)")
                steps.append((f"graphtory show {rid}", keep))
            await asyncio.to_thread(call, ["approve", rid, node, "--user", "alice"])
            steps.append((f"graphtory approve {rid} {node} --user alice", []))
        result = await asyncio.wait_for(h.result(), 900)
        states = Projection(str(tmp / "shared.db")).node_states(rid)
        steps.append((f"# node states from the SQLite projection ({int(time.time() - t0)}s wall clock, real Claude)", [
            f"result: {result}", *[f"  {'✓' if states.get(n) in ('pass', 'approved') else '·'} {n:<19}{states.get(n, '')}" for n in ORDER]]))
        steps.append(("git log --oneline   # in toy-repo, on main", sh("git log --oneline -3", repo)))
        steps.append(("cat calc.py", sh("cat calc.py", repo)))
        steps.append(("pytest -q", sh("pytest -q 2>&1 | tail -2", repo)))
        render(steps, "graphtory  ·  real run, real Claude (--agent claude)", OUT)
    finally:
        for p in procs:
            p.terminate()


asyncio.run(main())
