"""A name in a multi-module project means one definition on every backend.

Modules can reuse each other's private and exported names, rename imports and
re-export them (spec 6.10); compiled code must bind what the checker resolved.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from geno._module_names import resolve_module_names
from geno.parser import parse
from geno.stdlib_scope import STDLIB_DIR
from geno.tests.test_backend_parity import HAS_NODE
from geno.tests.test_trait_dispatch import _outputs


def _func(name: str, result: str, params: str = "", export: bool = True) -> str:
    prefix = "export " if export else ""
    return (
        f'{prefix}@untested("t")\nfunc {name}({params}) -> Int\n'
        f"    return {result}\nend func\n"
    )


def _main(*values: str, imports: str = "", definitions: str = "") -> str:
    prints = "".join(f"    print({value})\n" for value in values)
    return f"{imports}\n{definitions}\nfunc main() -> Unit\n{prints}end func\n"


def _triple(name: str, factor: str, type_: str = "T") -> str:
    return (
        f'export @untested("t")\nfunc {name}[T: Num](x: T) -> T\n'
        f"    return {factor}\nend func\n"
    )


_SHOW = (
    'export @untested("t")\nfunc show[T](x: T) -> String\n'
    '    return f"{x}" + to_string([x])\nend func\n'
)

PROJECTS = [
    pytest.param(
        {
            "A": _func("helper", "x + 100", "x: Int", export=False)
            + _func("a", "helper(x)", "x: Int"),
            "B": _func("helper", "x + 1", "x: Int"),
            "Main": _main("helper(1)", "a(1)", imports="import A\nimport B\n"),
        },
        "2\n101\n",
        id="a_private_function_does_not_hide_an_exported_one",
    ),
    pytest.param(
        {
            "A": _func("max", "77", "x: Int, y: Int", export=False)
            + _func("a", "max(1, 2)"),
            "Main": _main("max(1, 2)", "a()", imports="import A\n"),
        },
        "2\n77\n",
        id="a_private_function_does_not_hide_a_builtin",
    ),
    pytest.param(
        {
            "A": _func("calc", "n + 6", "n: Int"),
            "B": "export import A (calc as run)\n"
            + _func("run", "n + 200", "n: Int", export=False)
            + _func("other", "run(n: 1)"),
            "Main": _main("run(1)", "B.run(n: 1)", "other()", imports="import B\n"),
        },
        "7\n7\n201\n",
        id="a_private_function_does_not_replace_a_re_export",
    ),
    pytest.param(
        {
            "A": "export type T2 = Blue | Red\n",
            "B": "type T1 = Red(x: Int) | Blue\n"
            'export @untested("t")\nfunc b() -> String\n'
            "    return to_string(Red(4))\nend func\n",
            "Main": _main("Red", "b()", imports="import A\nimport B\n"),
        },
        "Red\nRed(x: 4)\n",
        id="a_private_constructor_does_not_hide_an_exported_one",
    ),
    pytest.param(
        {
            "A": "export type T = Red | Blue\n",
            "Main": _main(
                "Crimson",
                "Red(1)",
                imports="import A (Red as Crimson)\n",
                definitions="type C = Red(x: Int)\n",
            ),
        },
        "Red\nRed(x: 1)\n",
        id="an_aliased_constructor_beside_a_local_one",
    ),
    pytest.param(
        {
            "B": _func("f", "a * 10 + b", "a: Int, b: Int"),
            "C": _func("f", "b * 10 + a", "b: Int, a: Int"),
            "A": "import B as C\n" + _func("z", "C.f(b: 2, a: 1)"),
            "Main": _main("C.f(a: 1, b: 2)", "z()", imports="import A\nimport C\n"),
        },
        "21\n12\n",
        id="an_import_alias_belongs_to_its_module",
    ),
    pytest.param(
        {
            "A": _triple("dbl", "x + x"),
            "B": _triple("dbl", "x + x + x"),
            "F": "export import A (dbl as p)\nexport import B (dbl as q)\n",
            "Main": _main(
                "dbl(1.0)",
                "d(1.0)",
                "p(1.0)",
                "F.q(1.0)",
                imports="import A (dbl)\nimport B (dbl as d)\nimport F\n",
            ),
        },
        "2.0\n3.0\n2.0\n3.0\n",
        id="float_copies_of_generic_functions_of_one_name",
    ),
    pytest.param(
        {
            "A": "export type Box[T] = Box(a: T)\n",
            "B": "export type Box[T] = Box(b: T)\n",
            "G": _SHOW,
            "Main": _main(
                "show(First(1.0))",
                "show(Second(1.0))",
                imports="import A (Box as First)\nimport B (Box as Second)\nimport G\n",
            ),
        },
        "Box(a: 1.0)[Box(a: 1.0)]\nBox(b: 1.0)[Box(b: 1.0)]\n",
        id="a_generic_function_over_types_of_one_name",
    ),
    pytest.param(
        {
            "Core": "export type Pt = Pt(x: Int)\n" + _func("one", "1"),
            "Api": "export import Core\n"
            'export @untested("t")\nfunc mk(n: Int) -> Pt\n'
            "    return Pt(n)\nend func\n",
            "Main": _main("Pt(1) == mk(one())", imports="import Core\nimport Api\n"),
        },
        "true\n",
        id="one_definition_reached_by_two_paths",
    ),
    pytest.param(
        {
            "A": "export type P = P(x: Float, y: Int)\n"
            'export @untested("t")\nfunc mka() -> P\n    return P(1.0, 2)\nend func\n',
            "B": "export type P = P(z: (Int, Int))\n"
            'export @untested("t")\nfunc mkb() -> P\n    return P((1, 2))\nend func\n',
            "Main": _main(
                "mkb()",
                "mka()",
                "P(mka())",
                'f"{P(mka())}"',
                "json_to_string(P(mka()))",
                imports="import A (mka, P as Pa)\nimport B (mkb)\n",
                definitions="type P = P(p: Pa)\n",
            ),
        },
        "P(z: (1, 2))\nP(x: 1.0, y: 2)\nP(p: P(x: 1.0, y: 2))\n"
        "P(p: P(x: 1.0, y: 2))\n"
        '{"_tag":"P","p":{"_tag":"P","x":1.0,"y":2}}\n',
        id="types_of_one_name_show_their_own_fields",
    ),
    pytest.param(
        {
            "A": _func("lim", "3"),
            "Main": _main(
                "lim", "A.lim()", imports="import A\n", definitions="let lim = 4\n"
            ),
        },
        "4\n3\n",
        id="a_module_constant_hides_an_import",
    ),
    pytest.param(
        {
            "A": 'export @untested("t")\nfunc show(x: Int) -> String\n'
            '    return "a" + to_string(x)\nend func\n',
            "Main": _main(
                "A.show(x: 1)",
                "show(x: 2, self: K(1))",
                imports="import A\n",
                definitions="""trait Show
    func show(self: Self, x: Int) -> String
