"""A `let` in a nested block must not leak into the enclosing scope.

Geno blocks scope their bindings: `test_shadowing` in ``test_interpreter.py``
pins the interpreter to returning 5 for a program whose `if` body rebinds `x`
to 10, and the JS backend agrees because `const`/`let` are block scoped in
JavaScript.  The Python backend emitted the same name inside the block, and
Python scopes per function rather than per block, so the inner binding
overwrote the outer one and the compiled program returned 10 -- a wrong
answer, silently, on the project's own test program.

The compiler now renames a binding that shadows an enclosing one and resolves
later references in that block to the fresh name.  Re-binding in the *same*
block is left alone: the interpreter and the Python backend both treat that
as a rebind (a closure created before it observes the new value), so renaming
there would introduce a divergence rather than remove one.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest

from geno.compiler import compile_to_python
from geno.interpreter import Interpreter
from geno.lexer import Lexer
from geno.parser import Parser

# (id, function body, expected result)
SCOPE_CASES = [
    pytest.param(
        "    let x: Int = 5\n    if true then\n        let x: Int = 10\n    end if\n    return x",
        5,
        id="if_body",
    ),
    pytest.param(
        "    let x: Int = 5\n    if false then\n        let x: Int = 1\n    else\n        let x: Int = 10\n    end if\n    return x",
        5,
        id="else_body",
    ),
    pytest.param(
        "    let x: Int = 5\n    var n: Int = 0\n    while n < 1 do\n        let x: Int = 10\n        n = n + 1\n    end while\n    return x",
        5,
        id="while_body",
    ),
    pytest.param(
        "    let x: Int = 5\n    if true then\n        if true then\n            let x: Int = 10\n        end if\n    end if\n    return x",
        5,
        id="doubly_nested",
    ),
    pytest.param(
        "    var x: Int = 5\n    if true then\n        var x: Int = 10\n    end if\n    return x",
        5,
        id="var_binding",
    ),
    pytest.param(
        "    let x: Int = 5\n    if true then\n        let x: Int = 1\n    end if\n    if true then\n        let x: Int = 2\n    end if\n    return x",
        5,
        id="two_sibling_blocks",
    ),
    # The inner binding is still usable inside its own block.
    pytest.param(
        "    let x: Int = 5\n    if true then\n        let x: Int = 10\n        return x\n    end if\n    return x",
        10,
        id="inner_binding_is_visible_inside",
    ),
    # Same-scope rebinding is a rebind, not a new scope.
    pytest.param(
        "    let x: Int = 5\n    let x: Int = 10\n    return x",
        10,
        id="same_scope_rebind",
    ),
    # A block that shadows nothing must be untouched.
    pytest.param(
        "    let x: Int = 5\n    if true then\n        let y: Int = 10\n    end if\n    return x",
        5,
        id="no_shadowing",
    ),
]


def _program(body: str) -> str:
    return f"func main() -> Int\n{body}\nend func\n"


@pytest.mark.parametrize(("body", "expected"), SCOPE_CASES)
def test_compiled_python_scopes_block_bindings(body: str, expected: int) -> None:
    """This is the lane that was wrong: Python has no block scope."""
    namespace: dict[str, Any] = {}
    exec(compile_to_python(_program(body)), namespace)
    assert namespace["main"]() == expected


@pytest.mark.parametrize(("body", "expected"), SCOPE_CASES)
def test_interpreter_scopes_block_bindings(body: str, expected: int) -> None:
    program = Parser(Lexer(_program(body)).tokenize()).parse_program()
    assert Interpreter().run(program) == expected


@pytest.mark.parametrize(("body", "expected"), SCOPE_CASES)
def test_interpreter_and_compiled_python_agree(body: str, expected: int) -> None:
    """The divergence itself, stated directly."""
    source = _program(body)
    program = Parser(Lexer(source).tokenize()).parse_program()
    namespace: dict[str, Any] = {}
    exec(compile_to_python(source), namespace)
    assert Interpreter().run(program) == namespace["main"]()


def test_parameter_is_not_overwritten_by_a_nested_binding() -> None:
    source = """func main() -> Int
    example () -> 5
    return helper(5)
