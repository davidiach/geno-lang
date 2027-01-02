"""A pattern binds each name once, and a type parameter list names each once."""

from __future__ import annotations

import pytest

from geno.api import check
from geno.tests.test_backend_parity import (
    HAS_NODE,
    _compiled_js_output,
    _compiled_python_output,
    _interpreter_output,
)


def _messages(source: str) -> list[tuple[str, int, int, str]]:
    return [
        (d.code.value, d.location.line, d.location.column, d.message)
        for d in check(source).diagnostics
    ]


def _main(body: str) -> str:
    return f"""type Pair = Pair(x: Int, y: Int)
func main() -> Unit with io
    {body}
end func
"""


@pytest.mark.parametrize(
    ("body", "name", "column"),
    [
        ("match (1, 2) with | (a, a) -> print(a) end match", "a", 29),
        ("print(match (1, 2) with | (a, a) -> a end match)", "a", 35),
        ("match [1] with | [a, ...a] -> print(a) | _ -> print(0) end match", "a", 26),
        (
            "match ([1], 2) with | ([a], a) -> print(a) | _ -> print(0) end match",
            "a",
            33,
        ),
        ("match Pair(1, 2) with | Pair(x: v, y: v) -> print(v) end match", "v", 43),
        (
            "match (1, 2) with | (1, a) | (a, a) -> print(a) | _ -> print(0) end match",
            "a",
            38,
        ),
        ("if let Some((a, a)) = Some((1, 2)) then print(a) end if", "a", 21),
        ("let (b, b) = (1, 2)", "b", 13),
        ("var (b, b): (Int, Int) = (1, 2)", "b", 13),
        ("let Pair(b, b) = Pair(1, 2)", "b", 17),
        ("for (c, c) in [(1, 2)] do print(c) end for", "c", 13),
        ("print([c for (c, c) in [(1, 2)] if c > 1])", "c", 22),
    ],
)
def test_a_pattern_that_binds_a_name_twice_is_one_error(
    body: str, name: str, column: int
) -> None:
    """The last part used to win, so `(a, a)` also matched unequal parts."""
    message = f"Duplicate binding '{name}' in a pattern; give each part its own name"
    assert _messages(_main(body)) == [("E309", 3, column, message)]


def test_parts_of_different_types_add_no_second_error() -> None:
    body = 'match (1, "s") with | (a, a) -> print(a) end match'
    assert [code for code, *_ in _messages(_main(body))] == ["E309"]
    body = 'let (a, a) = (1, "s")'
    assert [code for code, *_ in _messages(_main(body))] == ["E309"]


def test_alternatives_and_arms_reuse_names() -> None:
    source = _main("""match (1, 2) with
        | (2, n) | (n, 2) -> print(n)
        | (n, _) -> print(n + 10)
    end match
    for (a, _) in [(1, 2), (3, 4)] do
        for (b, a) in [(5, 6)] do
            print((a, b))
        end for
    end for
    print([match p with | (_, b) -> b end match for p in [(1, 2)]])""")
    outputs = [_interpreter_output(source), _compiled_python_output(source)]
    if HAS_NODE:
        outputs.append(_compiled_js_output(source))
    assert set(outputs) == {"1\n(6, 5)\n(6, 5)\n[2]\n"}


@pytest.mark.parametrize(
    "declaration",
    ["type P[T, T] = (T, T)", "type P[T, U, T] = P(a: T, b: U)"],
)
def test_a_type_names_each_type_parameter_once(declaration: str) -> None:
    """`P[Int, String]` took the last argument for both."""
    source = f"{declaration}\nfunc main() -> Unit\nend func\n"
    assert _messages(source) == [
        ("E320", 1, 1, "Duplicate type parameter 'T' in type 'P'")
    ]
