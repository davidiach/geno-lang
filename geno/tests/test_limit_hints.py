"""`geno run` names the flag that raises the limit that a program ran into."""

import signal
import subprocess
import sys
from pathlib import Path

import pytest

from geno.sandbox import ProcessSandbox, ProcessSandboxConfig

OUTPUT_HINT = "Hint: the limit is {} characters; raise it with --max-output-length N."
MEMORY_HINT = (
    "Hint: the limit is {} bytes; raise it with --max-memory-bytes N (0 removes it)."
)
PRINTS = """func main() -> Unit
    for i in range(0, 20) do
        print("0123456789")
    end for
end func
"""
posix_limits = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="needs RLIMIT_AS as Linux has it"
)


def _run(tmp_path: Path, source: str, *flags: str) -> subprocess.CompletedProcess[str]:
    program = tmp_path / "main.geno"
    program.write_text(source, encoding="utf-8")
    return subprocess.run(
        [sys.executable, "-m", "geno", "run", *flags, str(program)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


@pytest.mark.parametrize("lane", [[], ["--unsafe"]], ids=["default", "unsafe"])
@pytest.mark.parametrize("limit", [5, 100])
def test_the_output_limit_names_its_flag(
    lane: list[str], limit: int, tmp_path: Path
) -> None:
    result = _run(tmp_path, PRINTS, *lane, "--max-output-length", str(limit))
    assert result.returncode == 1
    assert result.stderr.splitlines()[-2:] == [
        f"Runtime Error: Output limit exceeded ({limit} characters)",
        OUTPUT_HINT.format(limit),
    ]


@pytest.mark.parametrize("lane", [[], ["--unsafe"]], ids=["default", "unsafe"])
def test_an_entry_function_on_standard_input_has_the_same_limits(
    lane: list[str], tmp_path: Path
) -> None:
    source = PRINTS.replace("func main", '@untested("prints")\nfunc flood') + (
        "func long() -> String\n    example () -> long()\n"
        '    return string_repeat("x", 9000)\nend func\n'
    )
    for entry in ("flood", "long"):
        result = subprocess.run(
            [sys.executable, "-m", "geno", "run", "-", "--entry", entry, *lane]
            + ["--max-output-length", "100"],
            input=source,
            capture_output=True,
            text=True,
            timeout=120,
            cwd=tmp_path,
            check=False,
        )
        assert result.returncode == 1
        assert result.stderr.splitlines()[-1] == OUTPUT_HINT.format(100)


@pytest.mark.parametrize("lane", [[], ["--unsafe"]], ids=["default", "unsafe"])
def test_the_output_of_examples_and_results_has_the_same_hint(
    lane: list[str], tmp_path: Path
) -> None:
    noisy_example = """func noisy(n: Int) -> Int
    example 1 -> 1
    print("more than ten characters")
    return n
end func

func main() -> Unit
    print(noisy(1))
end func
"""
    large_result = (
        'func main() -> String\n    return string_repeat("x", 9000)\nend func\n'
    )
    for source in (noisy_example, large_result):
        result = _run(tmp_path, source, *lane, "--max-output-length", "10")
        assert result.returncode == 1
        assert result.stderr.splitlines()[-1] == OUTPUT_HINT.format(10)


@pytest.mark.parametrize("lane", [[], ["--unsafe"]], ids=["default", "unsafe"])
def test_a_panic_with_the_text_of_a_limit_gets_no_hint(
    lane: list[str], tmp_path: Path
) -> None:
    for text in (
        "Output limit exceeded (100000 characters)",
        "resource_limit: memory limit exceeded",
    ):
        source = f'func main() -> Unit\n    panic("{text}")\nend func\n'
        result = _run(tmp_path, source, *lane)
        assert result.returncode == 1
        assert result.stderr.splitlines()[-1] == f"Runtime Error: {text}"


@pytest.mark.parametrize("lane", [[], ["--unsafe"], ["--json"]])
def test_an_output_limit_of_zero_is_a_usage_error(
    lane: list[str], tmp_path: Path
) -> None:
    result = _run(tmp_path, PRINTS, *lane, "--max-output-length", "0")
    assert result.returncode == 2
    assert "argument --max-output-length: must be a positive integer" in result.stderr


def test_a_small_output_limit_does_not_cut_the_error(tmp_path: Path) -> None:
    source = 'func main() -> Unit\n    panic("the reason of the failure")\nend func\n'
    result = _run(tmp_path, source, "--max-output-length", "1")
    assert result.stderr.endswith("Runtime Error: the reason of the failure\n")


@posix_limits
def test_running_out_of_memory_names_its_flag(tmp_path: Path) -> None:
    source = """func main() -> Unit
    var parts: List[String] = []
    for i in range(0, 1000) do
        parts = append(parts, string_repeat("abcdefgh", 1000000))
    end for
    print(length(parts))
end func
"""
    limit = 200_000_000
    result = _run(tmp_path, source, "--max-memory-bytes", str(limit))
    assert result.returncode == 1
    assert result.stderr.splitlines()[-2:] == [
        "Runtime Error: resource_limit: memory limit exceeded",
        MEMORY_HINT.format(limit),
    ]


@posix_limits
def test_a_linked_value_that_fills_the_memory_names_the_flag(tmp_path: Path) -> None:
    # Ends with SIGSEGV on some systems and with a MemoryError on others.
    source = """type Node =
    | Nil
    | Node(value: Int, next: Node)

func main() -> Unit
    var n: Node = Nil
    var i: Int = 0
    while i < 3000000 do
        n = Node(i, n)
        i = i + 1
    end while
    print(i)
end func
"""
    limit = 150_000_000
    result = _run(tmp_path, source, "--max-memory-bytes", str(limit))
    assert result.returncode == 1
    message, hint = result.stderr.splitlines()[-2:]
    assert message.startswith("Runtime Error: resource_limit: memory limit ")
    assert hint == MEMORY_HINT.format(limit)


@pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX signals")
def test_a_segmentation_fault_is_a_memory_limit_only_where_there_is_one() -> None:
    sandbox = ProcessSandbox(ProcessSandboxConfig(max_memory_bytes=300_000_000))
    error = sandbox._worker_limit_error(-signal.SIGSEGV, "")
    assert error == (
        "resource_limit: memory limit probably exceeded "
        "(the sandbox worker was killed by signal 11)"
    )
    assert sandbox.last_limit == "memory"

    sandbox = ProcessSandbox(ProcessSandboxConfig(max_memory_bytes=None))
    assert sandbox._worker_limit_error(-signal.SIGSEGV, "") is None
    assert sandbox.last_limit is None
