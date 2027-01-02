"""A value is checked against the size limits as it is made or grown, only then.

The interpreter used to walk every collection a call was given or returned, and
compiled code everything a list or tuple literal or a fold's accumulator held,
so a loop cost the size of what it passed along. These tests hold both halves:
nothing over a limit can be made, and nothing made is walked again.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

import geno
from geno.compiler import compile_to_python
from geno.interpreter import Interpreter, RuntimeLimitError
from geno.js_compiler import compile_to_js
from geno.parser import parse
from geno.sandbox import SandboxConfig
from geno.tests._script_runner import GENERATED_PROGRAM_TIMEOUT
from geno.values import ArrayValue, BuiltinFunction, ConstructorValue, VecValue

SIZE_LIMIT = 20
BITS_LIMIT = 64

# Each program ends within its steps if nothing stops it, holding the value
# the message names. `grow` programs reach the limit inside another value.
OVER_THE_LIMIT = {
    "string +": ('var s = "ab"', "s = s + s", "String size exceeds limit (32 > 20)"),
    "string in a record": (
        'var b = Box("ab", [])',
        "b.text = b.text + b.text",
        "String size exceeds limit (32 > 20)",
    ),
    "f-string": (
        'var s = "abcd"',
        's = f"{s}{s}"',
        "String size exceeds limit (",
    ),
    "string builtin": (
        'var s = "ab"',
        's = s.replace("a", "aaab")',
        "String size exceeds limit",
    ),
    "text of a value": (
        "var xs: List[Int] = [1000]\n    var s = [to_string(0)]",
        "xs = xs + [1000]\n        s = [to_string(xs)]",
        "String size exceeds limit",
    ),
    "append": ("var xs = [0]", "xs = xs.append(i)", "List size exceeds limit"),
    "list +": ("var xs = [0]", "xs = xs + xs", "List size exceeds limit (32 > 20)"),
    "list +=": ("var xs = [0]", "xs += [i, i]", "List size exceeds limit (21 > 20)"),
    "list in a record": (
        'var b = Box("", [0])',
        "b.items = b.items + b.items",
        "List size exceeds limit (32 > 20)",
    ),
    "list in a list": (
        "var xs = [[0]]",
        "xs = [xs[0] + xs[0]]",
        "List size exceeds limit (32 > 20)",
    ),
    "list in a tuple": (
        "var t = (0, [0])",
        "t = (i, t.1 + t.1)",
        "List size exceeds limit (32 > 20)",
    ),
    "list in an option": (
        "var t = Some([0])",
        "t = Some(unwrap(t) + unwrap(t))",
        "List size exceeds limit (32 > 20)",
    ),
    "list in an array": (
        "var a = array_new(2, [0])",
        "a[1] = a[1] + a[1]",
        "List size exceeds limit (32 > 20)",
    ),
    "list a callback makes": (
        "var xs = [[0]]",
        "xs = xs.map(fn(x: List[Int]) -> x + x)",
        "List size exceeds limit (32 > 20)",
    ),
    "list a fold makes": (
        "var xs = [0]",
        "xs = [1].fold(xs, fn(a: List[Int], x: Int) -> a + a)",
        "List size exceeds limit (32 > 20)",
    ),
    "flat_map": (
        "var xs = [0]",
        "xs = xs.flat_map(fn(x: Int) -> [x, x])",
        "List size exceeds limit",
    ),
    "groups": (
        "var xs = [0]\n    var gs = xs.group_by(fn(x: Int) -> 0)",
        "xs = xs + xs\n        gs = xs.group_by(fn(x: Int) -> 0)",
        "List size exceeds limit (32 > 20)",
    ),
    "comprehension": (
        "var xs = [0]",
        "xs = [x for x in range(0, xs.length() * 2)]",
        "List size exceeds limit",
    ),
    "map": (
        "var m: Map[Int, Int] = {}",
        "m = m.insert(i, i)",
        "Map size exceeds limit (21 > 20)",
    ),
    "map in a map": (
        "var m: Map[Int, Map[Int, Int]] = {0: {}}",
        "m = {0: m[0].insert(i, i)}",
        "Map size exceeds limit (21 > 20)",
    ),
    "vec in a record": (
        "let v: Vec[Int] = vec_new()\n    let t = (0, v)",
        "vec_push(t.1, i)",
        "Vec size exceeds limit (21 > 20)",
    ),
    "set in an option": (
        "let s: Set[Int] = set_new()\n    let t = Some(s)",
        "set_add(unwrap(t), i)",
        "Set size exceeds limit (21 > 20)",
    ),
    "mutable map by index": (
        "var m: MutableMap[Int, Int] = mutable_map_new()",
        "m[i] = i",
        "MutableMap size exceeds limit (21 > 20)",
    ),
    "array": (
        "var n = 1\n    var a = array_new(n, 0)",
        "n = n * 2\n        a = array_new(n, 0)",
        "Array size exceeds limit (32 > 20)",
    ),
    "integer": ("var n = 3", "n = n * n", "Integer exceeds maximum size"),
    "integer in a list": (
        "var xs = [3]",
        "xs = [xs[0] * xs[0]]",
        "Integer exceeds maximum size",
    ),
    "integer a builtin makes": (
        "var xs = [3]",
        "xs = [multiply(xs[0], xs[0])]",
        "Integer exceeds maximum size",
    ),
    "integer JSON holds": (
        'var j = json_parse("1")',
        'j = json_parse(f"{i}{i}{i}{i}{i}{i}{i}{i}{i}{i}")',
        "Integer exceeds maximum size (",
    ),
    "complement": (
        "var n = 9223372036854775807\n    n = n * 2 + 1",
        "n = ~n",
        "Integer exceeds maximum size (65 bits)",
    ),
}

PROGRAM = """
type Box = Box(text: String, items: List[Int])

