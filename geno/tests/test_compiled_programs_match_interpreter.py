"""Compiled programs behave like the interpreter where they used not to.

Every case runs on the interpreter, the default ``geno run`` lane, standalone
compiled Python and, when Node is installed, compiled JavaScript.
"""

from __future__ import annotations

import json
import math
import random
import re
import runpy
import subprocess
import sys
from collections.abc import Callable
from decimal import Decimal, localcontext
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from geno import _runtime_support
from geno.api import RunConfig, check, run
from geno.capabilities import KNOWN_CAPABILITIES
from geno.compiler import compile_to_python
from geno.js_compiler import compile_to_js
from geno.js_runtime_prelude import JS_RUNTIME_PRELUDE
from geno.lexer import Lexer
from geno.parser import Parser
from geno.server import _bounded_json_response_body
from geno.symbol_table import SymbolTableBuilder
from geno.tests.test_js_compiler import run_js_runtime_script
from geno.tests.test_limits_at_creation import _run_javascript, _run_python
from geno.tests.test_runtime_diagnostics_parity import (
    NODE,
    _geno,
    _lanes,
    _node,
    _parse,
    _standalone,
    _write,
)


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
    unreturned = check(source.replace("return ", ""))
    assert [d.message for d in unreturned.diagnostics] == [
        "Function 'name' ends with a value it does not return: "
        "Geno returns with 'return', here before the 'if'"
    ]


def test_a_long_else_if_chain_may_write_fields(tmp_path: Path) -> None:
    writes = re.sub(r'return "v(\d+)"', r"point.x = \1", _if_statement(1500))
    writes = writes.replace('return "none"', "point.x = before.x")
    source = (
        "type Point = Point(x: Int)\n"
        "func write(a: Int) -> (Int, Int)\n"
        "  example 0 -> (-1, 0)\n"
        "  var point = Point(-1)\n"
        "  let before = point\n"
        f"{writes}"
        "  return (before.x, point.x)\n"
        "end func\n"
        "func main() -> Unit with io\n"
        "  print(write(1400))\n"
        "end func\n"
    )
    _assert_prints(source, "(-1, 1400)\n", tmp_path)


# ---------------------------------------------------------------------------
# Deeply nested values
# ---------------------------------------------------------------------------

CHAIN = """type Chain = End | Link(value: Int, next: Chain)

func chain(n: Int) -> Chain
  example 0 -> End
  example 2 -> Link(1, Link(0, End))
  if n == 0 then
    return End
  end if
  return Link(n - 1, chain(n - 1))
end func

func long_chain(n: Int) -> Chain
  example 2 -> Link(1, Link(0, End))
  var made = End
  for i in range(0, n) do
    made = Link(i, made)
  end for
  return made
end func
"""


def _chain_text(depth: int) -> str:
    links = "".join(f"Link(value: {i}, next: " for i in reversed(range(depth)))
    return links + "End" + ")" * depth


def test_a_deep_value_is_written_compared_hashed_and_encoded(tmp_path: Path) -> None:
    depth = 3_000
    source = (
        CHAIN
        + f"""
func main() -> Chain with io
  let a = chain({depth})
  let b = chain({depth})
  let longer = chain({depth + 1})
  let text = a.to_string()
  print(text == f"{{b}}")
  print(a == b)
  print(a == longer)
  print(a != longer)
  print({{a: 1}}.get(b))
  print({{a: 1}}.get(longer))
  print({{a: 1}} == {{b: 1}})
  print(set_from_list([a, b, longer]).set_to_list().length())
  print([longer, a].contains(b))
  print([longer, a, b].unique().length())
  print([longer, a].sort() == [a, longer])
  print(json_to_string(a).length())
  print(a)
  return a
end func
"""
    )
    text = _chain_text(depth)
    encoded = '{"_tag":"End"}'
    for i in range(depth):
        encoded = f'{{"_tag":"Link","value":{i},"next":{encoded}}}'
    expected = [
        *("true", "true", "false", "true", "Some(value: 1)", "None", "true", "2"),
        *("true", "2", "true", str(len(encoded)), text),
    ]
    for lane, result in _run_everywhere(source, tmp_path).items():
        assert result.returncode == 0, (lane, result.stderr[-2000:])
        lines = result.stdout.splitlines()
        assert lines[:-1] == expected, lane
        assert lines[-1].removeprefix("=> ") == text, lane