end func

func helper(p: Int) -> Int
    example (1) -> 1
    if true then
        let p: Int = 10
    end if
    return p
end func
"""
    namespace: dict[str, Any] = {}
    exec(compile_to_python(source), namespace)
    assert namespace["main"]() == 5


def test_shadowed_binding_does_not_collide_with_a_real_user_name() -> None:
    """The generated name must not capture a name the program itself uses."""
    source = _program(
        "    let x: Int = 5\n"
        "    if true then\n"
        "        let x: Int = 10\n"
        "        let y: Int = x\n"
        "        return y\n"
        "    end if\n"
        "    return x"
    )
    namespace: dict[str, Any] = {}
    exec(compile_to_python(source), namespace)
    assert namespace["main"]() == 10


def test_geno_run_agrees_with_the_interpreter_lane(tmp_path: Path) -> None:
    """End to end, both `geno run` lanes must print the same result."""
    program = tmp_path / "prog.geno"
    program.write_text(
        _program(
            "    let x: Int = 5\n    if true then\n        let x: Int = 10\n    end if\n    return x"
        ),
        encoding="utf-8",
    )
    root = Path(__file__).resolve().parents[2]
    statuses = []
    for extra in ([], ["--unsafe"]):
        completed = subprocess.run(
            [sys.executable, "-m", "geno", "run", *extra, str(program)],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        assert completed.stderr == "", completed.stderr[-400:]
        assert completed.stdout == ""
        statuses.append(completed.returncode)
    # The outer `x` is still 5, which an `Int` main now reports as its exit
    # status rather than printing (spec 4.1.1).
    assert statuses[0] == statuses[1] == 5


def test_generated_python_is_syntactically_valid_for_deep_nesting() -> None:
    """Renaming must survive several levels without colliding."""
    body = "    let x: Int = 0\n"
    for depth in range(1, 6):
        body += (
            "    " * depth
            + "if true then\n"
            + "    " * depth
            + f"    let x: Int = {depth}\n"
        )
    for depth in range(5, 0, -1):
        body += "    " * depth + "end if\n"
    body += "    return x"
    namespace: dict[str, Any] = {}
    exec(compile_to_python(_program(body)), namespace)
    assert namespace["main"]() == 0


# ---------------------------------------------------------------------------
# The JavaScript backend's side of the same rule.
#
# JS is block scoped, so nesting needed no help -- but it rejects two `const`
# declarations of one name in a single block, and a same-scope Geno rebind
# (`let x = 1` then `let x = 2`) emitted exactly that.  The program was a
# SyntaxError and did not run at all, where the interpreter and the Python
# backend both returned the rebound value.  A block that re-binds a name now
# introduces it with `let` and makes the later occurrences assignments, which
# keeps the rebind observable to a closure made in between.
# ---------------------------------------------------------------------------

REBIND_CASES = [
    pytest.param(
        "    let x: Int = 5\n    let x: Int = 10\n    return x", 10, id="let_twice"
    ),
    pytest.param(
        "    let x: Int = 1\n    let x: Int = 2\n    let x: Int = 3\n    return x",
        3,
        id="let_three_times",
    ),
    pytest.param(
        "    var x: Int = 5\n    var x: Int = 10\n    return x", 10, id="var_twice"
    ),
    pytest.param(
        "    let y: Int = 0\n    if true then\n        let x: Int = 1\n        let x: Int = 2\n        return x\n    end if\n    return y",
        2,
        id="rebind_inside_a_block",
    ),
    pytest.param(
        "    let x: Int = 5\n    let y: Int = 10\n    return x + y",
        15,
        id="no_rebind_is_untouched",
    ),
]


def _run_node(source: str) -> str:
    from geno.js_compiler import compile_to_js

    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".mjs", delete=False, encoding="utf-8", newline="\n"
    ) as handle:
        code = compile_to_js(source)
        assert isinstance(code, str)
        handle.write(code)
        path = handle.name
    try:
        completed = subprocess.run(
            ["node", path], capture_output=True, text=True, timeout=60, check=False
        )
        assert completed.stderr == "", completed.stderr[-400:]
        # `_program` always declares `main() -> Int`, whose result is the exit
        # status from 0.5 on and is no longer printed (spec 4.1.1). Every value
        # in the case tables below is well inside 0-255.
        return str(completed.returncode)
    finally:
        Path(path).unlink(missing_ok=True)


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js not available")
@pytest.mark.parametrize(("body", "expected"), REBIND_CASES)
def test_js_backend_runs_a_same_scope_rebind(body: str, expected: int) -> None:
    """This emitted two `const` declarations and would not parse."""
    assert _run_node(_program(body)) == str(expected)


@pytest.mark.parametrize(("body", "expected"), REBIND_CASES)
def test_compiled_python_agrees_on_a_same_scope_rebind(
    body: str, expected: int
) -> None:
    namespace: dict[str, Any] = {}
    exec(compile_to_python(_program(body)), namespace)
    assert namespace["main"]() == expected


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js not available")
def test_a_closure_made_between_two_bindings_sees_the_rebind() -> None:
    """Why the rebind is an assignment rather than a second binding.

    Renaming instead would give the closure the *old* value on JS while the
    interpreter and Python gave it the new one -- trading one divergence for
    another.
    """
    source = """func main() -> Int
    let x: Int = 1
    let f = fn() -> x
    let x: Int = 2
    return f()
