"""Compiled programs behave like the interpreter where they used not to.

Every case runs on the interpreter, the default ``geno run`` lane, standalone
compiled Python and, when Node is installed, compiled JavaScript.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from geno.api import check
from geno.lexer import Lexer
from geno.parser import Parser
from geno.symbol_table import SymbolTableBuilder
from geno.tests.test_runtime_diagnostics_parity import _geno, _lanes, _parse, _write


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


# ---------------------------------------------------------------------------
# Long `if` and `match` chains
# ---------------------------------------------------------------------------


def _if_expression(count: int) -> str:
    branches = " else ".join(f'if a == {i} then "v{i}"' for i in range(count))
    return f'  return {branches} else "none" end if\n'


def _if_let_expression(count: int) -> str:
    branches = " else ".join(
        f'if let Some(x) = same(a, {i}) then f"v{{x}}"' for i in range(count)
    )
    return f'  return {branches} else "none" end if\n'


def _match_expression(count: int) -> str:
    arms = "".join(f'    | {i} -> "v{i}"\n' for i in range(count))
    return f'  return match a with\n{arms}    | _ -> "none"\n  end match\n'


def _match_alternatives(count: int) -> str:
    arms = "".join(
        f'    | {i} | {1000 + i} | {2000 + i} -> "v{i}"\n' for i in range(count)
    )
    return f'  return match a with\n{arms}    | _ -> "none"\n  end match\n'


def _if_statement(count: int) -> str:
    branches = "  else ".join(
        f'if a == {i} then\n    return "v{i}"\n' for i in range(count)
    )
    return f'  {branches}  else\n    return "none"\n  end if\n'


@pytest.mark.parametrize(
    ("body", "count"),
    [
        (_if_expression, 1500),
        (_if_let_expression, 100),
        (_match_expression, 1500),
        (_match_alternatives, 500),
        (_if_statement, 1500),
    ],
)
def test_long_chains_run(
    body: Callable[[int], str], count: int, tmp_path: Path
) -> None:
    source = f"""func same(a: Int, b: Int) -> Option[Int]
  example 1, 1 -> Some(1)
  return if a == b then Some(a) else None end if
end func

func name(a: Int) -> String
  example 0 -> "v0"
{body(count)}end func

func main() -> Unit with io
  print([name(0), name({count - 1}), name({count * 9})])
end func
"""
    _assert_prints(source, f'["v0", "v{count - 1}", "none"]\n', tmp_path)


def _chain(count: int, branch: Callable[[int], str], last: str) -> str:
    return " else ".join(map(branch, range(count))) + f" else {last} end if"


def test_a_long_if_expression_tests_in_order_and_keeps_its_types(
    tmp_path: Path,
) -> None:
    count = 30
    source = f"""@untested("prints")
func tried(i: Int, a: Int) -> Bool with io
  print(i)
  return i == a
end func

func found(a: Int, b: Int) -> Option[Int]
  example 1, 1 -> Some(10)
  return if a == b then Some(a * 10) else None end if
end func

async func later(x: Int) -> Int
  example 1 -> 1
  return x
end func

async func main() -> Unit with io
  print({_chain(count, lambda i: f"if tried({i}, 2) then {i}", "0")})
  let widened: Float = {_chain(count, lambda i: f"if {i} == 3 then {i}", "0.5")}
  print(widened)
  for a in [0, 4, 29, 50] do
    print({
        _chain(
            count,
            lambda i: (
                f"if a == {i} then {i}"
                if i % 2
                else f"if let Some(x) = found(a, {i}) then x + {i}"
            ),
            "0 - 1",
        )
    })
    let add = {
        _chain(
            count,
            lambda i: f"if let Some(x) = found(a, {i}) then fn(y: Int) -> x + y + {i}",
            "fn(y: Int) -> y",
        )
    }
    print(add(1))
    print({
        _chain(
            count,
            lambda i: f"if (await later({i})) == a then await later({i} * 2)",
            "0 - 1",
        )
    })
    print([x for x in {
        _chain(count, lambda i: f"if a + 1 == {i} then [a, {i}]", "[0]")
    } if x > 0])
  end for
end func
"""
    expected = (
        "0\n1\n2\n2\n3.0\n0\n1\n0\n[1]\n44\n45\n8\n[4, 5]\n"
        "29\n320\n58\n[]\n-1\n1\n-1\n[]\n"
    )
    _assert_prints(source, expected, tmp_path)


def test_a_condition_of_a_long_if_expression_must_be_bool() -> None:
    source = (
        "func f(a: Int) -> Int\n"
        "  example 0 -> 0\n"
        f"  return {_chain(40, lambda i: f'if a == {i} then {i}', '0')}\n"
        "end func\n"
    ).replace("a == 33 then", "a then")
    result = check(source)
    assert [d.message for d in result.diagnostics] == [
        "If condition must be Bool, got Int"
    ]
    assert result.diagnostics[0].location is not None
    assert (
        result.diagnostics[0].location.column
        == source.split("\n")[2].index("if a then") + len("if ") + 1
    )


def test_a_long_else_if_chain_passes_every_tool(tmp_path: Path) -> None:
    source = (
        "func name(a: Int) -> String\n"
        '  example 0 -> "v0"\n'
        f"{_if_statement(1500)}"
        "end func\n"
    )
    path = _write(tmp_path, "chain.geno", source)
    for command in (["check"], ["test"], ["fmt"]):
        result = _geno(*command, str(path), cwd=tmp_path)
        assert result.returncode == 0, (command, result.stderr[-2000:])
    program = Parser(Lexer(source, "chain.geno").tokenize(), source).parse_program()
    table = SymbolTableBuilder().build(program)
    parameter = next(defn for defn in table.definitions if defn.name == "a")
    assert len(table.refs_for_def(parameter)) == 1500
