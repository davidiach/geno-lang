"""Showing or converting a value stops at the run's output limit and deadline."""

import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from geno import RunConfig
from geno import run as geno_run
from geno.api import _result_to_json
from geno.builtins import format_value, format_value_within
from geno.interpreter import Interpreter
from geno.repl import REPL
from geno.sandbox import SandboxConfig
from geno.sandbox import TimeoutError as SandboxTimeout
from geno.values import (
    ArrayValue,
    ConstructorValue,
    MutableMapValue,
    RuntimeLimitError,
    SetValue,
    VecValue,
    value_to_json,
)

# The text of a value with this many levels would have over 10^12 characters.
LEVELS = 40
# Far more than the limits below allow, and far less than the whole text needs.
ENDS_WITHIN = 15.0


def _program(result: str, last: str) -> str:
    return f"""type Tree =
    | Leaf
    | Node(a: Tree, b: Tree)

func main() -> {result}
    var tree: Tree = Leaf
    for i in range(0, {LEVELS}) do
        tree = Node(tree, tree)
    end for
    {last}
end func
"""


def _nested(levels: int) -> Any:
    value: Any = ConstructorValue("Leaf", {})
    for _ in range(levels):
        value = ConstructorValue("Node", {"a": value, "b": value})
    return value


def _run(source: str, **config: Any) -> tuple[Any, float]:
    started = time.monotonic()
    result = geno_run(source, RunConfig(capabilities={"print"}, **config))
    return result, time.monotonic() - started