@untested("stopped by a limit")
func main() -> Unit
    {SETUP}
    var i = 10
    while i < 50 do
        {STEP}
        i = i + 1
    end while
end func
"""


@pytest.fixture
def every_value_is_within_the_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    """Walk what the interpreter only looks at the size of, and expect nothing."""
    check_size = Interpreter._check_value_size

    def checked(self, value, location):
        check_size(self, value, location)
        try:
            self._check_collection_limits([value], location)
        except RuntimeLimitError as error:
            raise AssertionError(f"a value over a limit was made: {error}") from error

    monkeypatch.setattr(Interpreter, "_check_value_size", checked)


@pytest.mark.parametrize("case", OVER_THE_LIMIT)
@pytest.mark.usefixtures("every_value_is_within_the_limits")
def test_nothing_over_a_limit_can_be_made(case: str) -> None:
    setup, step, message = OVER_THE_LIMIT[case]
    result = geno.run(
        PROGRAM.replace("{SETUP}", setup).replace("{STEP}", step),
        config=geno.RunConfig(
            capabilities={"print"},
            max_collection_size=SIZE_LIMIT,
            max_integer_bits=BITS_LIMIT,
        ),
    )

    assert not result.ok
    assert message in result.diagnostics[0].message


PYTHON_RUNNER = """
import runpy, sys
limits = {"_GENO_MAX_COLLECTION_SIZE": %d, "_GENO_MAX_INTEGER_BITS": %d}
runpy.run_path(sys.argv.pop(1), limits, "__main__")
"""


def _run_python(
    source: str, tmp_path: Path, size_limit: int = SIZE_LIMIT
) -> subprocess.CompletedProcess[str]:
    code = compile_to_python(source)
    assert isinstance(code, str)
    program = tmp_path / "program.py"
    program.write_text(code, encoding="utf-8")
    return subprocess.run(
        [sys.executable, "-c", PYTHON_RUNNER % (size_limit, BITS_LIMIT), program],
        capture_output=True,
        text=True,
        timeout=GENERATED_PROGRAM_TIMEOUT,
    )


def _run_javascript(
    source: str, tmp_path: Path, size_limit: int = SIZE_LIMIT
) -> subprocess.CompletedProcess[str]:
    code = compile_to_js(source)
    assert isinstance(code, str)
    program = tmp_path / "program.js"
    program.write_text(
        f"globalThis.__GENO_MAX_COLLECTION_SIZE = {size_limit};\n{code}",
        encoding="utf-8",
    )
    return subprocess.run(
        ["node", program],
        capture_output=True,
        text=True,
        timeout=GENERATED_PROGRAM_TIMEOUT,
    )


@pytest.mark.parametrize("case", OVER_THE_LIMIT)
def test_compiled_python_cannot_make_it_either(case: str, tmp_path: Path) -> None:
    setup, step, message = OVER_THE_LIMIT[case]
    ran = _run_python(
        PROGRAM.replace("{SETUP}", setup).replace("{STEP}", step), tmp_path
    )

    assert ran.returncode == 1
    assert message in ran.stderr


# JavaScript's Ints stop at 2**53 on their own.
@pytest.mark.parametrize(
    "case", [case for case, over in OVER_THE_LIMIT.items() if "size exceeds" in over[2]]
)
def test_compiled_javascript_cannot_make_it_either(case: str, tmp_path: Path) -> None:
    setup, step, message = OVER_THE_LIMIT[case]
    ran = _run_javascript(
        PROGRAM.replace("{SETUP}", setup).replace("{STEP}", step), tmp_path
    )

    assert ran.returncode == 1
    assert message in ran.stderr


# A pair is a tuple of two, more than a limit of one, and no part of it is.
MAKES_PAIRS = {
    "enumerate": ("enumerate([1])", "enumerate([1][1:])"),
    "list_enumerate": ("list_enumerate([1])", "list_enumerate([1][1:])"),
    "zip": ("zip([1], [2])", "zip([1], [2][1:])"),
    "list_zip": ("list_zip([1], [2])", "list_zip([1], [2][1:])"),
    "map_entries": ("{1: 2}.entries()", "{1: 2}.remove(1).entries()"),
    "list_group_by": (
        "list_group_by([1], fn(x: Int) -> x)",
        "list_group_by([1][1:], fn(x: Int) -> x)",
    ),
    "split_once": ('split_once("a", "a")', 'split_once("a", "b")'),
    "string_split_once": (
        'string_split_once("a", "a")',
        'string_split_once("a", "b")',
    ),
}

MAKES_ONE = """
@untested("stopped by a limit")
func main() -> Unit
    let made = {CALL}