end func
"""
    namespace: dict[str, Any] = {}
    exec(compile_to_python(source), namespace)
    assert namespace["main"]() == 2
    assert _run_node(source) == "2"


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js not available")
def test_a_binding_may_rebind_a_parameter() -> None:
    """A `let` re-binding a parameter agrees across the backends.

    This one was never broken: the JS function body is wrapped in `try {`,
    so the emitted `const p` sat in a nested block and legally shadowed the
    parameter.  It now compiles to an assignment instead, which is what the
    interpreter and the Python backend do -- so a closure over the parameter
    made beforehand observes the new value on every backend rather than only
    on two of them.
    """
    source = """func main() -> Int
    example () -> 9
    return helper(1)
end func

func helper(p: Int) -> Int
    example (1) -> 9
    let p: Int = 9
    return p
end func
"""
    namespace: dict[str, Any] = {}
    exec(compile_to_python(source), namespace)
    assert namespace["main"]() == 9
    assert _run_node(source) == "9"


def test_only_a_rebound_name_loses_const() -> None:
    """`const` must survive for every name the block does not re-bind."""
    from geno.js_compiler import compile_to_js

    js = compile_to_js(
        _program(
            "    let a: Int = 1\n    let b: Int = 2\n    let b: Int = 3\n    return a + b"
        )
    )
    body = js[js.index("function main") :]
    body = body[: body.index("catch")]
    assert "const a = " in body, body
    assert "let b = " in body, body
    assert "const b = " not in body, body


@pytest.mark.parametrize("keyword", ["let", "var"])
@pytest.mark.parametrize("initializer", ["x + 1", "x"])
def test_shadow_initializer_reads_the_enclosing_binding(
    keyword: str, initializer: str
) -> None:
    source = _program(
        "    let x: Int = 5\n"
        "    if true then\n"
        f"        {keyword} x: Int = {initializer}\n"
        "        return x\n"
        "    end if\n"
        "    return 0"
    )
    namespace: dict[str, Any] = {}
    exec(compile_to_python(source), namespace)
    program = Parser(Lexer(source).tokenize()).parse_program()
    assert namespace["main"]() == Interpreter().run(program)
    if shutil.which("node") is not None:
        assert _run_node(source) == str(namespace["main"]())


REVIEW_SCOPE_CASES = [
    pytest.param(
        "    var x: Int = 5\n"
        "    if true then\n"
        "        var x: Int = 10\n"
        "        x = 11\n"
        "        return x\n"
        "    end if\n"
        "    return 0",
        11,
        id="assignment_resolves_shadow",
    ),
    pytest.param(
        "    var x: Int = 5\n"
        "    if true then\n"
        "        var x: Int = 10\n"
        "        x = x + 1\n"
        "    end if\n"
        "    return x",
        5,
        id="arithmetic_assignment_preserves_outer",
    ),
    pytest.param(
        "    let x: Int = 5\n"
        "    let x__geno_shadow1: Int = 88\n"
        "    let _temp_1: Int = 99\n"
        "    if true then\n"
        "        let x: Int = 10\n"
        "    end if\n"
        "    return x__geno_shadow1 + _temp_1",
        187,
        id="generated_names_cannot_capture_user_bindings",
    ),
    pytest.param(
        "    let x: Int = 5\n"
        "    if true then\n"
        "        let x: Int = 10\n"
        "        let f = fn() do\n"
        "            let x: Int = 20\n"
        "            return x\n"
        "        end fn\n"
        "        return f()\n"
        "    end if\n"
        "    return 0",
        20,
        id="lambda_local_masks_enclosing_override",
    ),
    pytest.param(
        "    for i: Int in [1] do\n"
        "        let i: Int = 3\n"
        "        return i\n"
        "    end for\n"
        "    return 0",
        3,
        id="rebind_iteration_variable",
    ),
    pytest.param(
        "    let (x, y): (Int, Int) = (5, 7)\n"
        "    if true then\n"
        "        let x: Int = 10\n"
        "    end if\n"
        "    return x + y",
        12,
        id="destructuring_registers_outer_bindings",
    ),
    pytest.param(
        "    let x: Int = 5\n"
        "    if true then\n"
        "        let x: Int = 10\n"
        "        match Some(20) with\n"
        "            | Some(x) when x == 20 -> return x\n"
        "            | _ -> return 0\n"
        "        end match\n"
        "    end if\n"
        "    return 1",
        20,
        id="match_guard_resolves_pattern_binding",
    ),
    pytest.param(
        "    let x: Int = 5\n"
        "    if true then\n"
        "        let x: Int = 10\n"
        "        return match Some(20) with\n"
        "            | Some(x) when x == 20 -> x\n"
        "            | _ -> 0\n"
        "        end match\n"
        "    end if\n"
        "    return 1",
        20,
        id="inline_match_masks_enclosing_override",
    ),
    pytest.param(
        "    let x: Int = 5\n"
        "    match Some(20) with\n"
        "        | Some(x) -> let y: Int = x\n"
        "        | _ -> let y: Int = 0\n"
        "    end match\n"
        "    return x",
        5,
        id="pattern_binding_preserves_outer",
    ),
    pytest.param(
        "    let x: Int = 5\n"
        "    for x: Int in [1, 2] do\n"
        "        let y: Int = x\n"
        "    end for\n"
        "    return x",
        5,
        id="iteration_binding_preserves_outer",
    ),
    pytest.param(
        "    let x: Int = 5\n"
        "    let f = fn() do\n"
        "        if true then\n"
        "            let x: Int = 20\n"
        "        end if\n"
        "        return x\n"
        "    end fn\n"
        "    return f()",
        5,
        id="lambda_block_shadow_preserves_captured_binding",
    ),
    pytest.param(
        "    let x: Int = 1\n"
        "    let f = fn() -> x\n"
        "    let (x, y): (Int, Int) = (3, 2)\n"
        "    return f() + y",
        5,
        id="tuple_rebinding_keeps_closure_live",
    ),
    pytest.param(
        "    let (x, y): (Int, Int) = (1, 2)\n    let x: Int = 3\n    return x + y",
        5,
        id="let_rebinds_destructured_name",
    ),
    pytest.param(
        "    match Some(1) with\n"
        "        | Some(x) ->\n"
        "            let x: Int = 2\n"
        "            return x\n"
        "        | _ -> return 0\n"
        "    end match",
        2,
        id="rebind_pattern_variable",
    ),
    pytest.param(
        "    match Some(1) with\n"
        "        | Some(x) when x == 1 ->\n"
        "            let f = fn() -> x\n"
        "            let x: Int = 2\n"
        "            return f()\n"
        "        | _ -> return 0\n"
        "    end match",
        2,
        id="rebind_guarded_pattern_variable_keeps_closure_live",
    ),
    pytest.param(
        "    let x: List[Int] = [5]\n"
        "    for x: Int in x do\n"
        "        return x\n"
        "    end for\n"
        "    return 0",
        5,
        id="iteration_initializer_reads_outer_binding",
    ),
    pytest.param(
        "    let x: Int = 5\n"
        "    if true then\n"
        "        let x: Int = 10\n"
        "        let xs = [x for x: Int in [1, 2]]\n"
        "        let ys = [x for x: Int in [1, 2] if x > 1]\n"
        "        let f = fn(x: Int) -> x\n"
        "        return xs[0] + ys[0] + f(3)\n"
        "    end if\n"
        "    return 0",
        6,
        id="lambda_and_comprehension_parameters_mask_shadow",
    ),
    # A lambda that compiles to a `def` ahead of the statement still reads the
    # names its match arm, `if let` or comprehension binds.
    pytest.param(
        "    let v: Int = 100\n"
        "    let f = match Some(3) with\n"
        "        | Some(v) -> fn() do return v + 1 end fn\n"
        "        | None -> fn() do return 0 end fn\n"
        "    end match\n"
        "    return f()",
        4,
        id="block_lambda_reads_match_arm_binding",
    ),
    pytest.param(
        "    let f = match Some((2, 3)) with\n"
        "        | Some((a, b)) when list_any([1], fn(i) do return i + a > 5 end fn) -> fn() -> 0\n"
        "        | Some((a, b)) -> match Some(4) with\n"
        "            | Some(c) -> fn() do return a * 100 + b * 10 + c end fn\n"
        "            | None -> fn() do return a end fn\n"
        "        end match\n"
        "        | None -> fn() -> 1\n"
        "    end match\n"
        "    return f()",
        234,
        id="block_lambda_reads_nested_and_guarded_arm_bindings",
    ),
    pytest.param(
        "    var total: Int = 0\n"
        '    let m: Map[String, Int] = {"a": 1, "b": 2}\n'
        '    for k in ["a", "b", "c"] do\n'
        "        let r = if let Some(v) = map_get(m, k) then list_map([10, 20], fn(y) -> length(k) + y + v) else [] end if\n"
        "        for x in r do\n"
        "            total = total + x\n"
        "        end for\n"
        "    end for\n"
        "    return total",
        70,
        id="loop_capturing_lambda_reads_if_let_binding",
    ),
    pytest.param(
        "    let fs = [fn(x: Int) do let z: Int = x + a * b return z end fn for (a, b) in [(1, 2), (3, 4)]]\n"
        "    return fs[0](1) * 10 + fs[1](1)",
        43,
        id="block_lambda_reads_tuple_comprehension_bindings",
    ),
    # CPython 3.12+ gave the comprehension's variable to the sibling arm.
    pytest.param(
        "    let total: Int = 1\n"
        "    let z = match Some(4) with\n"
        "        | Some(n) -> [total + n]\n"
        "        | None -> [total * 10 for total in [5]]\n"
        "    end match\n"
        "    return z[0]",
        5,
        id="comprehension_variable_does_not_hide_outer_binding",
    ),
    # A closure keeps the binding its names had when it was created.
    pytest.param(
        "    let d: Int = 1\n"
        "    if true then\n"
        "        let w = fn() -> d\n"
        "        let before = w()\n"
        "        let d: Int = 20\n"
        "        return before * 100 + w() * 10 + d\n"
        "    end if\n"
        "    return 0",
        130,
        id="closure_keeps_outer_binding_shadowed_later",
    ),
    pytest.param(
        "    var c: Int = 0\n"
        "    if true then\n"
        "        var kept: Int = 1\n"
        "        let add = fn() do\n"
        "            c = c + kept\n"
        "            return c\n"
        "        end fn\n"
        "        var (c, d): (Int, Int) = (50, 7)\n"
        "        let kept: Int = 5\n"
        "        let sum: Int = add() + add() + c + d + kept\n"
        "        var c: Int = 100\n"
        "        return sum + add() + c\n"
        "    end if\n"
        "    return c",
        192,
        id="closure_writes_outer_binding_shadowed_later",
    ),
    pytest.param(
        "    var sum: Int = 0\n"
        "    for q in [1, 2] do\n"
        "        if true then\n"
        "            let f = fn() -> q\n"
        "            let q: Int = q * 30\n"
        "            let g = fn() -> f() + q\n"
        "            let q: Int = q + 10\n"
        "            sum = sum + g()\n"
        "        end if\n"
        "    end for\n"
        "    return sum",
        113,
        id="closures_of_a_block_keep_their_own_bindings",
    ),
    # Each name of a destructuring may shadow a binding a closure keeps.
    pytest.param(
        "    let a: Int = 1\n"
        "    let b: Int = 2\n"
        "    let c: Int = 3\n"
        "    if a == 1 then\n"
        "        let f = fn() -> a + b + c\n"
        "        let (a, b, c): (Int, Int, Int) = (40, 50, 60)\n"
        "        let sum: Int = a + b + c\n"
        "        return sum + f()\n"
        "    end if\n"
        "    return 0",
        156,
        id="destructuring_shadows_several_captured_bindings",
    ),
    # Blocks side by side bind different variables. Compiled Python has one
    # scope for them, so a closure read the last binding of the name.
    pytest.param(
        "    var fs: List[() -> Int] = []\n"
        "    match Some(1) with\n"
        "        | Some(n) -> fs = append(fs, fn() -> n)\n"
        "        | None -> return 0\n"
        "    end match\n"
        "    if fs[0]() == 1 then\n"
        "        let n: Int = 2\n"
        "        fs = append(fs, fn() -> n)\n"
        "    else\n"
        '        let n: String = "no"\n'
        "    end if\n"
        "    let n: Int = 3\n"
        "    return fs[0]() * 100 + fs[1]() * 10 + n",
        123,
        id="closures_of_sibling_blocks_keep_their_own_bindings",
    ),
    pytest.param(
        "    var adders: List[() -> Int with mutation] = []\n"
        "    if true then\n"
        "        var kept: Int = 1\n"
        "        adders = append(adders, fn() do\n"
        "            kept = kept + 1\n"
        "            return kept\n"
        "        end fn)\n"
        "    end if\n"
        "    var kept: Int = 5\n"
        "    adders = append(adders, fn() do\n"
        "        kept = kept + 1\n"
        "        return kept\n"
        "    end fn)\n"
        "    let sum: Int = adders[0]() + adders[0]() * 10 + adders[1]() * 30\n"
        "    return sum + kept",
        218,
        id="closure_writes_the_binding_of_its_own_block",
    ),
]


@pytest.mark.parametrize(("body", "expected"), REVIEW_SCOPE_CASES)
def test_review_scope_regressions_agree_with_interpreter(
    body: str, expected: int
) -> None:
    source = _program(body)
    namespace: dict[str, Any] = {}
    exec(compile_to_python(source), namespace)
    program = Parser(Lexer(source).tokenize()).parse_program()
    assert namespace["main"]() == Interpreter().run(program) == expected


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js not available")
@pytest.mark.parametrize(("body", "expected"), REVIEW_SCOPE_CASES)
def test_review_scope_regressions_agree_with_javascript(
    body: str, expected: int
) -> None:
    assert _run_node(_program(body)) == str(expected)


def test_destructuring_rebinds_the_current_python_shadow() -> None:
    source = _program(
        "    let x: Int = 5\n"
        "    if true then\n"
        "        let x: Int = 10\n"
        "        let (x, y): (Int, Int) = (20, 1)\n"
        "        return x\n"
        "    end if\n"
        "    return 0"
    )
    namespace: dict[str, Any] = {}
    exec(compile_to_python(source), namespace)
    program = Parser(Lexer(source).tokenize()).parse_program()
    assert namespace["main"]() == Interpreter().run(program) == 20
    if shutil.which("node") is not None:
        assert _run_node(source) == "20"