def test_a_chain_of_a_hundred_thousand_nodes_works(tmp_path: Path) -> None:
    depth = 100_000
    source = (
        CHAIN
        + f"""
func main() -> Unit with io
  let a = long_chain({depth})
  let b = long_chain({depth})
  let longer = long_chain({depth + 1})
  print(a.to_string().length())
  print(f"{{a}}" == b.to_string())
  print(a == b)
  print(a == longer)
  print({{a: 1}}.get(b))
  print(set_from_list([a, b, longer]).set_to_list().length())
  print(json_to_string(a).length())
end func
"""
    )
    text = _chain_text(depth)
    encoded = len('{"_tag":"End"}') + sum(
        len(f'{{"_tag":"Link","value":{i},"next":}}') for i in range(depth)
    )
    expected = f"{len(text)}\ntrue\ntrue\nfalse\nSome(value: 1)\n2\n{encoded}\n"
    _assert_prints(source, expected, tmp_path)


def test_the_interpreter_needs_no_host_stack_for_a_deep_value() -> None:
    source = (
        CHAIN
        + """
func main() -> Chain
  let a = range(0, 20000).fold(End, fn(next, i) -> Link(i, next))
  let b = range(0, 20000).fold(End, fn(next, i) -> Link(i, next))
  if a == b and {a: 1}.get(b) == Some(1) and a.to_string() == f"{b}" then
    return a
  end if
  return End
end func
"""
    )
    result = run(source, RunConfig(timeout=60.0))
    assert result.diagnostics == []
    value, depth = result.value, 0
    while value["_constructor"] == "Link":
        value, depth = value["fields"]["next"], depth + 1
    assert depth == 20_000


def test_every_kind_of_container_may_nest_deeply(tmp_path: Path) -> None:
    source = """type Tree = Leaf | Listed(kids: List[Tree]) | Maybe(kid: Option[Tree])
  | Paired(pair: (Float, Tree)) | Mapped(entries: Map[String, Tree])
  | Tried(result: Result[Tree, String])

func tree(n: Int) -> Tree
  example 0 -> Leaf
  if n == 0 then
    return Leaf
  end if
  let kid = tree(n - 1)
  return match n % 5 with
    | 0 -> Listed([kid, Leaf])
    | 1 -> Maybe(Some(kid))
    | 2 -> Paired((1.0, kid))
    | 3 -> Mapped({"k": kid})
    | _ -> Tried(Ok(kid))
  end match
end func

func main() -> Unit with io
  print(tree(5))
  print(json_to_string(tree(5)))
  let a = tree(500)
  let b = tree(500)
  print(a == b)
  print(a == tree(501))
  print([a].contains(b))
  print(a.to_string() == f"{b}")
  print(a.to_string().length())
  print(json_to_string(a).length())
end func
"""
    shown = (
        'Listed(kids: [Tried(result: Ok(value: Mapped(entries: {"k": Paired(pair: '
        "(1.0, Maybe(kid: Some(value: Leaf))))}))), Leaf])"
    )
    encoded = (
        '{"_tag":"Listed","kids":[{"_tag":"Tried","result":{"_tag":"Mapped",'
        '"entries":{"k":{"_tag":"Paired","pair":[1.0,{"_tag":"Maybe","kid":'
        '{"_tag":"Leaf"}}]}}}},{"_tag":"Leaf"}]}'
    )
    rounds = 100
    lengths = [
        (len(text) - len(leaf)) * rounds + len(leaf)
        for text, leaf in ((shown, "Leaf"), (encoded, '{"_tag":"Leaf"}'))
    ]
    expected = (
        f"{shown}\n{encoded}\ntrue\nfalse\ntrue\ntrue\n{lengths[0]}\n{lengths[1]}\n"
    )
    _assert_prints(source, expected, tmp_path)


