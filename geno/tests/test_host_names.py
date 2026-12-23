"""Geno names that collide with host or runtime names (proposal 0011)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from geno.capabilities import ISOLATED_HOST_PRIVATE_NAMES
from geno.compiler import CompileError, compile_to_python
from geno.js_compiler import JSCompileError, compile_to_html, compile_to_js
from geno.tests.test_backend_parity import (
    HAS_NODE,
    _assert_expected_backend_outputs,
    _compiled_js_output,
    _compiled_js_project_output,
    _compiled_python_output,
    _compiled_python_project_output,
    _interpreter_output,
    _interpreter_project_output,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _assert_parity(source: str, expected: str) -> None:
    _assert_expected_backend_outputs(
        label="host names",
        context=source,
        expected=expected,
        interp_out=_interpreter_output(source),
        py_out=_compiled_python_output(source),
        js_out=_compiled_js_output(source) if HAS_NODE else expected,
    )


HOST_NAMED_PROGRAM = """type Token = T(text: String) | Exception(code: Int)

type Shape = Error(msg: String) | Object(n: Int) | Promise | Union | Constructor

func len(xs: List[Int]) -> Int
    example [1] -> 1
    return length(xs)
end func

func sum(xs: List[Int]) -> Int
    example [1, 2] -> 3
    var total = 0
    for x in xs do
        total = total + x
    end for
    return total
end func

func describe(t: Token) -> String
    example T("a") -> "text a"
    match t with
        | T(text) -> return "text " + text
        | Exception(code) -> return f"error {code}"
    end match
end func

func show(s: Shape) -> String
    example Promise -> "promise"
    match s with
        | Error(msg) -> return "error " + msg
        | Object(n) -> return f"object {n}"
        | Promise -> return "promise"
        | Union -> return "union"
        | Constructor -> return "constructor"
    end match
end func

func main() -> Unit
    let id = 3
    let list = [1, 2]
    let str = "s"
    let object = 6
    let console = 1
    let require = 2
    print(len(list) + id + sum(list) + object + console + require)
    print(str)
    print([T("x"), Exception(7)])
    print(describe(Exception(7)))
    let shapes = [Error("x"), Object(2), Promise, Union, Constructor]
    print(shapes.map(show))
    print(shapes)
    print(Error("a") == Error("a"))
end func
"""

HOST_NAMED_OUTPUT = (
    "17\n"
    "s\n"
    '[T(text: "x"), Exception(code: 7)]\n'
    "error 7\n"
    '["error x", "object 2", "promise", "union", "constructor"]\n'
    '[Error(msg: "x"), Object(n: 2), Promise, Union, Constructor]\n'
    "true\n"
)


def test_host_names_are_ordinary_geno_names() -> None:
    _assert_parity(HOST_NAMED_PROGRAM, HOST_NAMED_OUTPUT)


def test_host_names_in_the_default_run_lane(tmp_path: Path) -> None:
    """`geno run` executes compiled Python in the process sandbox."""
    path = tmp_path / "names.geno"
    path.write_text(HOST_NAMED_PROGRAM, encoding="utf-8")
    completed = subprocess.run(
        [sys.executable, "-m", "geno", "run", str(path)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        cwd=_REPO_ROOT,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout == HOST_NAMED_OUTPUT


def test_parameters_fields_and_bindings_may_use_host_names() -> None:
    _assert_parity(
        """type Rec = Rec(id: Int, list: List[Int])

func make(list: Int, dict: Int, str: Int) -> Int
    example (1, 2, 3) -> 6
    return list + dict + str
end func

func main() -> Unit
    print(make(str: 3, list: 1, dict: 2))
    let r = Rec(id: 1, list: [2])
    print(r.list)
    print(r)
    let f = fn(len: Int) -> len + 1
    print(f(1))
    print([1, 2].map(fn(sum) -> sum * 2))
    print([fetch * 2 for fetch in [1, 2] if fetch > 1])
    let (min, max) = (1, 9)
    print(min + max)
    match [1, 2, 3] with
        | [id, ...list] -> print(id + length(list))
        | _ -> print(0)
    end match
end func
""",
        "6\n[2]\nRec(id: 1, list: [2])\n2\n[2, 4]\n[4]\n10\n3\n",
    )


def test_a_js_literal_name_is_an_ordinary_name() -> None:
    _assert_parity(
        """let null = 1

@untested("t")
func add_null(null: Int) -> Int
    let f = fn(null: Int) -> null + 1
    return f(null)
end func

func main() -> Unit
    print(null)
    print(add_null(2))
    match Some(4) with
        | Some(null) -> print(null)
        | None -> print(0)
    end match
