"""Executable entrypoint exit semantics (docs/spec/v0.5.md 4.1.1).

A declared ``Int`` ``main`` reports its result as the host's exit status,
normalized modulo 256, and stops printing it.  Everything that is *not* a
process boundary keeps handing back the raw value: the embedding API,
``compile_and_exec`` and the generic sandbox are libraries, and a library that
can end its caller's process is a defect rather than a feature.

Backend-level behavior (standalone compiled Python, Node script and Node ESM)
is asserted in ``test_main_result_compatibility.py``, and every boundary that
has a process status is compared against the others in ``conformance/v0.5``.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from geno.api import RunConfig, run
from geno.compiler import compile_and_exec, compile_to_python
from geno.entrypoint import EntrypointResultKind
from geno.exit_status import exit_status_for_int_result
from geno.js_compiler import compile_to_js
from geno.tests._script_runner import GENERATED_PROGRAM_TIMEOUT

_MODE_ARGS = [
    pytest.param((), id="process"),
    pytest.param(("--unsafe",), id="direct"),
    pytest.param(("--json",), id="json"),
]


def _run_cli(
    tmp_path: Path, source: str, *mode_args: str, name: str = "App.geno"
) -> subprocess.CompletedProcess[str]:
    app = tmp_path / name
    app.write_text(source, encoding="utf-8")
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "geno",
            "run",
            "--no-check-examples",
            *mode_args,
            str(app),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )


# ---------------------------------------------------------------------------
# Normalization
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "status"),
    [
        (0, 0),
        (2, 2),
        (255, 255),
        (256, 0),
        (258, 2),
        (-1, 255),
        (-256, 0),
        (-257, 255),
    ],
)
def test_exit_status_is_mathematical_modulo_256(value: int, status: int) -> None:
    """C-style truncation would leave ``-1`` negative, which no status can be."""
    assert exit_status_for_int_result(value) == status


@pytest.mark.parametrize("mode_args", _MODE_ARGS)
@pytest.mark.parametrize(
    ("returned", "status"),
    [
        pytest.param("258", 2, id="above-255"),
        pytest.param("0 - 1", 255, id="negative"),
    ],
)
def test_every_lane_normalizes_an_out_of_range_result(
    tmp_path: Path, mode_args: tuple[str, ...], returned: str, status: int
) -> None:
    result = _run_cli(
        tmp_path,
        f"func main() -> Int\n    return {returned}\nend func\n",
        *mode_args,
    )

    assert result.returncode == status
    assert result.stderr == ""


@pytest.mark.parametrize("mode_args", [_MODE_ARGS[0], _MODE_ARGS[1]])
def test_a_result_too_wide_to_print_still_reports_its_status(
    tmp_path: Path, mode_args: tuple[str, ...]
) -> None:
    """A valid ``Int`` can be far wider than CPython will render as a string.

    ``max_integer_bits`` admits roughly 10_000 digits, while ``str()`` refuses
    an integer past 4_300, so any lane that renders or serializes the result
    before reducing it dies in transport instead of exiting.  ``2 ** 16000 + 7``
    is 4_817 digits, comfortably either side of both limits.

    ``--json`` additionally reports the full numeric value; that envelope is
    covered in ``test_large_integer_json.py``.
    """
    result = _run_cli(
        tmp_path,
        "func main() -> Int\n    return 2 ** 16000 + 7\nend func\n",
        *mode_args,
    )

    assert result.returncode == 7, result.stderr
    assert result.stderr == ""
    assert result.stdout == ""


# ---------------------------------------------------------------------------
# The raw value never gets normalized
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("returned", "raw", "status"),
    [
        pytest.param("258", 258, 2, id="above-255"),
        pytest.param("0 - 1", -1, 255, id="negative"),
    ],
)
def test_json_reports_the_raw_value_beside_a_normalized_status(
    tmp_path: Path, returned: str, raw: int, status: int
) -> None:
    """The single easiest mistake here is normalizing the envelope's value too."""
    result = _run_cli(
        tmp_path,
        f"func main() -> Int\n    return {returned}\nend func\n",
        "--json",
    )

    assert result.returncode == status
    assert result.stderr == ""
    payload = json.loads(result.stdout)
    assert payload["value"] == raw
    assert payload["ok"] is True
    assert payload["diagnostics"] == []


