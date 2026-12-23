"""What an import puts in scope: types, constructors, aliases and re-exports.

Every accepted program runs on each backend, and every rejected one goes through
both the project checker and the embedding API's module path.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from geno.dependency_graph import DependencyGraph
from geno.parser import parse
from geno.project_graph import ProjectGraph
from geno.tests.test_07_ergonomics import PROJECT_BACKENDS
from geno.typechecker import TypeChecker
from geno.types import TypeError as GenoTypeError

SHAPES = """export type Shape = Circle(r: Int) | Sq(s: Int)

export func mk(n: Int) -> Shape
    example 1 -> Circle(1)
    return Circle(n)
end func
"""
MID = """import Shapes

export func two(n: Int) -> Shape
    example 1 -> Circle(1)
    return mk(n)
end func
"""
COLORS = """export type Color = Red | Green

export func pick() -> Color
    example () -> Green
    return Green
end func
"""
CORE = "export type Pt = Pt(x: Int)\n\nexport type Meters = Int\n"
API = """import Core

export func mk(n: Int) -> Pt
    example 1 -> Pt(1)
    return Pt(n)
end func
"""
ITEM_ALIAS = "export type Item = Int\n"
TOKEN = """export type Token = Token | Other

export func size(t: Token) -> Int
    example Token -> 1
    return match t with | Token -> 1 | Other -> 2 end match
