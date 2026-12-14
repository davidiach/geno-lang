"""An index outside its collection reads the same on every backend (#246)."""

from __future__ import annotations

import shutil
import sys

import pytest

from geno.api import RunConfig, run
from geno.compiler import compile_to_python
from geno.diagnostics import ErrorCode, runtime_error_code_for_message
from geno.js_compiler import compile_to_js
from geno.tests._script_runner import run_node_code, run_python_code

_NODE = shutil.which("node")

CASES = [
    ("let xs = [1, 2]\n    print(xs[5])", "Index 5 out of bounds for list of length 2"),
    ('let s = "ab"\n    print(s[-3])', "Index -3 out of bounds for string of length 2"),
    (
        "var a = array_new(2, 0)\n    print(a[7])",
        "Index 7 out of bounds for array of length 2",
    ),
    (
        "var a = array_new(2, 0)\n    a[4] = 1",
        "Index 4 out of bounds for array of length 2",
    ),
    (
        "var v: Vec[Int] = vec_new()\n    v.push(1)\n    v[3] = 2",
        "Index 3 out of bounds for vec of length 1",
    ),
    (
        "var v: Vec[Int] = vec_new()\n    print(vec_get(v, 3))",
        "vec_get index 3 out of bounds (length 0)",
    ),
]


def _source(body: str) -> str:
    return f"func main() -> Unit with io, mutation\n    {body}\nend func\n"


def _last_line(text: str) -> str:
    return text.strip().splitlines()[-1]


@pytest.mark.parametrize(("body", "message"), CASES)
def test_the_interpreter(body: str, message: str) -> None:
    result = run(_source(body), config=RunConfig(capabilities={"print"}))
    assert not result.ok
    (diagnostic,) = result.diagnostics
    assert diagnostic.message == message


@pytest.mark.parametrize(("body", "message"), CASES)
def test_compiled_python(body: str, message: str) -> None:
    result = run_python_code(
        compile_to_python(_source(body)), python_executable=sys.executable
    )
    assert _last_line(result.stderr) == f"Runtime Error: {message}"


@pytest.mark.skipif(_NODE is None, reason="Node.js is not installed")
@pytest.mark.parametrize(("body", "message"), CASES)
def test_compiled_javascript(body: str, message: str) -> None:
    js_code = compile_to_js(_source(body))
    assert isinstance(js_code, str)
    result = run_node_code(js_code, node_executable=_NODE or "node")
    assert _last_line(result.stderr) == f"Runtime Error: {message}"


@pytest.mark.parametrize(("body", "message"), CASES[:5])
def test_each_message_is_classified_as_an_index_error(body: str, message: str) -> None:
    code = runtime_error_code_for_message(message)
    assert code is ErrorCode.RUNTIME_INDEX_OUT_OF_BOUNDS
