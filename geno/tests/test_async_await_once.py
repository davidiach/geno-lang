"""Awaiting one Async value twice runs it once on every backend (#136)."""

from __future__ import annotations

import subprocess
import sys

import pytest

from geno.compiler import compile_to_python
from geno.tests._script_runner import GENERATED_PROGRAM_TIMEOUT
from geno.tests.test_backend_parity import (
    HAS_NODE,
    _assert_expected_backend_outputs,
    _compiled_js_output,
    _compiled_python_output,
    _interpreter_output,
)

SOURCE = """
async func load_value(n: Int) -> Int
    print("loading")
    return n
end func

func main() -> Unit
    let a = load_value(20)
    let x = await a
    let y = await a
    print(x + y)
    let p = 5 |> load_value(_)
    print((await p) + (await p))
    return ()
end func
"""

EXPECTED = "loading\n40\nloading\n10\n"


@pytest.mark.skipif(not HAS_NODE, reason="Node.js not available")
def test_second_await_reuses_the_first_result() -> None:
    _assert_expected_backend_outputs(
        label="await twice",
        context=SOURCE,
        expected=EXPECTED,
        interp_out=_interpreter_output(SOURCE),
        py_out=_compiled_python_output(SOURCE),
        js_out=_compiled_js_output(SOURCE),
    )


def test_default_geno_run_awaits_twice(tmp_path) -> None:
    from pathlib import Path

    program = tmp_path / "prog.geno"
    program.write_text(SOURCE, encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-m", "geno", "run", str(program)],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.stdout == EXPECTED, result.stderr[-400:]


def test_concurrent_awaiters_share_one_run() -> None:
    import asyncio

    from geno._runtime_support import _GenoAsync

    runs = []

    async def work() -> int:
        runs.append(1)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        return 7

    shared = _GenoAsync(work())

    async def consume() -> int:
        return await shared

    async def both() -> list[int]:
        # Separate coroutines: gather() would de-duplicate the same awaitable.
        return list(await asyncio.gather(consume(), consume(), consume()))

    assert asyncio.run(both()) == [7, 7, 7]
    assert len(runs) == 1


def test_concurrent_awaiters_share_one_error() -> None:
    import asyncio

    from geno._runtime_support import _GenoAsync

    runs = []

    async def work() -> int:
        runs.append(1)
        await asyncio.sleep(0)
        raise RuntimeError("boom")

    shared = _GenoAsync(work())

    async def consume() -> int:
        return await shared

    async def both() -> list[object]:
        return list(await asyncio.gather(consume(), consume(), return_exceptions=True))

    outcomes = asyncio.run(both())
    assert [str(o) for o in outcomes] == ["boom", "boom"]
    assert len(runs) == 1


def test_cancelled_run_does_not_strand_other_awaiters() -> None:
    import asyncio

    from geno._runtime_support import _GenoAsync

    async def work() -> int:
        await asyncio.sleep(10)
        return 1

    shared = _GenoAsync(work())

    async def consume() -> int:
        return await shared

    async def scenario() -> str:
        first = asyncio.ensure_future(consume())
        second = asyncio.ensure_future(consume())
        await asyncio.sleep(0)
        first.cancel()
        try:
            await asyncio.wait_for(second, timeout=5)
        except RuntimeError as exc:
            return str(exc)
        return "no error"

    assert asyncio.run(scenario()) == "Async value did not finish"


SELF_AWAIT = """
async func tick() -> Int
    return 1
end func

async func step(tasks: Vec[Async[Int]], next: Int) -> Int
    let one = await tick()
    print("step " + to_string(next))
    return one + await vec_get(tasks, next)
end func

func main() -> Unit
    let tasks: Vec[Async[Int]] = vec_new()
    let first = step(tasks, NEXT)
    let second = step(tasks, 0)
    vec_push(tasks, first)
    vec_push(tasks, second)
    print(await first)
end func
"""


@pytest.mark.parametrize("target", ["unsafe", "run", "python", "js"])
@pytest.mark.parametrize(
    ("following", "printed"),
    [("0", "step 0\n"), ("1", "step 1\nstep 0\n")],
    ids=["itself", "cycle"],
)
def test_an_async_that_awaits_itself_is_an_error(
    tmp_path, target: str, following: str, printed: str
) -> None:
    """Its body ran up to the recursion limit, or the program hung."""
    if target == "js" and not HAS_NODE:
        pytest.skip("Node.js not available")
    program = tmp_path / "prog.geno"
    program.write_text(SELF_AWAIT.replace("NEXT", following), encoding="utf-8")
    geno = [sys.executable, "-m", "geno"]
    command = [*geno, "run", "--timeout", "20", str(program)]
    if target == "unsafe":
        command.insert(4, "--unsafe")
    elif target != "run":
        artifact = tmp_path / f"prog.{target}"
        subprocess.run(
            [*geno, "compile", "--target", target, "-o", str(artifact), str(program)],
            check=True,
            capture_output=True,
            timeout=GENERATED_PROGRAM_TIMEOUT,
        )
        host = "node" if target == "js" else sys.executable
        command = [host, str(artifact), "--cap", "print"]
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=GENERATED_PROGRAM_TIMEOUT,
        check=False,
    )
    message = (
        "main awaits an Async value that cannot finish"
        if target == "js"
        else "An Async value cannot await itself"
    )
    assert f"Runtime Error: {message}\n" in result.stderr
    if target != "js":
        assert result.stdout == printed
    assert result.returncode == 1


@pytest.mark.parametrize("prefix", ["", "async "], ids=["sync", "async"])
def test_an_async_nothing_awaits_is_silent_in_compiled_python(
    tmp_path, prefix: str
) -> None:
    """Python warned that a coroutine of the generated file never ran."""
    source = f"""
async func load(n: Int, later: Vec[Async[Int]]) -> Int
    print("never")
    return n
end func

{prefix}func main() -> Unit
    let later: Vec[Async[Int]] = vec_new()
    vec_push(later, load(1, later))
    let unused = load(2, later)
    print("done")
end func
"""
    program = tmp_path / "prog.py"
    program.write_text(compile_to_python(source), encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(program), "--cap", "print"],
        capture_output=True,
        text=True,
        timeout=GENERATED_PROGRAM_TIMEOUT,
        check=False,
    )
    assert (result.returncode, result.stdout, result.stderr) == (0, "done\n", "")