end func
""",
        "1\n3\n4\n",
    )


@pytest.mark.skipif(not HAS_NODE, reason="Node.js not available")
@pytest.mark.parametrize(
    "definition", ["let exports = 3", "let __filename = 3", "let __dirname = 3"]
)
def test_a_node_global_name_leaves_the_runtime_intact(
    tmp_path: Path, definition: str
) -> None:
    """`exports` made Node load the file as an ES module, without `require`."""
    path = tmp_path / "data.txt"
    path.write_text("hi", encoding="utf-8")
    source = f"""{definition}
func main() -> Unit
    print(fs_read_text({json.dumps(str(path))}))
end func
"""
    assert _compiled_js_output(source, {"print", "fs"}) == 'Ok(value: "hi")\n'


@pytest.mark.skipif(not HAS_NODE, reason="Node.js not available")
def test_a_constructor_named_infinity_keeps_the_stack_trace() -> None:
    source = """type Bound = Infinity | At(n: Int)
func main() -> Unit
    print([Infinity, At(1)])
    print(1 / length([Infinity].filter(fn(b: Bound) -> b != Infinity)))
end func
"""
    with pytest.raises(RuntimeError, match=r"Stack trace[^$]*:4:\d+ in main"):
        _compiled_js_output(source)


_PAGE_HOST = """
const vm = require("vm");
const lines = [];
const page = vm.createContext({ console: { log: (line) => lines.push(line) } });
vm.runInContext(`for (const name of ["top", "location"]) {
    Object.defineProperty(globalThis, name, { value: 1, configurable: false });
}
globalThis.document = { addEventListener() {}, getElementById: () => ({ getContext: () => null, addEventListener() {} }) };`, page);
vm.runInContext(SCRIPT, page);
process.stdout.write(lines.join("\\n"));
"""


@pytest.mark.skipif(not HAS_NODE, reason="Node.js not available")
def test_a_page_may_define_names_the_browser_reserves() -> None:
    """A classic script cannot redeclare the page's own `top` or `location`."""
    html = compile_to_html(
        """let top = 5

@untested("t")
func location() -> Int
    return top + 1
end func

@untested("t")
func window() -> Int
    return 2
end func

func main() -> Unit
    print(location() * window())
    print(is_key_down("a"))
end func
"""
    )
    script = html.split("<script>", 1)[1].rsplit("</script>", 1)[0]
    completed = subprocess.run(
        ["node", "-"],
        input=_PAGE_HOST.replace("SCRIPT", json.dumps(script)),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert completed.stderr == ""
    assert completed.stdout == "12\nfalse"


def test_top_level_definitions_shadow_builtins_on_every_backend() -> None:
    """A program's own `max` does not replace the runtime's."""
    _assert_parity(
        """let min = 10

func max(a: Int, b: Int) -> Int
    example (1, 2) -> 100
    return 100
end func

func set() -> Int
    example () -> 1
    return 1
end func

func main() -> Unit
    print(max(1, 2) + min + set())
    print(set_size(set_from_list([1, 2, 2])))
    print([3, 1].sort())
end func
""",
        "111\n2\n[1, 3]\n",
    )


@pytest.mark.parametrize("prefix", ["", "async "], ids=["sync", "async"])
def test_a_standalone_program_may_use_the_names_of_host_modules(
    tmp_path: Path, prefix: str
) -> None:
    """The `__main__` guard needs these modules, and must not replace them."""
    names = ["asyncio", "os", "signal", "sys", "threading", "warnings"]
    functions = "".join(
        f"func {name}() -> Int\n    example () -> 1\n    return 1\nend func\n\n"
        for name in names
    )
    total = " + ".join(f"{name}()" for name in names)
    source = f"{functions}{prefix}func main() -> Unit\n    print({total})\nend func\n"
    program = tmp_path / "app.py"
    program.write_text(compile_to_python(source), encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(program), "--cap", "print"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert (result.stdout, result.stderr) == ("6\n", "")


def test_a_trait_method_may_use_a_host_name() -> None:
    _assert_parity(
        """trait Sized
    func len(self: Self) -> Int
end trait

type Bag = Bag(items: List[Int])

impl Sized for Bag
    func len(self: Bag) -> Int
        example Bag([1]) -> 1
        return length(self.items)
    end func
end impl

func main() -> Unit
    print(Bag([1, 2]).len())
    print(len(Bag([1])))
end func
""",
        "2\n1\n",
    )


def test_host_names_across_modules() -> None:
    modules = {
        "Lib": (
            "type Fault = Error(msg: String)\n"
            "func len(xs: List[Int]) -> Int\n"
            "    example [1] -> 1\n"
            "    return length(xs)\n"
            "end func\n"
        )
    }
    source = (
        "import Lib\n"
        "func main() -> Unit\n"
        "    print(len([1, 2]))\n"
        '    print(Error("x"))\n'
        "end func\n"
    )
    expected = '2\nError(msg: "x")\n'
    _assert_expected_backend_outputs(
        label="host names across modules",
        context=source,
        expected=expected,
        interp_out=_interpreter_project_output(source, modules),
        py_out=_compiled_python_project_output(source, modules),
        js_out=(_compiled_js_project_output(source, modules) if HAS_NODE else expected),
    )


def test_an_import_named_like_another_ones_host_name() -> None:
    """Bound only if the module spells it; spelling both is rejected."""
    modules = {
        "Lib": "export type Fault = Error(n: Int)\n"
        'export @untested("t")\n'
        "func fault(n: Int) -> Fault\n"
        "    return Error(n)\n"
        "end func\n",
        "Other": "export type Slip = Error_g(n: Int)\n",
    }
    source = (
        "import Lib\n"
        "import Other\n"
        "func main() -> Unit\n"
        "    match fault(3) with\n"
        "        | Error(n) -> print({})\n"
        "    end match\n"
        "end func\n"
    )
    assert _compiled_python_project_output(source.format("n"), modules) == "3\n"
    if HAS_NODE:
        assert _compiled_js_project_output(source.format("n"), modules) == "3\n"
        with pytest.raises(JSCompileError, match="'Error' and 'Error_g' would both"):
            _compiled_js_project_output(source.format("Error_g(n)"), modules)


@pytest.mark.parametrize(
    ("compile_fn", "error_type", "name"),
    [
        (compile_to_python, CompileError, "len"),
        (compile_to_js, JSCompileError, "fetch"),
    ],
)
def test_a_renamed_name_cannot_meet_its_spelling(compile_fn, error_type, name) -> None:
    source = (
        f"func {name}() -> Int\n"
        "    example () -> 1\n"
        "    return 1\n"
        "end func\n"
        "func main() -> Int\n"
        f"    let {name}_g = 2\n"
        f"    return {name}() + {name}_g\n"
        "end func\n"
    )
    message = f"'{name}' and '{name}_g' would both compile to '{name}_g'"
    with pytest.raises(error_type, match=message):
        compile_fn(source)


@pytest.mark.parametrize(
    ("compile_fn", "error_type"),
    [(compile_to_python, CompileError), (compile_to_js, JSCompileError)],
)
def test_runtime_internals_stay_unreachable(compile_fn, error_type) -> None:
    source = "func main() -> Int\n    return length(_GENO_CAPS)\nend func\n"
    with pytest.raises(error_type, match="reserved runtime name"):
        compile_fn(source, typecheck=False)


_ISOLATED_HOST_NAMES = sorted(ISOLATED_HOST_PRIVATE_NAMES)


@pytest.mark.parametrize("name", _ISOLATED_HOST_NAMES)
@pytest.mark.parametrize(
    ("compile_fn", "error_type"),
    [(compile_to_python, CompileError), (compile_to_js, JSCompileError)],
)
def test_isolated_host_channel_cannot_be_referenced(
    compile_fn, error_type, name: str
) -> None:
    """Proposal 0013: program code can never reach the worker's host table."""
    source = f"func main() -> Any\n    return {name}\nend func\n"
    with pytest.raises(error_type, match="reserved runtime name"):
        compile_fn(source, typecheck=False)


@pytest.mark.parametrize("name", _ISOLATED_HOST_NAMES)
@pytest.mark.parametrize(
    ("compile_fn", "error_type"),
    [(compile_to_python, CompileError), (compile_to_js, JSCompileError)],
)
def test_isolated_host_channel_cannot_be_defined(
    compile_fn, error_type, name: str
) -> None:
    """A program defining one of the names would shadow the trusted helper."""
    source = (
        f"func {name}() -> Int\n"
        "    example () -> 1\n"
        "    return 1\n"
        "end func\n"
        "func main() -> Int\n"
        "    return 1\n"
        "end func\n"
    )
    with pytest.raises(error_type, match="reserved runtime name"):
        compile_fn(source, typecheck=False)


# Each source binds the name locally without referencing it, so only the
# local-name reservation (not the direct-reference check) can reject it.
_LOCAL_BINDING_FORMS = {
    "function parameter": (
        "func f({name}: Int) -> Int\n"
        "    example 1 -> 2\n"
        "    return 2\n"
        "end func\n"
        "func main() -> Unit\n"
        "    print(f(1))\n"
        "end func\n"
    ),
    "lambda parameter": (
        "func main() -> Unit\n"
        "    let f = fn({name}: Int) -> 1\n"
        "    print(f(2))\n"
        "end func\n"
    ),
    "for-loop binding": (
        "func main() -> Unit\n"
        "    for {name} in [1] do\n"
        '        print("a")\n'
        "    end for\n"
        "end func\n"
    ),
    "pattern binding": (
        "func main() -> Unit\n"
        "    let x: Option[Int] = Some(7)\n"
        "    match x with\n"
        '        | Some({name}) -> print("c")\n'
        '        | None -> print("d")\n'
        "    end match\n"
        "end func\n"
    ),
    "local binding": (
        'func main() -> Unit\n    let {name} = 3\n    print("e")\nend func\n'
    ),
}


@pytest.mark.parametrize("form", sorted(_LOCAL_BINDING_FORMS))
@pytest.mark.parametrize("name", _ISOLATED_HOST_NAMES)
@pytest.mark.parametrize(
    ("compile_fn", "error_type"),
    [(compile_to_python, CompileError), (compile_to_js, JSCompileError)],
)
def test_isolated_host_channel_cannot_be_bound_locally(
    compile_fn, error_type, name: str, form: str
) -> None:
    """Every binding form is refused at compile time, before any worker launch.

    The isolated worker rejects all bindings of the host-channel names, so a
    compiler that accepted a local one would let `geno check` pass a program
    the default `geno run` lane then fails at run time.
    """
    source = _LOCAL_BINDING_FORMS[form].format(name=name)
    with pytest.raises(
        error_type,
        match=f"'{name}' is a reserved runtime name and cannot be used as a {form}",
    ):
        compile_fn(source, typecheck=False)


def test_isolated_host_channel_is_locally_reserved_on_both_backends() -> None:
    from geno.compiler import _PYTHON_LOCAL_RESERVED_NAMES
    from geno.js_compiler import _JS_LOCAL_RESERVED_NAMES

    assert ISOLATED_HOST_PRIVATE_NAMES <= _PYTHON_LOCAL_RESERVED_NAMES
    assert ISOLATED_HOST_PRIVATE_NAMES <= _JS_LOCAL_RESERVED_NAMES


def test_isolated_run_refuses_a_lambda_parameter_naming_the_host_channel(
    tmp_path: Path,
) -> None:
    """The refusal is the compile error, not the worker's run-time rejection."""
    source = tmp_path / "probe.geno"
    source.write_text(
        _LOCAL_BINDING_FORMS["lambda parameter"].format(name="_GENO_HOST"),
        encoding="utf-8",
    )

    result = subprocess.run(
        [sys.executable, "-m", "geno", "run", str(source)],
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == 1
    assert result.stdout == ""
    assert (
        "'_GENO_HOST' is a reserved runtime name and cannot be used as a "
        "lambda parameter name"
    ) in result.stderr
    assert "Access to compiler runtime internal" not in result.stderr


def test_isolated_host_channel_is_bound_by_the_python_prelude() -> None:
    """The reserved constant and the prelude's own bindings cannot drift."""
    from geno.compiler import RESERVED_PRELUDE_NAMES
    from geno.js_compiler import JS_RESERVED_PRELUDE_NAMES

    assert ISOLATED_HOST_PRIVATE_NAMES <= RESERVED_PRELUDE_NAMES
    assert ISOLATED_HOST_PRIVATE_NAMES <= JS_RESERVED_PRELUDE_NAMES


def test_isolated_run_rejects_a_program_naming_the_host_channel(
    tmp_path: Path,
) -> None:
    source = tmp_path / "probe.geno"
    source.write_text(
        "func _geno_host_module(name: String) -> String\n"
        '    example "a" -> "a"\n'
        "    return name\n"
        "end func\n"
        "func main() -> Unit\n"
        '    print(_geno_host_module("env"))\n'
        "end func\n",
        encoding="utf-8",
    )

    result = subprocess.run(
        [sys.executable, "-m", "geno", "run", "--no-check-examples", str(source)],
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == 1
    assert result.stdout == ""
    assert "reserved runtime name" in result.stderr


def test_no_runtime_name_looks_like_a_renamed_one() -> None:
    """A renamed user name must never land on a runtime binding."""
    from geno.builtin_registry import all_builtin_names
    from geno.compiler import (
        _PYTHON_LOCAL_RESERVED_NAMES,
        _PYTHON_PROJECT_RESERVED_NAMES,
        RESERVED_PRELUDE_NAMES,
    )
    from geno.js_compiler import _JS_LOCAL_RESERVED_NAMES, JS_RESERVED_PRELUDE_NAMES

    names = (
        set(all_builtin_names())
        | RESERVED_PRELUDE_NAMES
        | _PYTHON_PROJECT_RESERVED_NAMES
        | _PYTHON_LOCAL_RESERVED_NAMES
        | JS_RESERVED_PRELUDE_NAMES
        | _JS_LOCAL_RESERVED_NAMES
    )
    assert sorted(n for n in names if n.endswith(("_g", "_kw"))) == []


# Python keeps every `__x__` name for itself, and compiled Python's namespace
# relies on several: `let __builtins__ = 1` replaced the builtins of every
# later function, so the default `geno run` failed where `--unsafe` ran.
_PYTHON_DUNDER_NAMES = [
    "__builtins__",
    "__doc__",
    "__file__",
    "__import__",
    "__loader__",
    "__name__",
    "__package__",
    "__spec__",
    "__x__",
]

_TOP_LEVEL_BINDING_FORMS = {
    "module constant": (
        "let {name} = 1\nfunc main() -> Unit\n    print(1)\nend func\n"
    ),
    "function": (
        "func {name}() -> Int\n"
        "    example () -> 1\n"
        "    return 1\n"
        "end func\n"
        "func main() -> Unit\n"
        "    print(1)\n"
        "end func\n"
    ),
}
_PYTHON_DUNDER_BINDING_FORMS = {**_LOCAL_BINDING_FORMS, **_TOP_LEVEL_BINDING_FORMS}


@pytest.mark.parametrize("name", _PYTHON_DUNDER_NAMES)
@pytest.mark.parametrize("form", sorted(_PYTHON_DUNDER_BINDING_FORMS))
def test_python_dunder_names_cannot_be_bound(name: str, form: str) -> None:
    source = _PYTHON_DUNDER_BINDING_FORMS[form].format(name=name)
    with pytest.raises(
        CompileError,
        match=f"'{name}' is a reserved runtime name and cannot be used as a {form}",
    ):
        compile_to_python(source, typecheck=False)


@pytest.mark.parametrize("name", ["__x", "x__", "__", "____", "_____", "_x_"])
def test_names_that_are_not_python_dunders_stay_ordinary(name: str) -> None:
    source = f"func main() -> Unit\n    let {name} = 3\n    print({name})\nend func\n"
    assert _compiled_python_output(source) == "3\n"


def test_project_modules_cannot_bind_python_dunder_names(tmp_path: Path) -> None:
    from geno.compiler import Compiler
    from geno.dependency_graph import DependencyGraph
    from geno.project_graph import ProjectGraph

    (tmp_path / "geno.toml").write_text(
        'entrypoint = "Main"\nfiles = ["Main", "Lib"]\n', encoding="utf-8"
    )
    (tmp_path / "Main.geno").write_text(
        "import Lib\nfunc main() -> Unit\n    print(Lib.f(1))\nend func\n",
        encoding="utf-8",
    )
    (tmp_path / "Lib.geno").write_text(
        "let __builtins__ = 1\n"
        "export func f(x: Int) -> Int\n"
        "    example 1 -> 1\n"
        "    return length([x])\n"
        "end func\n",
        encoding="utf-8",
    )
    graph = DependencyGraph.resolve(ProjectGraph.discover(tmp_path))

    with pytest.raises(CompileError, match="'__builtins__' is a reserved runtime"):
        Compiler().compile_project(graph)


def test_default_run_and_check_refuse_a_program_binding_builtins(
    tmp_path: Path,
) -> None:
    """Refused before launch, so `geno check` and the default `geno run` agree."""
    source = tmp_path / "probe.geno"
    source.write_text(
        "let __builtins__ = 1\n"
        "func f(x: Int) -> Int\n"
        "    example 1 -> 1\n"
        "    return length([x])\n"
        "end func\n"
        "func main() -> Unit with io\n"
        '    print("ESCAPED")\n'
        "    print(f(1))\n"
        "end func\n",
        encoding="utf-8",
    )
    message = (
        "'__builtins__' is a reserved runtime name and cannot be used as a "
        "module constant name"
    )

    for command in ("run", "check"):
        result = subprocess.run(
            [sys.executable, "-m", "geno", command, str(source)],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert result.returncode == 1, (command, result.stdout, result.stderr)
        assert "ESCAPED" not in result.stdout
        assert message in result.stderr, (command, result.stderr)
        assert "TypeError" not in result.stderr