def _run_unsafe(tmp_path: Path, source: str, *flags: str) -> Any:
    program = tmp_path / "main.geno"
    program.write_text(source, encoding="utf-8")
    started = time.monotonic()
    result = subprocess.run(
        [sys.executable, "-m", "geno", "run", "--unsafe", *flags, str(program)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert time.monotonic() - started < ENDS_WITHIN
    return result


def test_print_stops_at_the_output_limit() -> None:
    result, elapsed = _run(_program("Unit", 'print("first")\n    print(tree)'))
    assert not result.ok
    assert result.output == "first\n"
    assert result.diagnostics[0].message == "Output limit exceeded (100000 characters)"
    assert elapsed < ENDS_WITHIN


def test_print_stops_at_the_deadline() -> None:
    result, elapsed = _run(
        _program("Unit", "print(tree)"), timeout=0.5, max_output_length=10**12
    )
    assert not result.ok
    assert result.diagnostics[0].message == "Execution timed out after 0.5 seconds"
    assert elapsed < ENDS_WITHIN


@pytest.mark.parametrize(
    ("result_type", "last"),
    [("Tree", "return tree"), ("Result[Int, Tree]", "return Err(tree)")],
)
def test_the_result_of_a_run_is_converted_within_its_limits(
    result_type: str, last: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _program(result_type, last)
    result, elapsed = _run(source, timeout=0.5)
    assert not result.ok
    assert result.value is None
    assert result.diagnostics[0].message == "Execution timed out after 0.5 seconds"
    assert elapsed < ENDS_WITHIN

    monkeypatch.setattr("geno.api._MAX_REPEATED_RESULT_PARTS", 1000)
    result, _ = _run(source, timeout=None)
    assert not result.ok
    assert "repeats the same parts more than 1000 times" in (
        result.diagnostics[0].message
    )


@pytest.mark.parametrize(
    ("result_type", "last"),
    [
        ("Tree", "return tree"),
        ("Result[Int, Tree]", "return Err(tree)"),
        ("Result[Tree, Int]", "return Ok(tree)"),
    ],
)
def test_geno_run_unsafe_displays_the_result_within_its_limits(
    result_type: str, last: str, tmp_path: Path
) -> None:
    source = _program(result_type, last)
    result = _run_unsafe(tmp_path, source)
    assert result.returncode == 1
    assert result.stdout == ""
    assert "Output limit exceeded (100000 characters)" in result.stderr

    flags = ["--timeout", "1", "--max-output-length", "1000000000000"]
    result = _run_unsafe(tmp_path, source, *flags)
    assert result.returncode == 1
    assert result.stdout == ""
    assert "Execution timed out after 1.0 seconds" in result.stderr


def test_the_result_of_an_entry_function_has_the_same_limits(tmp_path: Path) -> None:
    source = _program("Tree", "return tree").replace(
        "func main", '@untested("large result")\nfunc build'
    )
    result = _run_unsafe(tmp_path, source, "--entry", "build")
    assert result.returncode == 1
    assert "Output limit exceeded (100000 characters)" in result.stderr

    result = _run_unsafe(
        tmp_path, source, "--entry", "build", "--json", "--timeout", "1"
    )
    assert result.returncode == 1
    (diagnostic,) = json.loads(result.stdout)["diagnostics"]
    assert diagnostic["message"] == "Execution timed out after 1.0 seconds"


def test_the_repl_shows_a_value_within_the_limits(
    capsys: pytest.CaptureFixture[str],
) -> None:
    repl = REPL()
    started = time.monotonic()
    repl._execute("type Tree = Leaf | Node(a: Tree, b: Tree)")
    repl._execute("let t0: Tree = Leaf")
    for level in range(LEVELS):
        repl._execute(f"let t{level + 1} = Node(t{level}, t{level})")
    capsys.readouterr()
    repl._execute(f"t{LEVELS}")
    assert "Output limit exceeded (100000 characters)" in capsys.readouterr().out
    repl._execute("1 + 1")
    assert capsys.readouterr().out == "=> 2\n"
    assert time.monotonic() - started < ENDS_WITHIN


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        ("[1, 22]", "[1, 22]"),
        ('"1234567"', "1234567"),
        ("1234567", "1234567"),
        ("-12.375", "-12.375"),
    ],
)
def test_a_value_that_fits_exactly_is_printed(value: str, shown: str) -> None:
    source = f"func main() -> Unit\n    print({value})\nend func\n"
    result, _ = _run(source, max_output_length=8)
    assert (result.ok, result.output) == (True, shown + "\n")
    result, _ = _run(source, max_output_length=7)
    assert (result.ok, result.output) == (False, "")
    assert result.diagnostics[0].message == "Output limit exceeded (7 characters)"


def test_a_result_that_fits_exactly_is_displayed(tmp_path: Path) -> None:
    source = "func main() -> List[Int]\n    return [1, 22]\nend func\n"
    result = _run_unsafe(tmp_path, source, "--max-output-length", "7")
    assert (result.returncode, result.stdout) == (0, "=> [1, 22]\n")
    result = _run_unsafe(tmp_path, source, "--max-output-length", "6")
    assert (result.returncode, result.stdout) == (1, "")


def _cyclic_array() -> ArrayValue:
    array = ArrayValue([1])
    array._elements.append(array)
    return array


def _vec(*items: Any) -> VecValue:
    vec = VecValue()
    vec._elements.extend(items)
    return vec


def _set(*items: Any) -> SetValue:
    result = SetValue()
    result._data.update(items)
    return result


def _mutable_map(entries: dict[Any, Any]) -> MutableMapValue:
    result = MutableMapValue()
    result._data.update(entries)
    return result


VALUES = [
    [],
    [True, False, 1, -2.5, None, 'a\n"b"', b"\x00\xff"],
    (1,),
    (1, [2, (3, "x")]),
    {"k": [1], 2: {}},
    ConstructorValue("Some", {"value": ConstructorValue("None", {})}),
    ArrayValue([1, ArrayValue([])]),
    _vec("v"),
    _set(3, 1, 2),
    _mutable_map({"a": _vec(1)}),
    [len],
    _cyclic_array(),
    _nested(6),
]


@pytest.mark.parametrize("value", VALUES, ids=lambda value: type(value).__name__)
def test_the_bounded_display_is_the_whole_text_or_nothing(value: Any) -> None:
    text = format_value(value)
    assert format_value_within(value, len(text), lambda: None) == text
    assert format_value_within(value, len(text) - 1, lambda: None) is None


@pytest.mark.parametrize("value", VALUES, ids=lambda value: type(value).__name__)
def test_the_bounded_conversion_gives_the_same_json(value: Any) -> None:
    assert _result_to_json(value, Interpreter()) == value_to_json(value)


def test_arrays_that_hold_each_other_are_converted_within_the_limits() -> None:
    # Each of the 12! orders of visiting them is another part of the JSON form.
    arrays = [ArrayValue([]) for _ in range(12)]
    for array in arrays:
        array._elements.extend(arrays)
    interpreter = Interpreter(sandbox_config=SandboxConfig(timeout=0.5))
    started = time.monotonic()
    with pytest.raises(SandboxTimeout), interpreter.run_deadline():
        _result_to_json(arrays[0], interpreter)
    assert time.monotonic() - started < ENDS_WITHIN
    with pytest.raises(RuntimeLimitError):
        _result_to_json(arrays[0], Interpreter())


def test_a_large_result_without_repeats_is_returned() -> None:
    source = (
        "func main() -> List[(Int, Int)]\n"
        "    return enumerate(range(0, 200000))\nend func\n"
    )
    result, _ = _run(source, timeout=60.0)
    assert result.ok, result.diagnostics
    assert len(result.value) == 200_000
    assert result.value[-1] == {"_tuple": [199_999, 199_999]}


def test_running_out_of_memory_for_the_result_is_a_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _fail(*_args: object) -> None:
        raise MemoryError

    monkeypatch.setattr("geno.api.value_to_json", _fail)
    result, _ = _run("func main() -> Int\n    return 1\nend func\n")
    assert not result.ok
    assert result.diagnostics[0].message == "Memory limit exceeded"