def test_embedding_run_reports_the_raw_value_and_does_not_exit() -> None:
    """``geno.api.run`` is the embedding contract: it may never end the host."""
    result = run(
        "func main() -> Int\n    return 258\nend func\n",
        config=RunConfig(check_examples=False),
    )

    assert result.ok is True
    assert result.value == 258
    assert result.value_raw == 258
    assert result.entrypoint_kind is EntrypointResultKind.INT
    # Reached at all only because the call above returned.
    assert True


def test_compile_and_exec_with_a_timeout_returns_the_raw_value() -> None:
    """A timeout routes through ProcessSandbox, which must stay status-free."""
    globals_dict = compile_and_exec(
        "func main() -> Int\n    return 258\nend func\n",
        typecheck=True,
        sandboxed=True,
        timeout=30.0,
    )

    assert globals_dict["__result__"] == 258
    # The caller keeps running, which is the whole point of the assertion above.
    assert (
        compile_and_exec(
            "func main() -> Int\n    return 1\nend func\n",
            timeout=30.0,
        )["__result__"]
        == 1
    )


def test_compile_and_exec_in_process_leaves_main_to_the_caller() -> None:
    """Without a timeout it execs in place and hands back the full globals.

    It does not run ``main``, so there is no result to mistake for a status;
    calling it returns the raw value and the caller keeps going.
    """
    globals_dict = compile_and_exec(
        "func main() -> Int\n    return 258\nend func\n",
        timeout=None,
    )

    assert "__result__" not in globals_dict
    assert globals_dict["main"]() == 258


# ---------------------------------------------------------------------------
# Classification drives the status, so every form that resolves to Int counts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode_args", _MODE_ARGS)
@pytest.mark.parametrize(
    ("source", "status"),
    [
        pytest.param(
            "type Status = Int\nfunc main() -> Status\n    return 2\nend func\n",
            2,
            id="alias-to-int",
        ),
        pytest.param(
            "async func main() -> Int\n    return 2\nend func\n",
            2,
            id="async-main",
        ),
        pytest.param(
            "async func twice(x: Int) -> Int\n"
            "    return x * 2\n"
            "end func\n"
            "\n"
            "func main() -> Int\n"
            "    return await twice(1)\n"
            "end func\n",
            2,
            id="sync-main-that-awaits",
        ),
    ],
)
def test_a_resolved_int_result_sets_the_status(
    tmp_path: Path, mode_args: tuple[str, ...], source: str, status: int
) -> None:
    result = _run_cli(tmp_path, source, *mode_args)

    assert result.returncode == status, result.stderr
    assert result.stderr == ""


