"""Builtins give one result on the interpreter, compiled Python and JavaScript.

Each case is an expression printed by a small program; the result must not
depend on the backend, the Python version or CPython object identity.
"""

import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from geno.api import RunConfig, run
from geno.compiler import compile_to_python
from geno.diagnostics import ErrorCode
from geno.js_compiler import compile_to_js
from geno.tests._script_runner import run_node_code, run_python_code
from geno.tests.test_backend_parity import HAS_NODE

_CAPS = {"print", "clock"}


def _runs(source: str) -> Iterator[tuple[str, str, str]]:
    """``(backend, stdout, error text)`` of *source* on every backend."""
    interpreted = run(source, config=RunConfig(timeout=10.0, capabilities=_CAPS))
    errors = " ".join(d.message for d in interpreted.diagnostics)
    yield "interpreter", str(interpreted.output), errors
    args = ["--cap", ",".join(sorted(_CAPS))]
    python = run_python_code(
        compile_to_python(source), python_executable=sys.executable, args=args
    )
    yield "python", python.stdout, python.stderr
    if HAS_NODE:
        code = compile_to_js(source)
        assert isinstance(code, str)
        node = run_node_code(code, args=args)
        yield "js", node.stdout, node.stderr


def _program(cases: list[tuple[str, str]]) -> str:
    lines = "".join(f"    print({expression})\n" for expression, _ in cases)
    return (
        "func main() -> Unit with io, clock\n"
        "    let inf = 1.0e308 * 10.0\n"
        "    let nan = inf - inf\n"
        f"{lines}end func\n"
    )


_VALUE_CASES = [
    # Left-to-right addition: sum() compensates rounding from Python 3.12.
    ("float_sum([0.1, 0.2, 0.3])", "0.6000000000000001"),
    ("[0.1, 0.2, 0.3].sum()", "0.6000000000000001"),
    ("float_sum([1.0e16, 1.0, -1.0e16])", "0.0"),
    ("float_sum([])", "0.0"),
    # An astral character is one character, not two UTF-16 units.
    (
        'bytes_from_hex("😀b")',
        'Err(error: "bytes_from_hex: invalid hex character")',
    ),
    (
        'bytes_from_hex("😀")',
        'Err(error: "bytes_from_hex: hex string must have even length")',
    ),
    ("json_to_string(())", "null"),
    ("json_to_string([(), ()])", "[null,null]"),
    ("json_to_string((1, ()))", "[1,null]"),
    # Whole seconds, rounded down.
    ('clock_format(1704067199.9999998, "%Y-%m-%d")', "2023-12-31"),
    ('clock_format(253402300799.9, "%Y %H:%M:%S")', "9999 23:59:59"),
    ('clock_format(951782400.0, "%d %%Y %d%%")', "29 %Y 29%"),
    ('clock_parse("2024-01-01", "%Y-%m-%d")', "Some(value: 1704067200.0)"),
    ('clock_parse("2024-01-01\\n", "%Y-%m-%d")', "None"),
    ('clock_parse("\u0662\u0660\u0662\u0664-01-01", "%Y-%m-%d")', "None"),
    ('clock_parse("%2024%", "%%%Y%%")', "Some(value: 1704067200.0)"),
    ('datetime_parse("2024-01-01\\n", "%Y-%m-%d")', "None"),
    ("datetime_elapsed(100, 7)", "-93"),
    # A quoted String escapes an unpaired surrogate, as JSON text does.
    ("[from_char_code(55357)]", '["\\ud83d"]'),
    ("to_string(Some(from_char_code(57343)))", 'Some(value: "\\udfff")'),
    ('f"{[from_char_code(55296)]}"', '["\\ud800"]'),
    ("bytes_from_utf8(from_char_code(128512))", "Bytes(f09f9880)"),
]