def test_a_value_that_contains_itself_is_written_and_compared(tmp_path: Path) -> None:
    source = """type Cell = Cell(items: Vec[Cell], name: String)

@untested("returns a value that contains itself")
func knot(name: String) -> Cell with mutation
  let items: Vec[Cell] = vec_new()
  let cell = Cell(items, name)
  vec_push(items, cell)
  return cell
end func

func main() -> Unit with io, mutation
  let a = knot("a")
  print(a)
  print(f"{a.items}")
  print(a == a)
  print(a == knot("a"))
  print(a == knot("b"))
  print([a].contains(knot("a")))
end func
"""
    expected = """Cell(items: Vec([Cell(items: Vec([...]), name: "a")]), name: "a")
Vec([Cell(items: Vec([...]), name: "a")])
true
true
false
true
"""
    _assert_prints(source, expected, tmp_path)


def test_a_host_stack_overflow_is_worded_alike_when_compiled(tmp_path: Path) -> None:
    source = """func down(n: Int) -> Int
  example 0 -> 0
  if n == 0 then
    return 0
  end if
  return 1 + down(n + 1)
end func

func main() -> Int
  return down(1)
end func
"""
    for lane, result in _run_everywhere(source, tmp_path).items():
        message = _parse(result.stderr).message
        assert result.returncode == 1, lane
        if lane == "interpreter":
            assert message.startswith(
                "Sandbox Error: Maximum recursion depth exceeded ("
            )
        else:
            assert message == (
                "Runtime Error: Maximum recursion depth exceeded. "
                "Check for infinite recursion."
            ), lane


@pytest.mark.parametrize("backend", ["interpreter", "python", "js"])
def test_geno_test_words_a_host_stack_overflow_as_a_run_does(
    backend: str, tmp_path: Path
) -> None:
    if backend == "js" and NODE is None:
        pytest.skip("Node.js is not installed")
    source = """func down(n: Int) -> Int
  example 3 -> 3
  return 1 + down(n + 1)
end func
"""
    path = _write(tmp_path, "program.geno", source)
    result = _geno("test", "--json", "--backend", backend, str(path), cwd=tmp_path)
    [violation] = json.loads(result.stdout)["files"][0]["violations"]
    wording = "Maximum recursion depth exceeded. Check for infinite recursion."
    if backend == "interpreter":
        wording = wording.replace(".", " (10000).", 1).replace(
            "recursion.", "recursion or increase the limit."
        )
    assert violation["message"] == f"Runtime error: {wording}"


def test_json_envelopes_carry_a_deep_result(tmp_path: Path) -> None:
    depth = 2_000
    source = (
        CHAIN
        + f"""
func main() -> Set[Chain]
  return set_from_list([chain({depth}), chain(1)])
end func
"""
    )
    path = _write(tmp_path, "program.geno", source)
    result = _geno("run", "--json", str(path), cwd=tmp_path)
    assert (result.returncode, result.stderr) == (0, "")
    link = '{"_constructor":"Link","fields":{"value":%d,"next":'
    end = '{"_constructor":"End","fields":{}}'
    deep = "".join(link % i for i in reversed(range(depth))) + end + "}}" * depth
    assert f'"value":{{"_set":[{link % 0}{end}}}}},{deep}]}}' in result.stdout
    value = run(source).value
    assert deep in _bounded_json_response_body({"value": value}).decode()