end func
"""


@pytest.mark.parametrize("case", MAKES_PAIRS)
def test_a_builtin_cannot_make_a_pair_over_the_limit(case: str, tmp_path: Path) -> None:
    makes_one, makes_none = MAKES_PAIRS[case]
    message = "Tuple size exceeds limit (2 > 1)"

    def run(call: str) -> list[str]:
        """What each backend refused the call with."""
        source = MAKES_ONE.replace("{CALL}", call)
        config = geno.RunConfig(max_collection_size=1)
        result = geno.run(source, config=config)
        ran = (_run_python(source, tmp_path, 1), _run_javascript(source, tmp_path, 1))
        assert [done.returncode for done in ran] == [int(not result.ok)] * 2
        return [
            " ".join(error.message for error in result.diagnostics),
            *(done.stderr for done in ran),
        ]

    assert all(message in refused for refused in run(makes_one))
    assert run(makes_none) == ["", "", ""]


def _interpreter(source: str, size_limit: int = 5) -> Interpreter:
    interpreter = Interpreter(
        check_examples=False,
        sandbox_config=SandboxConfig(max_collection_size=size_limit),
    )
    interpreter.run(parse(source), execute_main=False)
    return interpreter


TAKES_A_BOX = """
type Box = Box(items: List[List[Int]])

func keep(box: Box) -> Int
    return 0
end func

func kept(boxes: Array[Box]) -> Int
    let made = json_parse("{}")
    return 0
end func
"""


def test_what_a_host_passes_is_walked() -> None:
    interpreter = _interpreter(TAKES_A_BOX)
    box = ConstructorValue("Box", {"items": [[0] * 6]})

    with pytest.raises(RuntimeLimitError, match="List size exceeds limit"):
        interpreter.call_function(interpreter.global_env.lookup("keep"), [box])


def test_what_a_host_function_returns_or_changes_is_walked() -> None:
    interpreter = _interpreter(TAKES_A_BOX)
    boxes = ArrayValue([ConstructorValue("Box", {"items": []})])

    def returns(_text):
        return ConstructorValue("Ok", {"value": [[0] * 6]})

    def changes(_text):
        boxes[0] = ConstructorValue("Box", {"items": [[0] * 6]})
        return ()

    for host in (returns, lambda _text: {"a": [[0] * 6]}):
        interpreter._builtin_functions["json_parse"] = BuiltinFunction(
            "json_parse", host, 1, ["text"]
        )
        interpreter.global_env.bind(
            "json_parse", interpreter._builtin_functions["json_parse"]
        )
        interpreter._prelude_bindings["json_parse"] = interpreter._builtin_functions[
            "json_parse"
        ]
        with pytest.raises(RuntimeLimitError, match="List size exceeds limit"):
            interpreter.call_function(interpreter.global_env.lookup("kept"), [boxes])

    with pytest.raises(RuntimeLimitError, match="List size exceeds limit"):
        interpreter._call_function(
            BuiltinFunction("host", changes, 1, ["boxes"]), [boxes], trusted=True
        )


LOOPS = """
type Item = Item(id: Int, name: String)