def test_builtin_values_agree() -> None:
    expected = "".join(f"{value}\n" for _, value in _VALUE_CASES)
    for backend, stdout, error in _runs(_program(_VALUE_CASES)):
        assert (stdout, error) == (expected, ""), backend


_CLOCK_RANGE = "clock_format: timestamp must be finite and before the year 10000"
_CLOCK_REPEAT = "clock_parse: directive '%Y' appears more than once in format string"
_SURROGATE = ": text contains the unpaired surrogate U+D800, which UTF-8 cannot encode"


@pytest.mark.parametrize(
    ("expression", "message"),
    [
        ('datetime_format(9007199254740991, "%Y")', _CLOCK_RANGE),
        ('clock_format(253402300800.0, "%Y-%m-%d")', _CLOCK_RANGE),
        ('clock_format(inf, "%Y")', _CLOCK_RANGE),
        ('clock_format(nan, "%Y")', _CLOCK_RANGE),
        ('clock_parse("2024 2024", "%Y %Y")', _CLOCK_REPEAT),
        ('datetime_parse("2024 01 2024", "%Y %m %Y")', _CLOCK_REPEAT),
        ('"a" + from_char_code(55296)', "print" + _SURROGATE),
        ("bytes_from_utf8(from_char_code(55296))", "bytes_from_utf8" + _SURROGATE),
        *(
            (f"{function}({value})", f"cannot convert float {name} to integer")
            for function in (
                "floor",
                "ceil",
                "round",
                "float_to_int",
                "math_floor",
                "math_ceil",
                "math_round",
            )
            for value, name in (("nan", "NaN"), ("0.0 - inf", "infinity"))
        ),
    ],
)
def test_builtin_errors_agree(expression: str, message: str) -> None:
    for backend, stdout, error in _runs(_program([(expression, "")])):
        assert stdout == "", backend
        assert message in error, backend


def test_nan_equals_nothing_at_any_depth() -> None:
    """Not even itself: Python's ``==`` and ``in`` pass over identical objects."""
    values = {
        "list": "[nan]",
        "tuple": "(nan, 1)",
        "map value": '{"a": nan}',
        "option": "Some(nan)",
        "record": "P(nan)",
        "nested": "Some([P(nan)])",
        "set": "set_from_list([nan])",
        "vec": "vec_from_list([nan])",
        "array": "array_from_list([nan])",
    }
    body = "".join(
        f"""
    let v{i} = {value}
    print((v{i} == v{i}, {value} == {value}, v{i} != v{i}, contains(list: [v{i}], element: v{i}), v{i} in [v{i}], list_index_of([v{i}], v{i}), length(unique([v{i}, v{i}]))))
"""
        for i, value in enumerate(values.values())
    )
    source = f"""
type P = P(x: Float)
type Node = Node(v: Float, children: Vec[Node])

func same[T](a: T, b: T) -> Bool
    example 1, 1 -> true
    return a == b
end func

func main() -> Unit with io, mutation
    let inf = 1.0e308 * 10.0
    let nan = inf - inf
{body}
    print((contains(list: [nan], element: nan), nan in [nan], same([nan], [nan])))
    print((same([inf], [inf]), P(1.0) == P(1.0), [1.0] == [1], contains(list: [(1.0, 2)], element: (1.0, 2))))
    let kids: Vec[Node] = vec_new()
    vec_push(kids, Node(1.0, kids))
    print(kids == kids)
    vec_push(kids, Node(nan, kids))
    print(kids == kids)
end func
"""
    expected = "(false, false, true, false, false, None, 2)\n" * len(values)
    expected += "(false, false, false)\n(true, true, true, true)\ntrue\nfalse\n"
    for backend, stdout, error in _runs(source):
        assert (stdout, error) == (expected, ""), backend