def test_a_deep_hash_is_that_of_an_equal_value(tmp_path: Path) -> None:
    compiled = _write(tmp_path, "program.py", compile_to_python(CHAIN))
    module = runpy.run_path(str(compiled))
    shallow = module["long_chain"](50)
    assert module["_geno_deep_hash"](shallow) == hash(shallow)
    assert module["_geno_deep_equal"](shallow, module["long_chain"](50))
    assert not module["_geno_deep_equal"](shallow, module["long_chain"](51))


# ---------------------------------------------------------------------------
# Failed asserts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("backend", ["interpreter", "python", "js"])
def test_a_failed_assert_shows_its_condition_and_operands(
    backend: str, tmp_path: Path
) -> None:
    if backend == "js" and NODE is None:
        pytest.skip("Node.js is not installed")
    long_list = ", ".join(map(str, range(400)))
    cases = [
        (
            "[1, 2].map(fn(x) -> x * 2) == [2, 5]",
            "[1, 2].map(fn(x) -> x * 2) == [2, 5] (left was [2, 4], right was [2, 5])",
        ),
        (
            "Point(1, 2.0) == // the same\n    Point(1, 3.0)",
            "Point(1, 2.0) == Point(1, 3.0) "
            "(left was Point(x: 1, y: 2.0), right was Point(x: 1, y: 3.0))",
        ),
        ("half(4) > 2.5", "half(4) > 2.5 (left was 2.0, right was 2.5)"),
        (
            "(1, 2.0) == (1, half(2))",
            "(1, 2.0) == (1, half(2)) (left was (1, 2.0), right was (1, 1.0))",
        ),
        (r'"a\"b" in ["\\"]', r'"a\"b" in ["\\"] (left was "a\"b", right was ["\\"])'),
        ("1 not in [1]", "1 not in [1] (left was 1, right was [1])"),
        ("not (1 == 1)", "not (1 == 1) (left was 1, right was 1)"),
        ("not not (1 == 2)", "not not (1 == 2) (left was 1, right was 2)"),
        ("1 == 1 and 1 == 2", "1 == 1 and 1 == 2"),
        ("is_empty([half(1)])", "is_empty([half(1)])"),
        (
            "range(0, 400) == []",
            f"range(0, 400) == [] (left was [{long_list[:196]}..., right was [])",
        ),
    ]
    assert len("[" + long_list[:196] + "...") == 200
    source = """type Point = Point(x: Int, y: Float)

func half(n: Int) -> Float
  example 1 -> 0.5
  return int_to_float(n) / 2.0
end func
"""
    for index, (condition, _expected) in enumerate(cases):
        source += f'\ntest "case {index}"\n  assert {condition}\nend test\n'
    path = _write(tmp_path, "program.geno", source)
    result = _geno("test", "--json", "--backend", backend, str(path), cwd=tmp_path)
    violations = json.loads(result.stdout)["files"][0]["violations"]
    assert [violation["message"] for violation in violations] == [
        f"Runtime Error: Assertion failed: {expected}" for _condition, expected in cases
    ]
    for violation in violations:
        line = violation["location"]["line"]
        assert source.splitlines()[line - 1].startswith("  assert ")
    shown = _geno("test", "--backend", backend, str(path), cwd=tmp_path)
    assert f"Assertion failed: {cases[0][1]}" in shown.stdout + shown.stderr


@pytest.mark.parametrize("backend", ["interpreter", "python", "js"])
def test_an_assert_evaluates_each_operand_once_from_left_to_right(
    backend: str, tmp_path: Path
) -> None:
    if backend == "js" and NODE is None:
        pytest.skip("Node.js is not installed")
    source = """@untested("records a call")
func note(seen: Vec[Int], value: Int) -> Int with mutation
  vec_push(seen, value)
  return value
end func

test "order"
  let seen: Vec[Int] = vec_new()
  assert note(seen, 1) < note(seen, 2)
  assert not (note(seen, 3) == note(seen, 4))
  assert note(seen, 5) in [note(seen, 6), 5]
  assert seen.vec_to_list() == [1, 2, 3, 4, 5, 6, 7]
end test
"""
    path = _write(tmp_path, "program.geno", source)
    result = _geno("test", "--json", "--backend", backend, str(path), cwd=tmp_path)
    [violation] = json.loads(result.stdout)["files"][0]["violations"]
    assert violation["message"].endswith(
        "(left was [1, 2, 3, 4, 5, 6], right was [1, 2, 3, 4, 5, 6, 7])"
    )