end func
"""


def _func(name: str, value: int, params: str = "") -> str:
    example = "1" if params else "()"
    return (
        f"export func {name}({params}) -> Int\n"
        f"    example {example} -> {value}\n    return {value}\nend func\n"
    )


def _main(imports: str, body: str, decls: str = "") -> str:
    lines = "".join(f"    {line}\n" for line in body.splitlines())
    return f"{imports}\n\n{decls}\nfunc main() -> Unit\n{lines}end func\n"


def _match(value: str) -> str:
    return (
        f"match {value} with\n"
        "    | Circle(r) -> print(r)\n"
        '    | Sq(_) -> print("sq")\n'
        "end match"
    )


BB_CC = {"Bb": _func("h", 3), "Cc": _func("h", 4)}
FACADE = {**BB_CC, "Fac": "export import Bb\nexport import Cc\n"}

ACCEPTED = {
    # A pattern names a constructor of the matched value's type, imported or not.
    "pattern-qualified-import": (
        {"Shapes": SHAPES},
        _main("import Shapes as S", _match("S.mk(3)")),
        "3",
    ),
    "pattern-selective-import": (
        {"Shapes": SHAPES},
        _main("import Shapes (mk)", _match("mk(3)")),
        "3",
    ),
    "pattern-indirect-import": (
        {"Shapes": SHAPES, "Mid": MID},
        _main("import Mid", _match("two(3)")),
        "3",
    ),
    "pattern-beside-local-constructor": (
        {"Shapes": SHAPES},
        _main(
            "import Shapes as S",
            _match("S.mk(3)"),
            "type Own = Circle(q: String) | Other\n",
        ),
        "3",
    ),
    "pattern-if-let": (
        {"Shapes": SHAPES},
        _main(
            "import Shapes as S",
            "if let Circle(r) = S.mk(3) then\n    print(r)\nend if",
        ),
        "3",
    ),
    "pattern-nested": (
        {"Shapes": SHAPES},
        _main(
            "import Shapes (mk)",
            "match (Some(mk(3)), 1) with\n"
            "    | (Some(Circle(r)), 1) -> print(r)\n"
            '    | _ -> print("other")\n'
            "end match",
        ),
        "3",
    ),
    "pattern-nullary": (
        {"Colors": COLORS},
        _main(
            "import Colors as C",
            "match C.pick() with\n"
            '    | Red -> print("red")\n'
            '    | Green -> print("green")\n'
            "end match",
        ),
        "green",
    ),
    "pattern-renamed-to-a-sibling": (
        {"Shapes": SHAPES},
        _main(
            "import Shapes (mk, Circle as Sq)",
            'match Sq(3) with\n    | Sq(r) -> print(r)\n    | _ -> print("other")\n'
            "end match",
        ),
        "3",
    ),
    # Before a `.` the name is the module, anywhere else the constructor.
    "constructor-named-like-its-module": (
        {"Token": TOKEN},
        _main(
            "import Token",
            'let t: Token = Token\nprint(f"{t}{size(Token)}{Token.size(Other)}")',
        ),
        "Token12",
    ),
    "constructor-named-like-another-module": (
        {"Token": TOKEN, "Aa": _func("h", 7)},
        _main(
            "import Token\nimport Aa as Other",
            'print(f"{Other}{Other.h()}{Token.size(Other)}")',
        ),
        "Other72",
    ),
    "local-constructor-named-like-an-imported-module": (
        {"Aa": _func("h", 7), "Bb": _func("h", 8)},
        _main(
            "import Aa\nimport Bb as Cc",
            'print(f"{Aa}{Aa.h()}{Cc.h()}{Cc(3) == Aa}")',
            "type T = Aa | Cc(x: Int)\n",
        ),
        "Aa78false",
    ),
    # A module's private imports stay private, so their names are free.
    "indirect-constructor-name-is-free": (
        {"Core": CORE, "Api": API},
        _main("import Api", "print(Pt(2).z + mk(1).x)", "type Mine = Pt(z: Int)\n"),
        "3",
    ),
    "indirect-alias-name-is-free": (
        {"Core": CORE, "Api": API},
        _main(
            "import Api",
            'let m = Meters("q")\nprint(m.z)',
            "type Meters = Meters(z: String)\n",
        ),
        "q",
    ),
    # The program's own type hides an imported alias or type of its name.
    "local-type-over-alias": (
        {"Aa": ITEM_ALIAS},
        _main(
            "import Aa",
            'let b = Box(Item("q"))\nprint(b.i.s)',
            "type Box = Box(i: Item)\ntype Item = Item(s: String)\n",
        ),
        "q",
    ),
    "module-type-over-its-imported-alias": (
        {
            "Aa": ITEM_ALIAS,
            "Mid": "import Aa\n\nexport type Item = Item(s: String)\n\n"
            "export func mk() -> Item\n"
            '    example () -> Item("q")\n    return Item("q")\nend func\n',
        },
        _main("import Mid", "print(mk().s)"),
        "q",
    ),
    "reexported-constructor-of-a-shadowed-type": (
        {
            "Aa": "export type Pt = Mk(b: Int)\n",
            "Bb": "export import Aa (Mk)\n\nexport type Pt = Nk(b: Int)\n",
        },
        _main("import Bb", "print(Mk(5).b * 10 + Nk(6).b)"),
        "56",
    ),
    "selected-constructor-of-a-shadowed-type": (
        {"Aa": "export type Pt = Mk(a: Int)\n"},
        _main(
            "import Aa (Mk)", "print(Mk(2).a * 10 + Nk(1).z)", "type Pt = Nk(z: Int)\n"
        ),
        "21",
    ),
    # A module's own definitions win over its re-exports, wherever they stand.
    "own-function-before-reexport": (
        {
            "Aa": _func("h", 1, "a: Int = 1"),
            "Bb": _func("h", 2, "a: Int") + "\nexport import Aa\n",
        },
        _main("import Bb", "print(h(1) * 10 + Bb.h(1))"),
        "22",
    ),
    "own-type-before-reexport": (
        {
            "Aa": CORE,
            "Bb": "export type Pt = Pt(z: String)\n\nexport import Aa\n",
        },
        _main("import Bb", 'print(Pt("a").z)'),
        "a",
    ),
    "constant-over-imported-generic-function": (
        {
            "Aa": "export func gid[T](x: T) -> T\n"
            "    example 1 -> 1\n    return x\nend func\n"
        },
        _main("import Aa", "print(gid)", "let gid: Int = 3\n"),
        "3",
    ),
    # Re-exports that do not clash, or that nothing uses.
    "facade-unused-clash": (FACADE, _main("import Fac", "print(1)"), "1"),
    "facade-own-definition": (
        {**FACADE, "Fac": FACADE["Fac"] + "\n" + _func("h", 8)},
        _main("import Fac", "print(h())"),
        "8",
    ),
    "facade-local-definition": (
        FACADE,
        _main("import Fac", "print(h())", _func("h", 9)),
        "9",
    ),
    "facade-one-function-twice": (
        {
            "Bb": BB_CC["Bb"],
            "Dd": "export import Bb\n",
            "Fac": "export import Bb\nexport import Dd\n",
        },
        _main("import Fac", "print(h())"),
        "3",
    ),
    "facade-renamed": (
        {**BB_CC, "Fac": "export import Bb\nexport import Cc (h as hh)\n"},
        _main("import Fac", "print(h() * 10 + hh())"),
        "34",
    ),
}


@pytest.mark.parametrize("backend", PROJECT_BACKENDS)
@pytest.mark.parametrize(
    ("modules", "main", "expected"), ACCEPTED.values(), ids=ACCEPTED
)
def test_import_scope_on_every_backend(backend, modules, main, expected) -> None:
    assert backend(main, modules).split() == [expected]


AMBIGUOUS = r"'h' is ambiguous: Fac re-exports it from Bb and Cc.*`import Bb \(h\)`"

REJECTED = {
    "indirect-constructor": (
        {"Core": CORE, "Api": API},
        _main("import Api", "print(Pt(1).x)"),
        "Unknown constructor: Pt. Did you forget to 'import Core'",
    ),
    "indirect-type": (
        {"Core": CORE, "Api": API},
        _main("import Api", "let p: Pt = mk(1)\nprint(p.x)"),
        "Unknown type: 'Pt'. Did you forget to 'import Core'",
    ),
    "indirect-alias": (
        {"Core": CORE, "Api": API},
        _main("import Api", "let m: Meters = 1\nprint(m)"),
        "Unknown type: 'Meters'. Did you forget to 'import Core'",
    ),
    "constructor-of-same-named-types": (
        {"Aa": CORE, "Bb": "export type Pt = Pt(y: Int)\n"},
        _main("import Aa\nimport Bb", "print(1)"),
        "Constructor 'Pt' is already defined by type 'Pt' of module 'Aa'",
    ),
    "constructors-under-one-alias": (
        {
            "Aa": "export type A1 = Mk(a: Int)\n",
            "Bb": "export type B1 = Mk(b: Int)\n",
        },
        _main("import Aa (Mk as Nk)\nimport Bb (Mk as Nk)", "print(1)"),
        "Constructor 'Nk' is already defined by type 'A1'",
    ),
    "constructor-alias-and-import": (
        {
            "Aa": "export type A1 = Mk(a: Int)\n",
            "Bb": "export type B1 = Nk(b: Int)\n",
        },
        _main("import Aa (Mk as Nk)\nimport Bb", "print(1)"),
        "Constructor 'Nk' is already defined by type 'A1'",
    ),
    "default-of-a-shadowed-import": (
        {"Aa": _func("h", 1, "a: Int = 1")},
        _main("import Aa", "print(h())", _func("h", 2, "a: Int")),
        "'h' expects 1 argument, but 0 were given",
    ),
    "facade-bare": (FACADE, _main("import Fac", "print(h())"), AMBIGUOUS),
    "facade-value": (
        FACADE,
        _main("import Fac", "let g = h\nprint(g())"),
        AMBIGUOUS,
    ),
    "facade-qualified": (FACADE, _main("import Fac", "print(Fac.h())"), AMBIGUOUS),
    "facade-selected": (FACADE, _main("import Fac (h)", "print(h())"), AMBIGUOUS),
    "facade-renamed": (
        {**BB_CC, "Fac": "export import Bb (h as k)\nexport import Cc (h as k)\n"},
        _main("import Fac", "print(k())"),
        r"'k' is ambiguous: Fac re-exports it from Bb and Cc.*`import Bb \(h as k\)`",
    ),
    "facade-naming-a-module-twice": (
        {**BB_CC, "Fac": "export import Bb\nexport import Cc\nexport import Bb\n"},
        _main("import Fac", "print(h())"),
        "Fac re-exports it from Bb and Cc[.]",
    ),
    "facade-of-a-facade": (
        {**FACADE, "Outer": "export import Fac\n"},
        _main("import Outer", "print(h())"),
        "Outer re-exports it from Bb and Cc",
    ),
}


@pytest.mark.parametrize("path", ["project", "embedding"])
@pytest.mark.parametrize(
    ("modules", "main", "message"), REJECTED.values(), ids=REJECTED
)
def test_import_scope_rejections(tmp_path: Path, path, modules, main, message) -> None:
    checker = TypeChecker()
    with pytest.raises(GenoTypeError, match=message):
        if path == "embedding":
            checker.check_program(
                parse(main), modules={name: parse(src) for name, src in modules.items()}
            )
            return
        names = ", ".join(f'"{name}"' for name in ["Main", *modules])
        (tmp_path / "geno.toml").write_text(
            f'entrypoint = "Main"\nfiles = [{names}]\n', encoding="utf-8"
        )
        for name, source in {**modules, "Main": main}.items():
            (tmp_path / f"{name}.geno").write_text(source, encoding="utf-8")
        checker.check_project_graph(
            DependencyGraph.resolve(ProjectGraph.discover(tmp_path))
        )


@pytest.mark.parametrize(
    "use",
    [
        "print(Math)",
        "let m = Math",
        "let m: Int = Math",
        "var n = 1\nn = Math",
        "return Math",
        'print(f"{Math}")',
        "let m = [Math]",
        "let m = [1, Math]",
        'let m = {"a": Math}',
        "let m = (1, Math)",
        "let m = Some(Math)",
        "let m = [Math for x in [1]]",
        "let m = fn (x: Int) -> Math",
        "print(Math == Math)",
        "Math |> print",
        "4.0 |> Math |> print",
        "match Math with\n    | m -> print(1)\nend match",
        "Math",
    ],
)
def test_a_module_is_not_a_value(use) -> None:
    checker = TypeChecker()
    math = "export type Unused = Unused(x: Int)\n" + _func("sqrt", 2)
    with pytest.raises(GenoTypeError) as error:
        checker.check_program(
            parse(_main("import Math", use)), modules={"Math": parse(math)}
        )
    assert error.value.message == (
        "'Math' is a module, not a value: name one of its functions, as in Math.sqrt"
    )


@pytest.mark.parametrize(
    ("module", "fix"),
    [
        (CORE, "use one of the names it exports"),
        (
            "export type Aa = Aa(x: Int)\n" + _func("h", 1),
            "name one of its functions, as in Aa.h, or call the constructor, "
            "as in Aa(...)",
        ),
        # `Aa.h` is ambiguous, so it is no way out.
        (
            FACADE["Fac"] + _func("k", 1),
            "name one of its functions, as in Aa.k",
        ),
    ],
)
def test_the_error_for_a_module_used_as_a_value_names_the_fix(module, fix) -> None:
    checker = TypeChecker()
    modules = {name: parse(source) for name, source in {**BB_CC, "Aa": module}.items()}
    with pytest.raises(GenoTypeError) as error:
        checker.check_program(parse(_main("import Aa", "print(Aa)")), modules=modules)
    assert error.value.message == f"'Aa' is a module, not a value: {fix}"
