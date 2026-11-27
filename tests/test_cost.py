import asyncio
import http.server
import json
import os
import threading
import time
import uuid

import pytest
from temporalio import activity
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment, WorkflowEnvironment
from temporalio.worker import Worker

import graphtory.runner.activities as A
import graphtory.runner.workflow as W
from graphtory.plan import Signal
from graphtory.plugins import AgentResult
from test_activities import env, req, run  # noqa: F401
from test_workflow import PLAN, Stubs


def sig(i="s", t=30):
    return Signal(id=i, description="d", command="true", timeout_s=t)


def hook(tmp_path, body):
    f = tmp_path / "hook.sh"
    f.write_text("#!/bin/bash\n" + body)
    f.chmod(0o755)
    return str(f)


def test_ci_key_stable_across_retry_and_hook_called_once_per_signal(tmp_path, monkeypatch):
    log = tmp_path / "log"
    # exits 0 like the real script does when the run already exists and it reattaches
    monkeypatch.setenv("GRAPHTORY_CI_CMD", hook(tmp_path, f'echo "$GRAPHTORY_CI_KEY $GRAPHTORY_VISIT" >> {log}\nexit 0\n'))
    a = A._verify_ci("r1", [sig("a"), sig("b")], 2)
    b = A._verify_ci("r1", [sig("a"), sig("b")], 2)  # simulated Temporal retry
    assert all(r.passed for r in a + b)
    toks = log.read_text().split()
    keys, visits = toks[0::2], toks[1::2]
    assert keys[:2] == keys[2:] and len(set(keys)) == 2 and set(visits) == {"2"}
    A._verify_ci("r1", [sig("a")], 3)  # a new visit is a new key
    assert log.read_text().split()[-2] not in keys


def test_ci_budget_exhaustion_fails_fast_and_kills_group(tmp_path, monkeypatch):
    pidf = tmp_path / "pid"
    monkeypatch.setenv("GRAPHTORY_CI_CMD", hook(tmp_path, f"sleep 60 &\necho $! > {pidf}\nwait\n"))
    monkeypatch.setenv("GRAPHTORY_VERIFY_BUDGET_S", "1")
    t = time.time()
    with pytest.raises(ApplicationError) as e:
        A._verify_ci("r1", [sig("a", 100), sig("b", 100)])
    assert e.value.non_retryable and e.value.type == "VerifyBudget" and time.time() - t < 10
    time.sleep(0.3)
    with pytest.raises(ProcessLookupError):
        os.kill(int(pidf.read_text()), 0)  # the hook's child died with the group


def test_ci_own_timeout_is_a_fail_result(monkeypatch):
    monkeypatch.setenv("GRAPHTORY_CI_CMD", "sleep 30")
    r = A._verify_ci("r1", [sig("a", 1)])
    assert not r[0].passed and "timeout" in r[0].output


async def _co(v):
    return v


def test_output_cap_and_event_cap(env, monkeypatch):
    monkeypatch.setenv("GRAPHTORY_MAX_OUTPUT_BYTES", "1000")
    s = A._cap("x" * 5000)
    assert len(s) < 1100 and "bytes truncated" in s and s.startswith("x") and s.endswith("x")
    ev = {"run_id": "r1", "seq": 1, "type": "node_finished", "node_id": "n", "data": {"output": ["y" * 9000, {"k": "z" * 9000}]}}
    out = A._cap_event(ev)
    assert len(json.dumps(out)) <= 1000 and json.loads(json.dumps(out))["type"] == "node_finished"
    monkeypatch.setattr(A, "load_adapter", lambda n: type("F", (), {"run": staticmethod(
        lambda *a: _co(AgentResult("pass", "q" * 5000)))}))
    assert "truncated" in run(A.run_node, req(env))["output"]


def test_run_budget_and_cost_recorded(env, monkeypatch):
    monkeypatch.setenv("GRAPHTORY_FAKE_COST", "0.6")
    monkeypatch.setenv("GRAPHTORY_RUN_BUDGET_USD", "1")
    run(A.run_node, req(env, "n1"))
    run(A.run_node, req(env, "n2"))
    with pytest.raises(ApplicationError) as e:
        run(A.run_node, req(env, "n3"))
    assert e.value.type == "CapExceeded" and "run budget" in e.value.message


def test_model_semaphore_caps_concurrency(env, monkeypatch):
    monkeypatch.setenv("GRAPHTORY_MAX_MODEL_CALLS", "2")
    st = {"cur": 0, "peak": 0}

    class Slow:
        async def run(self, *a):
            st["cur"] += 1
            st["peak"] = max(st["peak"], st["cur"])
            await asyncio.sleep(0.05)
            st["cur"] -= 1
            return AgentResult("pass", "ok")

    monkeypatch.setattr(A, "load_adapter", lambda n: Slow())

    async def main():
        await asyncio.gather(*(ActivityEnvironment().run(A.run_node, req(env, f"n{i}", run_id=f"r{i}")) for i in range(6)))

    asyncio.run(main())
    assert st["peak"] == 2


def test_notify_coalesces(monkeypatch):
    got = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            got.append(json.loads(self.rfile.read(int(self.headers["Content-Length"])))["text"])
            self.send_response(200)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("GRAPHTORY_NOTIFY_URL", f"http://127.0.0.1:{srv.server_port}/")
    monkeypatch.setitem(A._notify, "last", -1e9)
    monkeypatch.setitem(A._notify, "folded", 0)
    for i in range(4):
        run(A.notify, {"i": i})
    assert len(got) == 1
    A._notify["last"] -= 10
    run(A.notify, {"i": 9})
    assert len(got) == 2 and "+3 more" in got[1]
    monkeypatch.setenv("GRAPHTORY_NOTIFY_URL", "http://127.0.0.1:1/")  # a dead endpoint is swallowed
    A._notify["last"] -= 10
    run(A.notify, {"i": 10})
    srv.shutdown()


def _wf(n_limited):
    async def main():
        stubs = Stubs()
        calls = {"n": 0}

        @activity.defn(name="run_node")
        async def run_node(r: dict) -> dict:
            if r["node"]["id"] == "proposal":
                calls["n"] += 1
                if calls["n"] <= n_limited:
                    raise ApplicationError("429", type="RateLimited", non_retryable=True)
            return {"status": "pass", "output": "o"}

        acts = [a for a in stubs.acts() if a.__name__ != "run_node"] + [run_node]
        async with await WorkflowEnvironment.start_time_skipping() as e:
            tq = f"tq-{uuid.uuid4()}"
            async with Worker(e.client, task_queue=tq, workflows=[W.TaskWorkflow], activities=acts):
                h = await e.client.start_workflow(W.TaskWorkflow.run, args=[PLAN, "alice", True],
                                                  id=f"wf-{uuid.uuid4()}", task_queue=tq)
                for _ in range(200):
                    st = await h.query(W.TaskWorkflow.state)
                    if st["paused"] or st["waiting_gate"] or "run_finished" in stubs.types():
                        break
                    await e.sleep(60)  # skips the workflow's backoff timers
                    await asyncio.sleep(0.05)
                await h.signal(W.TaskWorkflow.kill)
                return stubs, calls["n"], st
    return asyncio.run(main())


def test_workflow_auto_retries_rate_limit():
    stubs, n, st = _wf(3)
    assert n == 4 and not st["paused"] and not stubs.notes and stubs.types().count("rate_limited") == 3


def test_workflow_rate_limit_falls_back_to_human_pause():
    stubs, n, st = _wf(W.MAX_RATE_WAITS + 1)
    assert n == W.MAX_RATE_WAITS + 1 and st["paused"] and stubs.notes