# ---------------------------------------------------------------------------
# The arguments of a compiled program
# ---------------------------------------------------------------------------

ARGUMENTS = """func main() -> Unit with io, env
  print(cli_args())
end func
"""
_VALID_CAPABILITIES = ", ".join(sorted(KNOWN_CAPABILITIES))
_ARGUMENT_HINT = (
    "The program's own arguments go after '--', and its only option is --cap NAME."
)


@pytest.mark.parametrize("target", ["python", "js", "esm"])
@pytest.mark.parametrize(
    ("arguments", "status", "stdout", "stderr"),
    [
        (["--cap=env,print", "--", "a", "--", "b"], 0, '["a", "--", "b"]\n', ""),
        (["--cap=env", "--cap", " print , ", "--"], 0, "[]\n", ""),
        (
            ["--cap", "env,print", "a.txt"],
            0,
            "[]\n",
            f"Warning: ignored 'a.txt'. {_ARGUMENT_HINT}\n",
        ),
        (
            ["--cpa", "fs", "--cap", "env,print", "-v", "--", "a.txt", "--zork"],
            0,
            '["a.txt", "--zork"]\n',
            f"Warning: ignored '--cpa', 'fs', '-v'. {_ARGUMENT_HINT}\n",
        ),
        (
            ["--cap", "env,pritn"],
            2,
            "",
            "Error: Unknown capability 'pritn'. "
            f"Valid capabilities: {_VALID_CAPABILITIES}.\n",
        ),
        (
            ["--cap", "env,print", "--cap"],
            2,
            "",
            "Error: --cap needs a capability name, as in --cap print\n",
        ),
        # What follows `--` is the program's, so it grants nothing.
        (
            ["--cap", "--", "--cap", "env,print"],
            2,
            "",
            "Error: --cap needs a capability name, as in --cap print\n",
        ),
    ],
)
def test_a_compiled_program_reports_the_arguments_it_cannot_use(
    target: str,
    arguments: list[str],
    status: int,
    stdout: str,
    stderr: str,
    tmp_path: Path,
) -> None:
    if target != "python" and NODE is None:
        pytest.skip("Node.js is not installed")
    path = _write(tmp_path, "program.geno", ARGUMENTS)
    if target == "python":
        result = _standalone(path, tmp_path / "out", *arguments)
    else:
        result = _node(path, tmp_path / "js", *arguments, esm=target == "esm")
    assert (result.returncode, result.stdout, result.stderr) == (
        status,
        stdout,
        stderr,
    )


