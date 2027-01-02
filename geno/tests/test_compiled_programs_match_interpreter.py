"""Compiled programs behave like the interpreter where they used not to.

Every case runs on the interpreter, the default ``geno run`` lane, standalone
compiled Python and, when Node is installed, compiled JavaScript.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from geno.tests.test_runtime_diagnostics_parity import _lanes, _parse, _write


def _run_everywhere(source: str, tmp_path: Path) -> dict[str, Any]:
    return _lanes(_write(tmp_path, "program.geno", source), tmp_path, esm=False)


def _assert_prints(source: str, expected: str, tmp_path: Path) -> None:
    for lane, result in _run_everywhere(source, tmp_path).items():
        assert (result.returncode, result.stdout) == (0, expected), (
            lane,
            result.stderr[-2000:],
        )


# ---------------------------------------------------------------------------
# Typed holes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "column"),
    [
        ("let x: Int = ?todo: Int\n  print(x)", 16),
        ("let x: Int = ?todo: Int where x > 0\n  print(x)", 16),
        ("print([1].map(fn(x) -> ?todo: Int))", 26),
        ("print(1 + (?todo: Int))", 14),
    ],
)
def test_a_typed_hole_stops_the_program(body: str, column: int, tmp_path: Path) -> None:
    source = f'func main() -> Unit with io\n  print("before")\n  {body}\nend func\n'
    for lane, result in _run_everywhere(source, tmp_path).items():
        report = _parse(result.stderr)
        assert (result.returncode, result.stdout) == (1, "before\n"), lane
        assert report.message == (
            "Runtime Error: Typed hole '?todo' has not been filled"
        ), lane
        assert report.frames[-1][0] == f"program.geno:3:{column}", lane


# ---------------------------------------------------------------------------
# Async functions as values
# ---------------------------------------------------------------------------

ASYNC_VALUES = """async func g(x: Int) -> Int
  example 1 -> 1
  return x
end func

async func same[T](x: T) -> T
  example 1 -> 1
  return x
end func

async func twice(a: Async[Int]) -> Int
  example g(2) -> 4
  let x = await a
  let y = await a
  return x + y
end func

type Job = Job(run: (Int) -> Async[Int])

@untested("returns a function")
func pick() -> (Int) -> Async[Int]
  return g
end func

trait Loader
  func load(self: Self) -> Async[Int]
end trait

impl Loader for Job
  func load(self: Job) -> Async[Int]
    example Job(g) -> g(1)
    let run = self.run
    return run(1)
  end func
end impl

async func main() -> Unit with io
  let mapped = [1].map(g)
  let values = {"a": 2}.map_values(g)
  let generic = [3].map(same)
  let widened: (Int) -> Async[Float] = same
  let floats = [4].map(widened)
  let chosen = [5].map(if true then g else same end if)
  let run = pick()
  let stored = Job(g)
  for a in [mapped[0], values["a"], generic[0], chosen[0], run(6), stored.load()] do
    print(f"{await a} {await a}")
  end for
  print(f"{await floats[0]} {await floats[0]}")
  print((mapped, values, floats, Some(1).map(g)))
  print(await (7 |> g |> twice))
  let f = g
  print(f == g)
end func
"""


def test_an_async_function_used_as_a_value_gives_reusable_async_values(
    tmp_path: Path,
) -> None:
    expected = (
        "1 1\n2 2\n3 3\n5 5\n6 6\n1 1\n4.0 4.0\n"
        '([<async>], {"a": <async>}, [<async>], Some(value: <async>))\n'
        "14\ntrue\n"
    )
    _assert_prints(ASYNC_VALUES, expected, tmp_path)


def test_imported_async_functions_used_as_values(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "Work.geno",
        "export async func g(x: Int) -> Int\n  example 1 -> 1\n  return x\nend func\n",
    )
    _write(tmp_path, "Middle.geno", "export import Work (g as again)\n")
    main = """import Work
import Work (g)
import Work (g as renamed)
import Work as W
import Middle
import Middle (again)

async func main() -> Unit with io
  for f in [Work.g, g, renamed, W.g, Middle.again, again] do
    let made = [1].map(f)
    print(f"{await made[0]} {await made[0]} {made}")
  end for
  let direct = [Work.g(2), [2].map(Work.g)[0], [2].map(again)[0]]
  for a in direct do
    print(f"{await a} {await a}")
  end for
end func
"""
    _assert_prints(main, "1 1 [<async>]\n" * 6 + "2 2\n" * 3, tmp_path)


def test_a_panic_in_an_async_function_value_names_the_function(
    tmp_path: Path,
) -> None:
    source = """async func boom(x: Int) -> Int
  example 1 -> 1
  if x > 1 then
    panic("boom")
  end if
  return x
end func

async func main() -> Unit with io
  let made = [2].map(boom)
  print(await made[0])
end func
"""
    for lane, result in _run_everywhere(source, tmp_path).items():
        report = _parse(result.stderr)
        assert report.message == "Runtime Error: boom", lane
        assert [name for _, name in report.frames] == ["main", "boom"], lane