func pick(items: List[Item], i: Int) -> Item
    example [Item(1, "a")], 0 -> Item(1, "a")
    return items[i]
end func

func main() -> Int
    let items = [Item(i, "x") for i in range(0, {N})]
    let seen: Set[Int] = set_from_list(range(0, {N}))
    var index: MutableMap[Int, Int] = mutable_map_new()
    var total = 0
    var i = 0
    while i < items.length() do
        index[i] = i
        if i in seen then
            total = total + pick(items, i).id + mutable_map_size(index)
        end if
        i = i + 1
    end while
    return total
end func
"""


def test_a_call_does_not_walk_a_collection_the_program_made(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    walked = 0
    walk = Interpreter._check_collection_limits

    def counting(self, roots, location):
        nonlocal walked
        walked += sum(len(root) for root in roots if isinstance(root, (list, VecValue)))
        walk(self, roots, location)

    monkeypatch.setattr(Interpreter, "_check_collection_limits", counting)
    n = 300
    result = geno.run(LOOPS.replace("{N}", str(n)))

    assert result.ok
    assert result.value_raw == n * (n - 1) // 2 + n * (n + 1) // 2
    # `range`'s own results; a call per item would walk n * n items.
    assert walked <= 10 * n


PASSED_ALONG = """
func next(rows: List[(Int, Int)], total: Int) -> (List[(Int, Int)], Int)
    example ([], 1) -> ([], 2)
    return (rows, total + 1)
end func

func main() -> Unit
    let rows = range(0, {N}).fold([], fn(acc: List[(Int, Int)], x: Int) -> acc.append((x, x)))
    var state = (rows, 0)
    while state.1 < {N} do
        let (kept, total) = next(state.0, state.1)
        let both = [kept, kept]
        state = (both[0], total)
    end while
    print(state.1)
end func
"""


def _count_python(code: str, program: Path) -> subprocess.CompletedProcess[str]:
    header = "def _check_collection_kind(kind: str, size: int) -> None:\n"
    assert code.count(header) == 1
    code = code.replace(header, f"{header}    _sizes.append(size)\n")
    program.write_text(code, encoding="utf-8")
    runner = (
        "import runpy, sys; sizes = []\n"
        "runpy.run_path(sys.argv.pop(1), {'_sizes': sizes}, '__main__')\n"
        "print(len(sizes))"
    )
    return subprocess.run(
        [sys.executable, "-c", runner, program, "--cap", "print"],
        capture_output=True,
        text=True,
        timeout=GENERATED_PROGRAM_TIMEOUT,
    )


def _count_javascript(code: str, program: Path) -> subprocess.CompletedProcess[str]:
    header = "function _checkCollectionKind(kind, size) {\n"
    assert code.count(header) == 1
    code = code.replace(header, f"{header}    globalThis.__sizes += 1;\n")
    program.write_text(
        "globalThis.__sizes = 0;\n"
        "process.on('exit', () => console.log(globalThis.__sizes));\n" + code,
        encoding="utf-8",
    )
    return subprocess.run(
        ["node", program, "--cap", "print"],
        capture_output=True,
        text=True,
        timeout=GENERATED_PROGRAM_TIMEOUT,
    )


@pytest.mark.parametrize(
    "compile_to, count",
    [(compile_to_python, _count_python), (compile_to_js, _count_javascript)],
)
def test_a_literal_or_a_fold_step_does_not_walk_what_it_holds(
    compile_to, count, tmp_path: Path
) -> None:
    n = 300
    ran = count(compile_to(PASSED_ALONG.replace("{N}", str(n))), tmp_path / "program")

    assert ran.returncode == 0, ran.stderr
    printed, checks = ran.stdout.split()
    assert printed == str(n)
    # Walking the pairs at each step checked n * n / 2 of them or more.
    assert int(checks) <= 20 * n