def test_importing_compiled_python_does_not_judge_the_hosts_arguments(
    tmp_path: Path,
) -> None:
    _write(tmp_path, "program.py", compile_to_python(ARGUMENTS))
    host = _write(tmp_path, "host.py", "import program\nprint('loaded')\n")
    result = subprocess.run(
        [sys.executable, str(host), "--cap", "nothing", "--verbose", "x"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert (result.returncode, result.stdout, result.stderr) == (0, "loaded\n", "")


def test_the_compiled_runtimes_know_every_capability() -> None:
    assert sorted(_runtime_support._GENO_CAPABILITY_NAMES) == sorted(KNOWN_CAPABILITIES)
    declared = JS_RUNTIME_PRELUDE.split("const _GENO_CAPABILITY_NAMES = ")[1]
    assert sorted(re.findall(r'"(\w+)"', declared.split("];")[0])) == sorted(
        KNOWN_CAPABILITIES
    )


@pytest.mark.parametrize(
    ("call", "size"),
    [
        ("to_string(12345)", 5),
        ("(-12.5).to_string()", 5),
        ("to_string(1000.0)", 6),
        ("12345 |> to_string", 5),
        ("[1, 12345].map(to_string)", 5),
        ("list_map([1.0, 1.125], to_string)", 5),
        ("[12345].map(fn(x) -> to_string(x))", 5),
        ("list_group_by([12345], to_string)", 5),
        ("Some(12345).option_map(to_string)", 5),
        ("result_map(worked, to_string)", 5),
        ("result_map_err(failed, to_string)", 5),
        ("{1: 1.125}.map_map_values(to_string)", 5),
    ],
)
def test_the_text_of_a_number_is_held_to_the_size_limit(
    call: str, size: int, tmp_path: Path
) -> None:
    source = f"""@untested("stopped by a limit")
func main() -> Unit
  let worked: Result[Int, Int] = Ok(12345)
  let failed: Result[Int, Int] = Err(12345)
  let made = {call}
end func
"""
    for limit, messages in (
        (size, []),
        (size - 1, [f"to_string: String size exceeds limit ({size} > {size - 1})"]),
    ):
        result = run(source, RunConfig(max_collection_size=limit))
        assert [d.message for d in result.diagnostics] == messages
        ran = [_run_python(source, tmp_path, limit)]
        if NODE is not None:
            ran.append(_run_javascript(source, tmp_path, limit))
        for done in ran:
            assert done.returncode == len(messages)
            assert all(message in done.stderr for message in messages), done.stderr


# ---------------------------------------------------------------------------
# Powers of Floats
# ---------------------------------------------------------------------------


POWERS = {
    # JavaScript's own ** is a digit off in these.
    "10.0 ** -4": "0.0001",
    "10.0 ** -5.0": "1e-05",
    "0.01 ** -36.0": "9.999999999999992e+71",
    # Whole, mixed, negative and subnormal ones.
    "1.1 ** 10.0": "2.5937424601000023",
    "2.5 ** 3.5": "24.705294220065465",
    "2.0 ** 0.5": "1.4142135623730951",
    "(-2.0) ** 3.0": "-8.0",
    "(-2.0) ** -2.0": "0.25",
    "0.0 ** 0.0": "1.0",
    "(-0.0) ** 3.0": "-0.0",
    "(-0.0) ** 0.5": "0.0",
    "2.0 ** 1023.5": "1.2711610061536464e+308",
    "2.0 ** -1074.0": "5e-324",
    "2.0 ** -1075.0": "0.0",
    "(-1.7) ** -1401.0": "-1.5e-323",
    "1e-300 ** 1.07": "1e-321",
    "1.0000000000000002 ** 4503599627370496.0": "2.718281828459045",
    "2 ** 0.5": "1.4142135623730951",
    "1.5 ** 2": "2.25",
    # An Int with a negative exponent.
    "10 ** -4": "0.0001",
    "7 ** -23": "3.653802593060306e-20",
    "(-3) ** -40": "8.225263339969959e-20",
}


def test_a_power_has_the_same_digits_everywhere(tmp_path: Path) -> None:
    lines = "".join(f"  print({power})\n" for power in POWERS)
    source = f"func main() -> Unit with io\n{lines}end func\n"
    _assert_prints(source, "".join(f"{text}\n" for text in POWERS.values()), tmp_path)


@pytest.mark.parametrize(
    ("power", "message"),
    [
        ("(-3.0) ** 1001.0", "Exponentiation result too large"),
        ("(-8.0) ** 0.5", "Exponentiation result is not a real number"),
        ("0.0 ** -0.5", "Division by zero"),
    ],
)
def test_a_power_without_a_value_is_an_error_everywhere(
    power: str, message: str, tmp_path: Path
) -> None:
    source = f"func main() -> Unit with io\n  print({power})\nend func\n"
    for lane, result in _run_everywhere(source, tmp_path).items():
        report = _parse(result.stderr)
        assert result.returncode == 1, lane
        assert report.message.startswith(f"Runtime Error: {message}"), lane


def _nearest_power(base: float, exponent: float) -> float:
    """base ** exponent, rounded once: the host's pow may be a digit off."""
    if exponent.is_integer() and abs(exponent) <= 70:
        try:
            return float(Fraction(base) ** int(exponent))
        except OverflowError:
            return math.inf
    with localcontext() as context:
        context.prec, context.Emax, context.Emin = 60, 999_999, -999_999
        size = float(Decimal(abs(base)) ** Decimal(exponent))
    return -size if base < 0 and exponent % 2 else size


def _powers() -> list[tuple[float, float]]:
    rng = random.Random("powers")
    powers = [
        (3.0, 34.0),  # Exactly in the middle of two Floats.
        (3.0 * 2.0**-215, 5.0),
        (5.0 * 2.0**-215, 5.0),
        (-3.0 * 2.0**-215, 5.0),
        (0.9999999999999999, -1.0),
        (0.9999999999999999, 0.5),
        (5e-324, 0.5),
        (5e-324, 0.3),
        (1.7976931348623157e308, 0.999),
    ]
    for _ in range(600):
        base = rng.uniform(1.001, 200.0)
        bits = math.log2(base)
        powers += [
            (base, rng.uniform(-30.0, 30.0)),
            (rng.choice((1, -1)) * base, float(rng.randint(-70, 70))),
            (round(base, 2), float(rng.randint(-12, 12))),
            (1.0 + rng.choice((1, -1)) * 2.0 ** -rng.randint(5, 52), 2.0**20 / base),
            (base, rng.uniform(1020.0, 1025.0) / bits),
            (base, -rng.uniform(1020.0, 1076.0) / bits),
            (2.0 ** rng.uniform(-1074.0, 1023.0), rng.uniform(-1.0, 1.0)),
        ]
    return powers


@pytest.mark.skipif(NODE is None, reason="Node.js is not installed")
def test_javascript_rounds_a_power_once() -> None:
    powers = _powers()
    script = f"""
        const show = value => Object.is(value, -0) ? "-0" : String(value);
        console.log(JSON.stringify({json.dumps(powers)}.map(([base, exponent]) => {{
            try {{ return show(_float_power(base, exponent)); }}
            catch (error) {{ return error.message; }}
        }})));
    """
    for (base, exponent), text in zip(
        powers, json.loads(run_js_runtime_script(script)), strict=True
    ):
        expected = _nearest_power(base, exponent)
        if math.isinf(expected):
            assert text == "Exponentiation result too large", (base, exponent)
        else:
            assert repr(float(text)) == repr(expected), (base, exponent)


@pytest.mark.skipif(NODE is None, reason="Node.js is not installed")
def test_both_ways_to_compute_a_javascript_power_agree() -> None:
    """The exact one is rarely needed, so it is called for every pair here."""
    powers = [(abs(base), exponent) for base, exponent in _powers()][::7]
    parts = [(*math.frexp(base), exponent) for base, exponent in powers]
    script = f"""
        console.log(JSON.stringify({json.dumps(parts)}.map(([fraction, twos, exponent]) =>
            String(_exactPower(fraction, twos, exponent)))));
    """
    for (base, exponent), text in zip(
        powers, json.loads(run_js_runtime_script(script)), strict=True
    ):
        if not math.isinf(expected := _nearest_power(base, exponent)):
            assert float(text) == expected, (base, exponent)


def test_only_a_program_with_a_float_power_carries_its_runtime() -> None:
    def compiled(type_name: str) -> str:
        return compile_to_js(
            f"func main() -> Unit with io\n  let x: {type_name} = 3\n"
            "  print(x ** 4)\nend func\n"
        )

    assert "_positivePower" in compiled("Float")
    assert "_positivePower" not in compiled("Int")
