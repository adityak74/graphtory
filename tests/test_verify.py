import time

from graphtory.plan import Signal
from graphtory.verify import run_signals


def sig(cmd, t=10):
    return Signal(id="s", description="d", command=cmd, timeout_s=t)


def test_pass(tmp_path):
    r = run_signals([sig("true")], str(tmp_path))[0]
    assert r.passed and not r.flaky


def test_fail(tmp_path):
    r = run_signals([sig("false")], str(tmp_path))[0]
    assert not r.passed and not r.flaky


def test_flaky(tmp_path):
    cmd = "n=$(cat c 2>/dev/null || echo 0); echo $((n+1)) > c; [ $n -ge 1 ]"
    r = run_signals([sig(cmd)], str(tmp_path))[0]
    assert not r.passed and r.flaky


def test_timeout_fast_and_not_flaky(tmp_path):
    t0 = time.time()
    r = run_signals([sig("sleep 5", 1)], str(tmp_path))[0]
    assert time.time() - t0 < 4
    assert not r.passed and not r.flaky and "timeout" in r.output


def test_env_minimal(tmp_path, monkeypatch):
    monkeypatch.setenv("SECRET_X", "1")
    r = run_signals([sig("env")], str(tmp_path))[0]
    assert "SECRET_X" not in r.output


def test_non_utf8_output(tmp_path):
    r = run_signals([sig(r"printf '\377\376'; exit 1")], str(tmp_path), reruns=0)[0]
    assert not r.passed and not r.flaky
