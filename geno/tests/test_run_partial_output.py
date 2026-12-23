"""`geno run` keeps output printed before an uncaught runtime error (#130)."""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]

PROGRAM = """func main() -> Unit
    print("before")
    let xs = [1, 2]
    print(xs[5])
end func
"""


@pytest.mark.parametrize(
    "flags",
    [[], ["--unsafe"], ["--unsafe", "--cap", "print"]],
    ids=["process-sandbox", "unsafe", "unsafe-cap-print"],
)
def test_output_before_runtime_error_is_printed(tmp_path: Path, flags: list[str]):
    program = tmp_path / "prog.geno"
    program.write_text(PROGRAM, encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-m", "geno", "run", *flags, str(program)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 1
    assert result.stdout == "before\n"
    assert "out of bounds" in result.stderr


def test_json_envelope_keeps_output_before_runtime_error(tmp_path: Path):
    import json

    program = tmp_path / "prog.geno"
    program.write_text(PROGRAM, encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-m", "geno", "run", "--json", "--cap", "print", str(program)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    envelope = json.loads(result.stdout)
    assert envelope["ok"] is False
    assert envelope["output"] == "before\n"


SPIN_PROGRAM = """func spin(n: Int) -> Int
    example (-1) -> -1
    var i = n
    while i >= 0 do
        i = i + 1
    end while
    return i
end func

func main() -> Int
    print("before")
    return spin(1)
end func
"""


def test_output_before_process_timeout_is_printed(tmp_path: Path):
    program = tmp_path / "prog.geno"
    program.write_text(SPIN_PROGRAM, encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-m", "geno", "run", "--timeout", "2", str(program)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 1
    assert result.stdout == "before\n"
    assert "timed out" in result.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="stdout is in text mode there")
@pytest.mark.parametrize("flags", [[], ["--unsafe"]], ids=["process", "unsafe"])
def test_carriage_returns_are_printed_as_written(tmp_path: Path, flags: list[str]):
    program = tmp_path / "prog.geno"
    program.write_text(
        'func main() -> Unit\n    print("a\\rb")\n    print("c\\r\\nd")\nend func\n',
        encoding="utf-8",
    )
    result = subprocess.run(
        [sys.executable, "-m", "geno", "run", *flags, str(program)],
        cwd=REPO_ROOT,
        capture_output=True,
        timeout=120,
        check=False,
    )
    assert result.stdout == b"a\rb\nc\r\nd\n", result.stderr


FAILING_EXAMPLE_PROGRAM = """func noisy(n: Int) -> Int
    example (1) -> 99
    print("from example")
    return n
end func

func main() -> Int
    return noisy(1)
end func
"""


def test_failed_example_output_is_not_program_output():
    from geno.api import RunConfig, run

    result = run(FAILING_EXAMPLE_PROGRAM, config=RunConfig(capabilities={"print"}))
    assert not result.ok
    assert result.output == ""


STREAM_PROGRAM = """func note(n: Int) -> Int
    example 1 -> 1
    print("example output")
    return n
end func

func main() -> Unit
    print("first")
    sleep_ms(3000)
    print("second")
end func
"""


def test_unsafe_output_is_shown_as_it_is_printed(tmp_path: Path):
    program = tmp_path / "prog.geno"
    program.write_text(STREAM_PROGRAM, encoding="utf-8")
    with subprocess.Popen(
        [sys.executable, "-m", "geno", "run", "--unsafe", str(program)],
        cwd=REPO_ROOT,
        stdout=subprocess.PIPE,
        text=True,
    ) as process:
        assert process.stdout is not None
        lines = [(line, time.monotonic()) for line in process.stdout]
    # The example's output never shows, and the lines come 3 s apart.
    assert [line for line, _at in lines] == ["first\n", "second\n"]
    assert lines[1][1] - lines[0][1] > 1


def test_unsafe_output_survives_a_reader_that_leaves(tmp_path: Path):
    program = tmp_path / "prog.geno"
    program.write_text(
        "func main() -> Unit\n"
        "    for i in range(0, 15000) do\n        print(i)\n    end for\n"
        "end func\n",
        encoding="utf-8",
    )
    with subprocess.Popen(
        [sys.executable, "-m", "geno", "run", "--unsafe", str(program)],
        cwd=REPO_ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ) as process:
        assert process.stdout is not None and process.stderr is not None
        assert process.stdout.readline() == "0\n"
        process.stdout.close()
        assert process.stderr.read() == ""
    assert process.returncode == 1


@pytest.mark.skipif(sys.platform == "win32", reason="needs a POSIX shell")
@pytest.mark.parametrize("flags", [[], ["--unsafe"]], ids=["process", "unsafe"])
@pytest.mark.parametrize(
    ("result_type", "value", "expected"),
    [
        ("Int", "7", (7, "")),
        ("Result[Unit, String]", 'Err("bad")', (1, "Error: bad\n")),
    ],
)
def test_a_program_runs_with_stdout_closed(
    tmp_path: Path,
    flags: list[str],
    result_type: str,
    value: str,
    expected: tuple[int, str],
):
    program = tmp_path / "prog.geno"
    program.write_text(
        f'func main() -> {result_type}\n    print("lost")\n'
        f"    return {value}\nend func\n",
        encoding="utf-8",
    )
    command = [sys.executable, "-m", "geno", "run", *flags, str(program)]
    result = subprocess.run(
        ["sh", "-c", 'exec "$@" >&-', "sh", *command],
        cwd=REPO_ROOT,
        stderr=subprocess.PIPE,
        text=True,
        timeout=120,
        check=False,
    )
    assert (result.returncode, result.stderr) == expected


def test_a_timeout_longer_than_a_thread_can_wait(tmp_path: Path):
    (tmp_path / "prog.geno").write_text(
        'func main() -> Unit\n    print("hi")\nend func\n'
    )
    result = subprocess.run(
        [sys.executable, "-m", "geno", "run", "--timeout", "1e30", "prog.geno"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert (result.returncode, result.stdout, result.stderr) == (0, "hi\n", "")
