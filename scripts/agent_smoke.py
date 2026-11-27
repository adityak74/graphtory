"""Live smoke test for one agent adapter: `uv run python scripts/agent_smoke.py opencode|agy|codex|claude`.
Makes a throwaway git repo and a private MCP server (temp GRAPHTORY_HOME, a free port), then runs three tiny nodes:
build (write hello.txt with a shell command and git add it), mcp (call get_run_state), review (verdict on the diff).
Judged by what lands on disk and in the MCP server's log, not by what the agent says. Costs a few cents."""
import asyncio
import os
import socket
import subprocess
import sys
import tempfile
import time

from graphtory.mcp_server import scoped_url
from graphtory.plan import Node
from graphtory.plugins import load_adapter

SERVE = ("import os,sys; from graphtory.mcp_server import build_server; h=os.environ['GRAPHTORY_HOME']; "
         "build_server(h+'/shared.db', h+'/notes').run(transport='streamable-http', host='127.0.0.1', port=int(sys.argv[1]))")


async def main(name: str) -> int:
    tmp = tempfile.mkdtemp(prefix="graphtory-smoke-")
    repo, home = f"{tmp}/repo", f"{tmp}/home"
    os.makedirs(repo), os.makedirs(home)
    for c in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "init"]):
        subprocess.run(["git", "-c", "user.name=s", "-c", "user.email=s@x", *c], cwd=repo, check=True)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    log = open(f"{tmp}/mcp.log", "w")
    srv = subprocess.Popen([sys.executable, "-c", SERVE, str(port)], env={**os.environ, "GRAPHTORY_HOME": home},
                           stdout=log, stderr=subprocess.STDOUT)
    try:
        for _ in range(100):
            with socket.socket() as s:
                if s.connect_ex(("127.0.0.1", port)) == 0:
                    break
            time.sleep(0.1)
        url = scoped_url(f"http://127.0.0.1:{port}/mcp", home, "smoke")
        a, model = load_adapter(name), os.environ.get("SMOKE_MODEL")
        checks = {}

        r = await a.run(Node(id="build", kind="build", agent=name, model=model),
                        "Run this shell command in your working directory: python3 -c \"open('hello.txt','w').write('hi')\" "
                        "then run: git add hello.txt. Reply with one short line.", repo, url)
        staged = subprocess.run(["git", "diff", "--cached", "--name-only"], cwd=repo, capture_output=True, text=True).stdout
        body = open(f"{repo}/hello.txt").read().strip() if os.path.exists(f"{repo}/hello.txt") else None
        checks["build"] = (r.status == "pass" and body == "hi" and "hello.txt" in staged, f"{r.status} file={body!r} staged={staged.strip()!r} cost={r.cost_usd}")

        r = await a.run(Node(id="mcp", kind="context", agent=name, model=model),
                        'Call the graphtory MCP tool get_run_state with run_id="smoke" and reply with its raw result in one line.',
                        repo, url)
        log.flush()
        # an empty run's state is {"nodes":{},"facts":[],...}; the server log shows the agent connected
        seen = "POST /mcp?run=smoke" in open(f"{tmp}/mcp.log").read()
        ok = r.status == "pass" and seen and all(k in r.output for k in ('"nodes"', '"facts"', '"outputs"'))
        checks["mcp"] = (ok, f"{r.status} server saw requests={seen} reply={r.output[-200:]!r}")

        r = await a.run(Node(id="review", kind="review", agent=name, model=model),
                        "Review the staged change (git diff --cached): it should add hello.txt containing hi. Be brief.", repo, url)
        checks["review"] = (r.status == "pass", f"{r.status} tail={r.output[-120:]!r}")
    finally:
        srv.terminate()
    for k, (ok, why) in checks.items():
        print(f"{'OK  ' if ok else 'FAIL'} {name} {k}: {why}")
    print(f"(scratch: {tmp})")
    return 0 if all(ok for ok, _ in checks.values()) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1])))