def test_datetime_elapsed_is_exact_beyond_the_javascript_range() -> None:
    """The Python backends hold larger integers; only JavaScript cannot."""
    source = _program([("datetime_elapsed(-9007199254740991, 1114112)", "")])
    for backend, stdout, error in _runs(source):
        if backend == "js":
            assert "exceeds JavaScript safe integer range" in error
        else:
            assert (stdout, error) == ("9007199255855103\n", ""), backend


def _file_system_runs(source: str, work: Path) -> Iterator[tuple[str, str]]:
    """``(lane, stdout)`` of *source* on every lane, run from *work*."""
    program = work / "main.geno"
    program.write_text(source, encoding="utf-8")
    (work / "main.py").write_text(compile_to_python(source), encoding="utf-8")
    lanes = {
        "isolated": [sys.executable, "-m", "geno", "run"],
        "interpreter": [sys.executable, "-m", "geno", "run", "--unsafe"],
        "python": [sys.executable, "main.py"],
    }
    if HAS_NODE:
        code = compile_to_js(source)
        assert isinstance(code, str)
        (work / "main.js").write_text(code, encoding="utf-8")
        lanes["js"] = ["node", "main.js"]
    root = str(Path(__file__).resolve().parents[2])
    env = {**os.environ, "PYTHONPATH": root, "PYTHONIOENCODING": "utf-8"}
    for lane, argv in lanes.items():
        file = ["main.geno"] if argv[-1] != "main.js" and "-m" in argv else []
        result = subprocess.run(
            [*argv, "--cap", "print,fs", *file],
            capture_output=True,
            encoding="utf-8",
            timeout=60,
            cwd=work,
            env=env,
        )
        assert (result.returncode, result.stderr) == (0, ""), lane
        yield lane, result.stdout


def test_a_path_or_text_no_file_can_hold_is_reported_as_a_value(tmp_path) -> None:
    source = """
func main() -> Unit with io, fs
    let nul = "a" + from_char_code(0)
    print(fs_list_dir(nul).is_err())
    print(fs_exists(nul))
    print(fs_exists(from_char_code(55296)))
    print(fs_write_text("kept.txt", "old").is_ok())
    print(fs_write_text("kept.txt", "ab" + from_char_code(55296)).is_err())
    print(fs_read_text("kept.txt"))
    print(fs_write_text("new.txt", from_char_code(55296)).is_err())
    print(fs_exists("new.txt"))
end func
"""
    for lane, stdout in _file_system_runs(source, tmp_path):
        expected = 'true\nfalse\nfalse\ntrue\ntrue\nOk(value: "old")\ntrue\nfalse\n'
        assert stdout == expected, lane
        (tmp_path / "kept.txt").unlink()


@pytest.mark.parametrize(
    "expression, operation",
    [
        ("deep(6000) == deep(6000)", "'=='"),
        ("deep(6000) != deep(6000)", "'!='"),
        ("length(set_from_list([deep(6000)]))", "set_from_list"),
        ('f"{deep(20000)}"', "an f-string"),
    ],
)
def test_a_value_nested_too_deeply_is_a_located_limit(
    expression: str, operation: str, caplog: pytest.LogCaptureFixture
) -> None:
    source = f"""
type T = Leaf | Node(l: T, v: Int)

@untested("builds a deep value")
func build(n: Int, acc: T) -> T
    if n == 0 then
        return acc
    end if
    return build(n - 1, Node(acc, n))
end func

@untested("builds a deep value")
func deep(n: Int) -> T
    return build(n, Leaf)
end func

func main() -> Unit with io
    print({expression})
end func
"""
    result = run(
        source,
        config=RunConfig(timeout=30.0, capabilities={"print"}, max_recursion_depth=500),
    )
    [diagnostic] = result.diagnostics
    assert diagnostic.code == ErrorCode.SANDBOX_RECURSION_LIMIT
    assert diagnostic.message.startswith(
        f"Maximum recursion depth exceeded in {operation}."
    )
    assert diagnostic.location is not None and diagnostic.location.line == 18
    assert "Internal error" not in caplog.text