@pytest.mark.parametrize("mode_args", [_MODE_ARGS[0], _MODE_ARGS[1]])
def test_an_unawaited_async_result_is_not_a_status(
    tmp_path: Path, mode_args: tuple[str, ...]
) -> None:
    """A sync ``main`` returning an async value keeps its declared type.

    It is neither ``Int`` nor ``Unit``, so it is displayed and exits 0 rather
    than being awaited on the program's behalf.
    """
    result = _run_cli(
        tmp_path,
        "async func twice(x: Int) -> Int\n"
        "    return x * 2\n"
        "end func\n"
        "\n"
        "func main() -> Async[Int]\n"
        "    return twice(1)\n"
        "end func\n",
        *mode_args,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == "=> <async>\n"


@pytest.mark.parametrize("mode_args", _MODE_ARGS)
def test_a_missing_main_exits_zero(tmp_path: Path, mode_args: tuple[str, ...]) -> None:
    result = _run_cli(
        tmp_path,
        "func helper() -> Int\n    example () -> 1\n\n    return 1\nend func\n",
        *mode_args,
    )

    assert result.returncode == 0, result.stderr
    assert result.stderr == ""


@pytest.mark.parametrize("mode_args", _MODE_ARGS)
def test_only_the_entry_module_owns_the_status(
    tmp_path: Path, mode_args: tuple[str, ...]
) -> None:
    """An imported ``main`` is an ordinary function, so it sets no status."""
    (tmp_path / "Lib.geno").write_text(
        "func main() -> Int\n    return 3\nend func\n", encoding="utf-8"
    )
    result = _run_cli(tmp_path, "import Lib\n", *mode_args)

    assert result.returncode == 0, result.stderr
    assert result.stderr == ""


# ---------------------------------------------------------------------------
# A normal nonzero status is not an error report
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode_args", [_MODE_ARGS[0], _MODE_ARGS[1]])
def test_a_nonzero_status_carries_no_traceback_and_no_result_line(
    tmp_path: Path, mode_args: tuple[str, ...]
) -> None:
    result = _run_cli(
        tmp_path,
        'func main() -> Int\n    print("work done")\n    return 2\nend func\n',
        *mode_args,
    )

    assert result.returncode == 2
    # The result is the status, so printing it as well would show the number
    # the process is about to exit with.
    assert result.stdout == "work done\n"
    assert result.stderr == ""


@pytest.mark.parametrize("mode_args", [_MODE_ARGS[0], _MODE_ARGS[1]])
def test_output_written_before_a_nonzero_result_still_arrives(
    tmp_path: Path, mode_args: tuple[str, ...]
) -> None:
    """Any immediate-termination primitive on this path would drop the buffer."""
    lines = "\n".join(f'    print("line {index}")' for index in range(200))
    result = _run_cli(
        tmp_path,
        f"func main() -> Int\n{lines}\n    return 7\nend func\n",
        *mode_args,
    )

    assert result.returncode == 7
    assert result.stdout.splitlines() == [f"line {index}" for index in range(200)]
    assert result.stderr == ""


def test_an_uncaught_error_still_exits_one_with_a_diagnostic(
    tmp_path: Path,
) -> None:
    """A failure is not a result, so it keeps the error status and the text."""
    result = _run_cli(tmp_path, "func main() -> Int\n    return 1 / 0\nend func\n")

    assert result.returncode == 1
    assert "zero" in result.stderr.lower()


def test_watch_reports_a_nonzero_status_and_keeps_watching(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Watch mode is a long-running host: a program's status must not end it.

    ``run_file`` returning the status rather than raising it is what makes this
    work, so this is the regression test for the difference.
    """
    from geno.cli import watch as watch_command

    app = tmp_path / "App.geno"
    app.write_text("func main() -> Int\n    return 7\nend func\n", encoding="utf-8")

    def stop_after_the_first_run(_seconds: float) -> None:
        raise KeyboardInterrupt

    # `watch_run` imports `time` lazily, so the patch goes on the module it
    # reaches. `--unsafe` keeps the run in this process, where nothing else
    # sleeps and the poll below is the only caller.
    monkeypatch.setattr(time, "sleep", stop_after_the_first_run)

    with pytest.raises(KeyboardInterrupt):  # `main` ends the process by SIGINT
        watch_command.watch_run(str(app), unsafe=True)

    captured = capsys.readouterr().out
    assert "Process exited with status 7" in captured
    assert "Watch mode stopped." in captured


# ---------------------------------------------------------------------------
# Ctrl+C
# ---------------------------------------------------------------------------

_SPIN = """func spin(n: Int) -> Int
    example 1 -> 1
    var i = n
    while true do
        i = (i + 1) % 1000
    end while
    return i
end func

{prefix}func main() -> Unit
    print("start")
    print(spin(1))
end func
"""

# Runs a host program and presses Ctrl+C, for this process alone, once a thread
# is inside the function named by the first argument. Before Python 3.12 the
# interpreter runs a program on a thread of its own, with a larger stack.
_CTRL_C = """
import os, signal, sys, threading, time

def press(name):
    while True:
        for frame in sys._current_frames().values():
            while frame is not None:
                if frame.f_code.co_name == name:
                    os.kill(os.getpid(), signal.SIGINT)
                    return
                frame = frame.f_back
        time.sleep(0.01)

threading.Thread(target=press, args=(sys.argv.pop(1),), daemon=True).start()
from geno.__main__ import main
raise SystemExit(main(sys.argv[1:]))
"""


def _assert_ended_by_ctrl_c(status: int, stderr: str) -> None:
    assert stderr == ""
    # Ended by the signal itself, which a shell reports as status 130.
    assert status == (-signal.SIGINT if os.name == "posix" else 130)


@pytest.mark.skipif(os.name != "posix", reason="POSIX signals")
@pytest.mark.parametrize(
    ("command", "inside", "stdout"),
    [
        pytest.param(["run"], "_wait_for_worker_tree", "", id="run"),
        pytest.param(["run", "--unsafe"], "_exec_while", "start\n", id="unsafe"),
        pytest.param(
            ["run", "--json", "--cap", "print", "--max-steps", "999999999"],
            "_exec_while",
            "",
            id="json",
        ),
        pytest.param(["test"], "_exec_while", "", id="test"),
        pytest.param(
            ["test", "--backend", "python"], "_run_cases", "", id="test-python"
        ),
        pytest.param(["test", "--watch"], "_exec_while", None, id="test-watch"),
        pytest.param(["watch"], "_wait_for_worker_tree", None, id="watch"),
        pytest.param(["watch", "--unsafe"], "_exec_while", None, id="watch-unsafe"),
    ],
)
def test_ctrl_c_ends_a_command_without_a_traceback(
    tmp_path: Path, command: list[str], inside: str, stdout: str | None
) -> None:
    app = tmp_path / "App.geno"
    app.write_text(_SPIN.format(prefix=""), encoding="utf-8")
    if command[0] == "run":
        command = [*command, "--no-check-examples"]
    result = subprocess.run(
        [sys.executable, "-c", _CTRL_C, inside, *command, str(app)],
        capture_output=True,
        text=True,
        timeout=GENERATED_PROGRAM_TIMEOUT,
    )
    _assert_ended_by_ctrl_c(result.returncode, result.stderr)
    if stdout is None:
        assert result.stdout.endswith("\nWatch mode stopped.\n")
    else:
        assert result.stdout == stdout


def test_a_second_ctrl_c_ends_a_command_as_the_first_does(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`npm run` passes Ctrl+C on to a command that the terminal interrupts too."""
    from geno import __main__ as cli

    presses = iter([True, True, False])

    def press(*_args: object) -> int:
        if next(presses):
            raise KeyboardInterrupt
        return 130

    monkeypatch.setattr(cli, "dispatch_args", press)
    monkeypatch.setattr(cli, "end_by_interrupt", press)
    assert cli.main(["check", "App.geno"]) == 130


def _compiled_command(tmp_path: Path, backend: str, source: str) -> list[str]:
    """Compile *source* and return the command that runs it, output unbuffered."""
    if backend == "python":
        artifact = tmp_path / "app.py"
        artifact.write_text(compile_to_python(source), encoding="utf-8")
        return [sys.executable, "-u", str(artifact), "--cap", "print"]
    if shutil.which("node") is None:
        pytest.skip("Node.js not found")
    artifact = tmp_path / "app.js"
    artifact.write_text(compile_to_js(source), encoding="utf-8")
    return ["node", str(artifact), "--cap", "print"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX signals")
@pytest.mark.parametrize("prefix", ["", "async "], ids=["sync", "async"])
@pytest.mark.parametrize("backend", ["python", "js"])
def test_ctrl_c_ends_a_compiled_program_without_a_traceback(
    tmp_path: Path, backend: str, prefix: str
) -> None:
    """An async ``main`` ends too: ``asyncio.run`` would only cancel its task."""
    command = _compiled_command(tmp_path, backend, _SPIN.format(prefix=prefix))
    process = subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    try:
        assert process.stdout is not None
        assert process.stdout.readline() == "start\n"
        process.send_signal(signal.SIGINT)
        _, stderr = process.communicate(timeout=GENERATED_PROGRAM_TIMEOUT)
    finally:
        process.kill()
        process.wait()
    _assert_ended_by_ctrl_c(process.returncode, stderr)


@pytest.mark.skipif(os.name != "posix", reason="POSIX signals")
@pytest.mark.parametrize(
    "program",
    [
        "from geno.__main__ import main; raise SystemExit(main(['serve', *argv]))",
        "from geno.cli.serve import hosted_main; hosted_main()",
    ],
    ids=["geno-serve-command", "geno-serve-script"],
)
def test_ctrl_c_ends_the_hosted_server_after_its_shutdown(program: str) -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = str(probe.getsockname()[1])
    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            f"from sys import argv; argv = argv[1:]; {program}",
            "--port",
            port,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, "GENO_SKIP_STARTUP_CHECKS": "1"},
    )
    try:
        assert process.stderr is not None
        while "Serving Geno runtime" not in process.stderr.readline():
            assert process.poll() is None
        process.send_signal(signal.SIGINT)
        _, stderr = process.communicate(timeout=GENERATED_PROGRAM_TIMEOUT)
    finally:
        process.kill()
        process.wait()
    _assert_ended_by_ctrl_c(process.returncode, stderr)


# ---------------------------------------------------------------------------
# Output that cannot be written
# ---------------------------------------------------------------------------

_ENDLESS = """\
{prefix}func main() -> Unit
    var i = 0
    while true do
        print(i)
        i += 1
    end while
end func
"""


@pytest.mark.skipif(os.name != "posix", reason="POSIX pipes")
@pytest.mark.parametrize("prefix", ["", "async "], ids=["sync", "async"])
@pytest.mark.parametrize("backend", ["python", "js"])
def test_a_compiled_program_ends_quietly_when_its_reader_leaves(
    tmp_path: Path, backend: str, prefix: str
) -> None:
    """``program | head -1`` ends, also for a program that never would."""
    command = _compiled_command(tmp_path, backend, _ENDLESS.format(prefix=prefix))
    process = subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    try:
        assert process.stdout is not None
        assert process.stdout.readline() == "0\n"
        process.stdout.close()
        assert process.wait(timeout=GENERATED_PROGRAM_TIMEOUT) == 1
        assert process.stderr is not None
        assert process.stderr.read() == ""
    finally:
        process.kill()
        process.communicate()


def _run_on_a_full_device(command: list[str]) -> subprocess.CompletedProcess[str]:
    if not os.path.exists("/dev/full"):
        pytest.skip("needs /dev/full")
    env = {k: v for k, v in os.environ.items() if k != "PYTHONUNBUFFERED"}
    with open("/dev/full", "wb") as full:
        return subprocess.run(
            command,
            stdout=full,
            stderr=subprocess.PIPE,
            env=env,
            text=True,
            timeout=GENERATED_PROGRAM_TIMEOUT,
            check=False,
        )


@pytest.mark.parametrize("buffered", [True, False], ids=["buffered", "unbuffered"])
@pytest.mark.parametrize(
    "source",
    [
        'func main() -> Unit\n    print("hello")\nend func\n',
        'func main() -> String\n    return "hello"\nend func\n',
        'func main() -> Int\n    print("hello")\n    return 7\nend func\n',
    ],
    ids=["print", "result", "status"],
)
@pytest.mark.parametrize("backend", ["python", "js"])
def test_a_compiled_program_reports_output_it_cannot_write(
    tmp_path: Path, backend: str, source: str, buffered: bool
) -> None:
    command = _compiled_command(tmp_path, backend, source)
    if buffered and backend == "python":
        command.remove("-u")
    result = _run_on_a_full_device(command)
    assert result.stderr.startswith("Error: cannot write output: ")
    assert "no space left on device" in result.stderr.lower()
    assert result.stderr.count("\n") == 1
    assert result.returncode == 1


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (
            "    let xs = [1]\n    print(xs[4])\n    return Ok(())\n",
            "Runtime Error: Index 4 out of bounds for list of length 1\n",
        ),
        ('    return Err("bad")\n', "Error: bad\n"),
    ],
    ids=["failure", "err"],
)
def test_lost_output_does_not_hide_why_a_compiled_program_failed(
    tmp_path: Path, body: str, message: str
) -> None:
    source = (
        f'func main() -> Result[Unit, String]\n    print("hello")\n{body}end func\n'
    )
    command = _compiled_command(tmp_path, "python", source)
    command.remove("-u")
    result = _run_on_a_full_device(command)
    assert result.stderr.startswith("Error: cannot write output: ")
    assert result.stderr.endswith(message)
    assert "Traceback" not in result.stderr
    assert result.returncode == 1