end trait
type K = K(n: Int)
impl Show for K
    func show(self: K, x: Int) -> String
        example K(1), 2 -> "k2"
        return "k" + to_string(x)
    end func
end impl
""",
            ),
        },
        "a1\nk2\n",
        id="a_trait_method_beside_an_imported_function",
    ),
]


@pytest.mark.parametrize(("project", "expected"), PROJECTS)
def test_every_backend_runs_the_definition_the_checker_resolved(
    project: dict[str, str], expected: str
) -> None:
    outputs = _outputs(project)
    assert outputs == dict.fromkeys(outputs, expected)


def test_a_name_follows_the_exports_and_imports_in_source_order() -> None:
    modules = {
        "A": "type Hid = Hid(n: Int)\nexport type T = Red | Blue\n"
        + _func("f", "1")
        + _func("private", "2", export=False),
        "B": "export import A (f as g, T, Red as Crimson)\n"
        + _func("g", "3", export=False),
        "C": "export import A\nexport import B\n",
        "Main": "import A\nimport C (g as f)\nimport B as Q\nimport C (Blue)\n",
    }
    names = resolve_module_names(
        (name, parse(source)) for name, source in modules.items()
    )

    def spelled(symbols) -> dict[str, str]:
        return {name: f"{s.module}.{s.name}" for name, s in symbols.items()}

    assert spelled(names["A"].exports) == {"Red": "A.Red", "Blue": "A.Blue", "f": "A.f"}
    assert spelled(names["B"].exports) == {
        "g": "A.f",
        "Red": "A.Red",
        "Blue": "A.Blue",
        "Crimson": "A.Red",
    }
    assert names["B"].own == ["g"]
    assert names["B"].imports.keys() == {"Red", "Blue", "Crimson"}
    assert spelled(names["C"].exports) == {
        **spelled(names["A"].exports),
        **spelled(names["B"].exports),
    }
    # `f` is A.f by both paths, so it is not ambiguous.
    assert spelled(names["Main"].imports) == spelled(names["A"].exports)
    assert names["Main"].namespaces == {"A": "A", "Q": "B"}


def test_a_facade_of_a_standard_module_leaves_builtins_alone() -> None:
    filename = str(STDLIB_DIR / "List.geno")
    source = _func("length", "1") + _func("other", "2")
    names = resolve_module_names(
        [
            ("List", parse(source, filename=filename)),
            ("F", parse("export import List\n")),
            ("Main", parse("import F\n")),
            ("Named", parse("import F (length)\n")),
        ]
    )
    assert names["F"].exports.keys() == {"length", "other"}
    assert names["Main"].imports.keys() == {"other"}
    assert names["Named"].imports.keys() == {"length"}


@pytest.mark.skipif(not HAS_NODE, reason="node is not installed")
def test_a_multi_module_es_module_runs_and_exports(tmp_path: Path) -> None:
    (tmp_path / "Utils.geno").write_text(
        _func("twice", "x * 2", "x: Int") + _func("unused", "0", export=False)
    )
    (tmp_path / "Main.geno").write_text(
        "import Utils\nexport import Utils (twice as double)\n"
        "type Point = Point(x: Int)\n"
        + _func("max", "twice(4)", export=False)
        + "func main() -> Unit\n    print(max())\nend func\n"
    )
    target = tmp_path / "app.mjs"
    subprocess.run(
        [
            sys.executable,
            *("-m", "geno", "compile", str(tmp_path / "Main.geno")),
            *("--target", "js", "--esm", "-o", str(target)),
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )
    (tmp_path / "use.mjs").write_text(
        'import * as app from "./app.mjs";\n'
        "console.log(Object.keys(app).join(), app.double(3), app.Point(1).x);\n"
    )

    def node(*args: str) -> str:
        run = subprocess.run(
            ["node", *args], cwd=tmp_path, capture_output=True, text=True, timeout=60
        )
        assert run.returncode == 0, run.stderr
        return run.stdout

    assert node("app.mjs", "--cap", "print") == "8\n"
    # As in a single-file build, the entry module's own definitions, under the
    # names its declaration file gives them, and what it re-exports.
    assert node("use.mjs") == "Point,double,main,max_g 6 1\n"
    declared = (tmp_path / "app.mjs.d.ts").read_text()
    assert "export declare function max_g(): number;" in declared
