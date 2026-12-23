"""A worker ends with its parent and at its own limits."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from geno.sandbox import ProcessSandbox, ProcessSandboxConfig, TimeoutError

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX signals")

REPO_ROOT = Path(__file__).resolve().parents[2]

SPIN = "while True:\n    pass\n"
SPIN_PROGRAM = """func main() -> Int
  var i = 0
  while true do
    i = i + 1
  end while
  return i
end func
"""

# `geno run` with the worker pid reported, and one of the two guards removed,
# so that each is shown to end the worker without the other.
LAUNCHER = """
import signal, subprocess, sys
if hasattr(signal, "SIGHUP"):  # ignored when the test run itself is under nohup
    signal.signal(signal.SIGHUP, signal.SIG_DFL)
import geno.sandbox as sandbox
if {no_worker_guard}:
    script = sandbox.ProcessSandbox._WORKER_SCRIPT
    call = script.index("    _bind_lifetime_to_parent(config")
    end = script.index("\\n", call)
    sandbox.ProcessSandbox._WORKER_SCRIPT = script[:call] + script[end:]
real_popen = subprocess.Popen
def popen(*args, **kwargs):
    process = real_popen(*args, **kwargs)
    print(process.pid, flush=True)
    return process
subprocess.Popen = popen
from geno.__main__ import main
sys.argv = ["geno", "run", "--timeout", "60", {program!r}]
main()
"""

# One request to `geno serve`, with the worker pid reported.
SERVER_LAUNCHER = """
import multiprocessing.context as context
real_start = context.SpawnProcess.start
def start(self):
    real_start(self)
    print(self.pid, flush=True)
context.SpawnProcess.start = start
from geno.api import RunConfig
from geno.server import _execute_run_with_wall_timeout
config = RunConfig(timeout=60, max_steps=10**9)
_execute_run_with_wall_timeout({program!r}, config, "<http>", 60)
"""


def _is_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # An orphan's zombie may wait for a container's init to reap it.
    state = subprocess.run(
        ["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True
    ).stdout.strip()
    return bool(state) and not state.startswith("Z")


@pytest.mark.parametrize(
    ("signame", "no_worker_guard"),
    [
        ("SIGTERM", True),
        ("SIGHUP", True),
        ("SIGINT", True),
        pytest.param(
            "SIGKILL",
            False,
            marks=pytest.mark.skipif(
                not sys.platform.startswith("linux"), reason="PR_SET_PDEATHSIG"
            ),
        ),
    ],
)
def test_a_signal_that_ends_geno_run_ends_its_worker(
    tmp_path: Path, signame: str, no_worker_guard: bool
):
    program = tmp_path / "spin.geno"
    program.write_text(SPIN_PROGRAM, encoding="utf-8")
    script = LAUNCHER.format(no_worker_guard=no_worker_guard, program=str(program))
    _assert_worker_ends_with(script, getattr(signal, signame))


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="PR_SET_PDEATHSIG")
def test_sigkill_of_the_server_ends_its_request_worker():
    script = SERVER_LAUNCHER.format(program=SPIN_PROGRAM)
    _assert_worker_ends_with(script, signal.SIGKILL)


def _assert_worker_ends_with(script: str, signum: int) -> None:
    """Run *script*, which prints its worker's pid, and end it with *signum*."""
    parent = subprocess.Popen(
        [sys.executable, "-c", script],
        cwd=REPO_ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    assert parent.stdout is not None
    worker = int(parent.stdout.readline())
    try:
        time.sleep(1.0)
        assert _is_running(worker)
        parent.send_signal(signum)
        assert parent.wait(timeout=30) == -signum
        deadline = time.monotonic() + 10
        while _is_running(worker) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not _is_running(worker)
    finally:
        parent.kill()
        parent.stdout.close()
        parent.wait()
        try:
            os.kill(worker, signal.SIGKILL)
        except ProcessLookupError:
            pass


def test_the_worker_times_itself_out_when_the_parent_cannot(monkeypatch):
    monkeypatch.setattr(ProcessSandbox, "_ORPHAN_GRACE_SECONDS", 0.0)
    monkeypatch.setattr(
        ProcessSandbox, "_terminate_worker_on_timeout", lambda *_args: None
    )
    sandbox = ProcessSandbox(ProcessSandboxConfig(timeout=2.0, strict=False))
    with pytest.raises(TimeoutError, match=r"timed out after 2\.0 seconds") as caught:
        sandbox.execute("print('before')\n" + SPIN)
    assert caught.value.partial_output == "before\n"


def test_the_cpu_limit_is_reported_as_a_limit():
    sandbox = ProcessSandbox(
        ProcessSandboxConfig(timeout=60.0, max_cpu_time=1, strict=False)
    )
    _result, output, error = sandbox.execute("print('before')\n" + SPIN)
    assert output == "before\n"
    assert error == "resource_limit: CPU time limit exceeded (1 seconds)"
