"""Measure how a local model copes with N Graphtory runs at once.

    BENCH_N=3 GRAPHTORY_MAX_MODEL_CALLS=1 \\
    ANTHROPIC_BASE_URL=http://HOST:8000 ANTHROPIC_API_KEY=... ANTHROPIC_MODEL=NAME \\
    uv run python scripts/local_bench.py

Starts a throwaway Temporal dev server, worker and MCP server, then runs N bug-fix graphs (each on its own toy
repo, `--agent claude`) at the same time, approves every gate, and prints wall time, whether each repo got
fixed, and the seconds each node took. Compare GRAPHTORY_MAX_MODEL_CALLS=1, 2, 4 to find what one box can take.
Needs the `temporal` CLI. See docs/local-models.md.
"""
import asyncio, contextlib, os, signal, socket, subprocess, sys, tempfile, time
from pathlib import Path

from temporalio.client import Client


from graphtory.runner.workflow import TaskWorkflow


def call(argv):
    """The CLI in a subprocess: redirect_stdout is process-wide, so threads calling cli.main at once clobber each other."""
    r = subprocess.run([sys.executable, "-m", "graphtory.cli", *argv], capture_output=True, text=True)
    assert r.returncode == 0, (argv, r.stdout, r.stderr)
    return r.stdout.strip()


def sh(cmd, cwd):
    return subprocess.run(cmd, shell=True, cwd=cwd, capture_output=True, text=True).stdout.strip().splitlines()



N=int(os.environ.get("BENCH_N","3"))
def mkrepo(tmp,i):
    repo=tmp/f"toy{i}";repo.mkdir()
    (repo/"calc.py").write_text("def add(a, b):\n    return a - b\n")
    (repo/"test_calc.py").write_text("from calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n")
    for a in (["init","-q","-b","main"],["add","."],["-c","user.name=t","-c","user.email=t@t","commit","-qm","init"]):
        subprocess.run(["git",*a],cwd=repo,check=True)
    return repo

async def one(client,i,repo,t0):
    rid=await asyncio.to_thread(call,["run","--repo",str(repo),"--title","fix the failing test","--test-cmd","pytest -q","--agent","claude","--solo"])
    h=client.get_workflow_handle(rid)
    for node in ("plan_gate","team_review","merge_gate"):
        while (await h.query(TaskWorkflow.state))["waiting_gate"]!=node: await asyncio.sleep(1)
        await asyncio.to_thread(call,["approve",rid,node,"--user","alice"])
    r=await asyncio.wait_for(h.result(),1800)
    return rid,r,int(time.time()-t0)

async def main():
    # SIGTERM cancels this task so the finally below reaps Temporal, the worker and the agents
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
    tmp=Path(tempfile.mkdtemp())
    env={**os.environ,"GRAPHTORY_HOME":str(tmp/"home"),"GRAPHTORY_DB":str(tmp/"shared.db"),"GRAPHTORY_BUILD_ID":"demo",
         "PATH":f"{Path(sys.executable).parent}:{os.environ['PATH']}"}
    os.environ.update(env)
    repos=[mkrepo(tmp,i) for i in range(N)]
    procs=[]
    spawn=lambda *a: procs.append(subprocess.Popen(a,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True))  # own process group, so cleanup reaches the agents too
    try:
        spawn("temporal","server","start-dev","--headless","--db-filename",str(tmp/"t.db"))
        while socket.socket().connect_ex(("127.0.0.1",7233)): await asyncio.sleep(0.5)
        spawn(sys.executable,"-m","graphtory.cli","worker"); spawn(sys.executable,"-m","graphtory.cli","mcp")
        await asyncio.sleep(6)
        subprocess.run(["temporal","worker","deployment","set-current-version","--deployment-name","graphtory","--build-id","demo","--yes"],env=env,check=True,capture_output=True)
        client=await Client.connect("localhost:7233"); t0=time.time()
        res=await asyncio.gather(*[one(client,i,r,t0) for i,r in enumerate(repos)],return_exceptions=True)
        print("N",N,"slots",os.environ.get("GRAPHTORY_MAX_MODEL_CALLS"),"wall",int(time.time()-t0))
        for x in res: print(" ",x)
        print(" fixed:",[ "a + b" in (r/"calc.py").read_text() for r in repos])
        import sqlite3
        db=sqlite3.connect(str(tmp/"shared.db"))
        for rid,n,secs in db.execute("select run_id,node_id,json_extract(data,'$.secs') from events where type='node_finished' and json_extract(data,'$.secs') is not null"): print("  node",rid[-6:],n,secs)
    finally:
        for p in procs:  # the worker shuts down gracefully (it waits for a running agent), so do not wait on it
            with contextlib.suppress(ProcessLookupError):
                os.killpg(p.pid, signal.SIGKILL)
asyncio.run(main())
