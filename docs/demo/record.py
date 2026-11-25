"""Record a real Graphtory run and render it to docs/assets/demo.gif.

    uv run --with pillow python docs/demo/record.py

Runs the real CLI, workflow and activities against Temporal's test server in a
temp dir, with the scripted `fake` agent (no model is called). Output shown in
the GIF is captured from that run, not typed by hand.
"""
import asyncio, contextlib, io, json, os, subprocess, sys, tempfile, time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

import graphtory.cli as cli
from graphtory.plugins import FakeAdapter
from graphtory.projection import Projection
from graphtory.runner.activities import ACTIVITIES
from graphtory.runner.workflow import TASK_QUEUE, TaskWorkflow

OUT = Path(__file__).resolve().parents[1] / "assets" / "demo.gif"
ORDER = ["proposal", "context", "plan_gate", "build", "review", "adversarial_review", "pr",
         "team_review", "merge_gate", "merge", "verify"]


def cli_call(argv):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = cli.main(argv)
    assert rc == 0, argv
    return buf.getvalue().strip()


async def record():
    tmp = Path(tempfile.mkdtemp())
    os.environ.update(GRAPHTORY_HOME=str(tmp / "home"), GRAPHTORY_DB=str(tmp / "shared.db"))
    FakeAdapter.reset()
    cli._user = lambda: "alice"
    repo = tmp / "toy-repo"
    repo.mkdir()
    (repo / "test_ok.py").write_text("def test_ok():\n    assert True\n")
    for a in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"]):
        subprocess.run(["git", *a], cwd=repo, check=True)
    steps = []  # (command, output lines)
    async with await WorkflowEnvironment.start_time_skipping() as env:
        os.environ["TEMPORAL_ADDRESS"] = env.client.service_client.config.target_host
        async with Worker(env.client, task_queue=TASK_QUEUE, workflows=[TaskWorkflow], activities=ACTIVITIES):
            cmd = 'graphtory run --repo toy-repo --title "fix the failing test" --test-cmd "pytest -q" --agent fake'
            rid = (await asyncio.to_thread(cli_call, ["run", "--repo", str(repo), "--title", "fix the failing test",
                                                      "--test-cmd", "pytest -q", "--agent", "fake"]))
            steps.append((cmd, [rid]))
            h = env.client.get_workflow_handle(rid)
            for node, user in [("plan_gate", "bob"), ("team_review", "bob"), ("merge_gate", "carol")]:
                while (await h.query(TaskWorkflow.state))["waiting_gate"] != node:
                    await asyncio.sleep(0.1)
                if node == "plan_gate":
                    shown = await asyncio.to_thread(cli_call, ["show", rid])
                    keep = [l for l in shown.splitlines() if l.startswith('{"current"') or l.startswith("PASS signal")]
                    keep.insert(1, "... (plan JSON omitted)")
                    steps.append((f"graphtory show {rid}", keep))
                await asyncio.to_thread(cli_call, ["approve", rid, node, "--user", user])
                steps.append((f"graphtory approve {rid} {node} --user {user}", []))
            result = await asyncio.wait_for(h.result(), 120)
            states = Projection(str(tmp / "shared.db")).node_states(rid)
            steps.append(("# node states, read from the SQLite projection", [
                f"result: {result}", *[f"  {'✓' if states.get(n) in ('pass','approved') else '·'} {n:<19}{states.get(n,'')}" for n in ORDER]]))
    return steps


FONT = "/System/Library/Fonts/Menlo.ttc"
W, H, PAD, FS = 1000, 560, 20, 15
BG, FG, DIM, GREEN, BLUE = (24, 26, 32), (214, 218, 226), (130, 138, 152), (120, 220, 140), (130, 180, 255)


def render(steps, title="graphtory  ·  real run, scripted agent (--agent fake)", dest=OUT):
    f = ImageFont.truetype(FONT, FS)
    lh = FS + 6
    rows = (H - 56 - PAD) // lh
    lines = []  # (text, color)
    frames, durs = [], []

    def frame(ms, cursor=False):
        im = Image.new("RGB", (W, H), BG)
        d = ImageDraw.Draw(im)
        d.rectangle([0, 0, W, 36], fill=(38, 41, 50))
        for i, c in enumerate([(255, 95, 86), (255, 189, 46), (39, 201, 63)]):
            d.ellipse([16 + i * 22, 12, 28 + i * 22, 24], fill=c)
        d.text((W // 2, 18), title, font=f, fill=DIM, anchor="mm")
        for i, (t, c) in enumerate(lines[-rows:]):
            d.text((PAD, 52 + i * lh), t + ("▌" if cursor and i == len(lines[-rows:]) - 1 else ""), font=f, fill=c)
        frames.append(im)
        durs.append(ms)

    for cmd, out in steps:
        pre = "" if cmd.startswith("#") else "$ "
        lines.append((pre, GREEN))
        for k in range(0, len(cmd) + 1, 6):
            lines[-1] = (pre + cmd[:k], DIM if pre == "" else FG)
            frame(40, True)
        lines[-1] = (pre + cmd, DIM if pre == "" else FG)
        frame(400)
        for o in out:
            col = GREEN if ("✓" in o or o.startswith("result: pass")) else (BLUE if o.startswith("PASS") else DIM)
            lines.append((o[:104], col))
            frame(90)
        frame(700)
    frame(2500)
    frames[0].save(dest, save_all=True, append_images=frames[1:], duration=durs, loop=0, optimize=True)
    print(f"{dest} {dest.stat().st_size // 1024} KB, {len(frames)} frames")


if __name__ == "__main__":
    render(asyncio.run(record()))
