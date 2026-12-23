"""Rename, find-references and go-to-definition resolve every name (editor)."""

from __future__ import annotations

import itertools
import re
from pathlib import Path

import pytest

types = pytest.importorskip("lsprotocol.types")
workspace = pytest.importorskip("pygls.workspace")

from pygls.exceptions import JsonRpcException  # noqa: E402

import geno  # noqa: E402
from geno.api import check_path  # noqa: E402
from geno.lsp_rename import RenameRefused, plan_rename  # noqa: E402
from geno.lsp_server import _load_project_symbols, create_server  # noqa: E402

PROGRAMS = Path(__file__).parents[2] / "conformance" / "v0.7" / "programs"
MARK = re.compile(r"«(\w+)»")


def _write(root: Path, files: dict[str, str], manifest: bool) -> None:
    for name, source in files.items():
        (root / f"{name}.geno").write_text(source, encoding="utf-8")
    if manifest:
        listed = ", ".join(f'"{name}"' for name in files)
        (root / "geno.toml").write_text(f'entrypoint = "Main"\nfiles = [{listed}]\n')


class _Project:
    """Files on disk, open in one editor."""

    def __init__(self, root: Path, files: dict[str, str], manifest: bool = False):
        self.root = root
        self.files = files
        _write(root, files, manifest)
        self.server = create_server(diag_debounce_sec=0)
        self.server.publish_diagnostics = lambda *_: None
        self.server.lsp._workspace = workspace.Workspace(
            None, sync_kind=types.TextDocumentSyncKind.Full
        )
        for name, source in files.items():
            self._ask(
                types.TEXT_DOCUMENT_DID_OPEN,
                types.DidOpenTextDocumentParams(
                    types.TextDocumentItem(self._uri(name), "geno", 1, source)
                ),
            )

    def _uri(self, name: str) -> str:
        return (self.root / f"{name}.geno").as_uri()

    def _ask(self, method: str, params):
        return self.server.lsp._get_handler(method)(params)

    def _at(self, name: str, offset: int) -> dict:
        before = self.files[name][:offset]
        return {
            "text_document": types.TextDocumentIdentifier(self._uri(name)),
            "position": types.Position(
                before.count("\n"), offset - before.rfind("\n") - 1
            ),
        }

    def _offset(self, source: str, position) -> int:
        lines = source.split("\n")
        return sum(len(line) + 1 for line in lines[: position.line]) + (
            position.character
        )

    def rename(self, name: str, offset: int, new_name: str) -> dict[str, str] | None:
        """Every file after the rename, or None when there is nothing to rename."""
        edit = self._ask(
            types.TEXT_DOCUMENT_RENAME,
            types.RenameParams(**self._at(name, offset), new_name=new_name),
        )
        if edit is None:
            return None
        names = {self._uri(name): name for name in self.files}
        renamed = dict(self.files)
        for uri, edits in edit.changes.items():
            source = self.files[names[uri]]
            spans = sorted(
                (
                    self._offset(source, e.range.start),
                    self._offset(source, e.range.end),
                    e.new_text,
                )
                for e in edits
            )
            assert all(a[1] <= b[0] and a != b for a, b in itertools.pairwise(spans))
            for start, end, text in reversed(spans):
                source = source[:start] + text + source[end:]
            renamed[names[uri]] = source
        return renamed

    def references(self, name: str, offset: int) -> set[tuple[str, int]]:
        names = {self._uri(name): name for name in self.files}
        return {
            (
                names[found.uri],
                self._offset(self.files[names[found.uri]], found.range.start),
            )
            for found in self._ask(
                types.TEXT_DOCUMENT_REFERENCES,
                types.ReferenceParams(
                    **self._at(name, offset),
                    context=types.ReferenceContext(include_declaration=True),
                ),
            )
        }

    def definition(self, name: str, offset: int) -> tuple[str, int]:
        found = self._ask(
            types.TEXT_DOCUMENT_DEFINITION,
            types.DefinitionParams(**self._at(name, offset)),
        )
        return next(
            (name, self._offset(source, found.range.start))
            for name, source in self.files.items()
            if self._uri(name) == found.uri
        )


def _unmark(source: str) -> tuple[str, list[int]]:
    """*source* without its marks, and where each marked name starts."""
    offsets = [m.start() - 2 * i for i, m in enumerate(MARK.finditer(source))]
    return MARK.sub(r"\1", source), offsets


# Each «name» is one symbol: the first is its definition, and a rename from any
# of them has to change all of them and nothing else.
ONE_SYMBOL = {
    "contracts": """
func inc(«n»: Int, m: Int) -> Int
    requires «n» > m
    ensures result > «n»
    example (1, 0) -> 2
    return «n» + 1
end func

func n() -> Int
    example () -> 3
    return inc(«n»: 2, m: 1)
end func
""",
    "function": """
func «inc»(n: Int) -> Int
    example 1 -> 2
    return n + 1
end func «inc»

func use(f: (Int) -> Int) -> Int
    example («inc») -> «inc»(1)
    let inc2 = 1 |> «inc»
    return f(«inc»(inc2).«inc»())
end func

func main() -> Unit
    let text = "inc"
    // inc
    print(f"inc {text} {«inc»(1)}")
end func
""",
    "parameter named in a pipeline stage": """
func scaled(x: Int, «factor»: Int) -> Int
    example (2, 3) -> 6
    return x * «factor»
end func

func f(factor: Int) -> Int
    example 2 -> 12
    return factor |> scaled(«factor»: 3) |> scaled(x: _, «factor»: factor)
end func
""",
    "constructor in example": """
type Shape = «Circle»(radius: Int) | Square(side: Int)

func area(shape: Shape) -> Int
    example «Circle»(2) -> 12
    return match shape with
        | «Circle»(radius) -> radius * radius * 3
        | Square(side) -> side * side
    end match
end func
""",
    "record type and its constructor": """
type «P» = «P»(x: Int)

func f(p: «P») -> Option[«P»]
    example «P»(x: 1) -> Some(«P»(2))
    let «P»(x) = p
    return Some(«P»(x + 1))
end func
""",
    "field": """
type P = P(«x»: Int, y: Int = 1)
type Q = Q(x: Int)

func f(p: P, q: Q, x: Int) -> Int
    example (P(«x»: 1), Q(x: 2), 3) -> 14
    let moved = p with («x»: p.«x» + 1)
    let P(«x»: seen, y: _) = moved
    let text = f"{p.«x»} {q.x} x"
    return moved.«x» + q.x + x + seen + [p].map(fn(each: P) -> each.«x»).sum() + 4
end func
""",
    "field of several variants": """
type S = A(«n»: Int) | B(«n»: Int, m: Int)

func f(s: S) -> Int
    example B(«n»: 2, m: 1) -> 2
    return s.«n»
end func
""",
    "trait, its method and a bound": """
trait «Named»
    func label(self: Self) -> String
end trait

type Dog = Dog(age: Int)

impl «Named» for Dog
    func label(self: Dog) -> String
        example Dog(1) -> "dog"
        return "dog"
    end func
end impl

func shown[T: «Named»](value: T) -> String
    example Dog(1) -> "dog"
    return value.label()
end func
""",
    "type parameter": """
func first[«T»: Ord](xs: List[«T»], other: «T») -> «T»
    example ([], 1) -> 1
    let found: «T» = xs.get(0).unwrap_or(other)
    return found
end func
""",
    "comprehension variable": """
func f(xs: List[Int], y: Int) -> List[Int]
    example ([1], 1) -> [2]
    let x = 5
    return [«each» + y for «each»: Int in xs if «each» > 0 and x > 0]
end func
""",
    "variable the comprehension hides": """
func f(xs: List[Int], «y»: Int) -> List[Int]
    example ([1], 1) -> [1]
    let ys = [y for y: Int in xs if y >= 1]
    return ys.take(«y»)
end func
""",
    "tuple loop variable": """
func f(pairs: List[(Int, Int)]) -> Int
    example [(1, 2)] -> 3
    var total = 0
    for («a», b) in pairs do
        total += «a» + b
    end for
    return total
end func
""",
    "variable of a compound assignment": """
func f(n: Int) -> Int
    example 1 -> 3
    var «total» = 0
    for i: Int in range(0, n + 1) do
        «total» += n
    end for
    return «total» + n
end func
""",
    "alternatives of one arm": """
type S = A(n: Int) | B(n: Int) | C

func f(s: S) -> Int
    example A(1) -> 2
    return match s with
        | A(«v») | B(«v») when «v» > 0 -> «v» + 1
        | A(v) -> v
        | _ -> 0
    end match
end func
""",
    "function beside the builtin of its name": """
type W = W(n: Int)

@untested("t")
func «length»(w: W) -> Int
    return w.n
end func

func main() -> Unit
    print(«length»(W(1)) + (W(1) |> «length») + W(1).«length»())
    print(length("a") + ("a" |> length) + "a".length())
end func
""",
    "parameter named like a builtin's": """
type W = W(n: Int)

@untested("t")
func contains(w: W, «element»: Int) -> Bool
    return w.n == «element»
end func

func main() -> Unit
    print(contains(W(1), «element»: 1))
    print(contains([1], element: 1))
end func
""",
    "constant": """
let «LIMIT»: Int = 3

func f(n: Int = «LIMIT») -> Int
    example 1 -> 4
    return n + «LIMIT»
end func
""".replace("LIMIT", "limit"),
}


@pytest.mark.parametrize("case", ONE_SYMBOL)
def test_every_use_of_a_symbol_is_found_from_any_use(tmp_path, case):
    marked = ONE_SYMBOL[case]
    source, offsets = _unmark(marked)
    assert geno.check(source).diagnostics == []
    old_name = MARK.search(marked).group(1)
    new_name = "Renamed" if old_name[0].isupper() else "renamed"
    project = _Project(tmp_path, {"Main": source})
    for offset in offsets:
        # The client may ask with the cursor anywhere in the name.
        at = offset + len(old_name) // 2
        assert project.rename("Main", at, new_name) == {
            "Main": MARK.sub(new_name, marked)
        }
        assert project.references("Main", at) == {("Main", o) for o in offsets}
        _name, defined = project.definition("Main", at)
        assert defined in offsets
    assert geno.check(MARK.sub(new_name, marked)).diagnostics == []


@pytest.mark.parametrize(
    ("at", "expected"),
    [
        # `x:` is a label and a variable. Renaming one writes the other out.
        ("x: Int) -> Int\n    example 1", "f(z: x) + g(P(x:)) + (p with (x:)).x"),
        ("x: Int)\n", "f(x:) + g(P(z: x)) + (p with (z: x)).z"),
        ("x = 4", "f(x: z) + g(P(x: z)) + (p with (x: z)).x"),
    ],
    ids=["parameter", "field", "variable"],
)
def test_a_shared_label_is_written_out(tmp_path, at, expected):
    source = (
        "type P = P(x: Int)\n\n"
        "func f(x: Int) -> Int\n    example 1 -> 1\n    return x\nend func\n\n"
        "func g(p: P) -> Int\n    example P(1) -> 1\n"
        "    let P(x:) = p\n    return x\nend func\n\n"
        "func main() -> Unit\n    let p = P(1)\n    let x = 4\n"
        "    print(f(x:) + g(P(x:)) + (p with (x:)).x)\nend func\n"
    )
    project = _Project(tmp_path, {"Main": source})
    renamed = project.rename("Main", source.index(at), "z")["Main"]
    assert f"print({expected})" in renamed
    assert ("let P(z: x) = p" in renamed) == (at == "x: Int)\n")
    assert geno.run(renamed, geno.RunConfig(capabilities={"print"})).output == "12\n"


REFUSED = {
    "a later variable captures": (
        "func f() -> Int\n    example () -> 0 - 1\n    let «a» = 1\n    let b = 2\n"
        "    return a - b\nend func\n",
        "b",
        "would then refer to",
    ),
    "a lambda parameter captures": (
        "func f(xs: List[Int]) -> List[Int]\n    example [1] -> [2]\n"
        "    let «k» = 1\n    return xs.map(fn(x: Int) -> x + k)\nend func\n",
        "x",
        "would then refer to",
    ),
    "a comprehension variable captures": (
        "func f(xs: List[Int], «k»: Int) -> List[Int]\n    example ([1], 1) -> [2]\n"
        "    return [x + k for x: Int in xs]\nend func\n",
        "x",
        "would then refer to",
    ),
    "a local captures a call": (
        "func g() -> Int\n    example () -> 1\n    return 1\nend func\n\n"
        "func f() -> Int\n    example () -> 3\n    let «a» = 2\n"
        "    return a + g()\nend func\n",
        "g",
        "would then refer to",
    ),
    "a local captures a builtin": (
        "func f(xs: List[Int]) -> Int\n    example [1] -> 2\n    let «a» = 1\n"
        "    return a + sum(xs)\nend func\n",
        "sum",
        "would then refer to",
    ),
    "a parameter hides the contract's result": (
        "func f(«a»: Int) -> Int\n    ensures result > a\n    example 1 -> 2\n"
        "    return a + 1\nend func\n",
        "result",
        "would lose its definition",
    ),
    "a field that exists": ("type P = P(«a»: Int, b: Int)\n", "b", "would"),
    "a constructor that exists": ("type S = «A» | B\n", "B", "would"),
    "a builtin type": ("type T = A(n: «Int»)\n", "Number", "does not define it"),
    "a builtin constructor": (
        "func f() -> Option[Int]\n    example () -> Some(1)\n"
        "    return «Some»(1)\nend func\n",
        "Just",
        "does not define it",
    ),
    "an effect": (
        "func main() -> Unit with «io»\n    print(1)\nend func\n",
        "net",
        "does not define it",
    ),
    "the contract's result": (
        "func f(a: Int) -> Int\n    ensures «result» > a\n    example 1 -> 2\n"
        "    return a + 1\nend func\n",
        "value",
        "does not define it",
    ),
    "a builtin method": (
        "func f(xs: List[Int]) -> Int\n    example [1] -> 1\n"
        "    return xs.«length»()\nend func\n",
        "size",
        "does not define it",
    ),
    "the entry point": (
        "func «main»() -> Unit\n    print(1)\nend func\n",
        "start",
        "a program starts from",
    ),
    "a name that takes over the program": (
        "func «f»() -> Unit\n    example () -> ()\n    return ()\nend func\n",
        "main",
        "a program starts from",
    ),
    "a builtin's name for a function": (
        "func «f»() -> Int\n    example () -> 1\n    return 1\nend func\n",
        "sum",
        "'sum' is a builtin",
    ),
    "a bare self": (
        "trait Named\n    func label(«self») -> String\nend trait\n",
        "this",
        "would be an error",
    ),
    "an unresolved use": (
        "type P = P(«a»: Int)\n\nfunc f(p: P) -> Int\n    example P(1) -> 1\n"
        "    return missing(1).a\nend func\n",
        "b",
        "Undefined",
    ),
    "a syntax error": (
        "func f(«a»: Int) -> Int\n    return a +\nend func\n",
        "b",
        "syntax error",
    ),
}


@pytest.mark.parametrize("case", REFUSED)
def test_a_rename_that_cannot_keep_the_meaning_is_refused(tmp_path, case):
    marked, new_name, message = REFUSED[case]
    source, (offset,) = _unmark(marked)
    project = _Project(tmp_path, {"Main": source})
    with pytest.raises(JsonRpcException, match=re.escape(message)) as refused:
        project.rename("Main", offset, new_name)
    assert refused.value.message.startswith("Cannot rename '")
    assert refused.value.code == types.LSPErrorCodes.RequestFailed.value


@pytest.mark.parametrize(
    ("kind", "names"),
    {
        "variable": ["Value", "valué", "value\n", "1a", "", "_", "a b", "let"],
        "function": ["Value", "valué"],
        "constructor": ["value", "_Value", "Valué"],
        "type": ["value"],
        "type parameter": ["t"],
    }.items(),
)
def test_a_new_name_has_to_be_one_for_its_kind(tmp_path, kind, names):
    source = (
        "type Shape = Dot | Line\n\n"
        "func f[T](value: T) -> T\n    example 1 -> 1\n"
        "    let local = value\n    return local\nend func\n"
    )
    at = {
        "variable": "local",
        "function": "f[",
        "constructor": "Dot",
        "type": "Shape",
        "type parameter": "T]",
    }[kind]
    project = _Project(tmp_path, {"Main": source})
    for name in names:
        with pytest.raises(JsonRpcException, match="Cannot rename"):
            project.rename("Main", source.index(at), name)


def test_nothing_to_rename_is_no_error(tmp_path):
    source = 'func main() -> Unit\n    // main\n    print("main")\nend func\n'
    project = _Project(tmp_path, {"Main": source})
    for at in ("func", "// main", '"main', "end"):
        assert project.rename("Main", source.index(at) + 3 * (at[0] == "/"), "x") is (
            None
        )


def test_references_survive_a_syntax_error(tmp_path):
    source = (
        "func f(n: Int) -> Int\n    example 1 -> 1\n    return n\nend func\n\n"
        "func g() -> Int\n    return f(\nend func\n"
    )
    project = _Project(tmp_path, {"Main": source})
    uses = {("Main", source.index("n: Int")), ("Main", source.index("n\nend"))}
    for name, offset in uses:
        assert project.references(name, offset) == uses
        assert project.definition(name, offset) == ("Main", source.index("n: Int"))


UTIL = """
export type Shape = Circle(radius: Int) | Square(side: Int)
export type Box = Box(width: Int)

export func area(shape: Shape) -> Int
    example Circle(1) -> 3
    return match shape with
        | Circle(radius) -> radius * 3
        | Square(side) -> side * side
    end match
end func

export func widen(box: Box) -> Box
    example Box(1) -> Box(width: 2)
    return box with (width: box.width + 1)
end func
"""
MAIN = """
import Util
import Util as U
import List

func width(w: Int) -> Int
    example 1 -> 1
    return w
end func

func main() -> Unit
    let xs = [area(Circle(radius: 2)), U.area(shape: Square(3)), 1.width()]
    print(xs.map(fn(x: Int) -> x + widen(Box(1)).width))
end func
"""
PICKED = """
import Util (area as size, Shape, widen)
export import Util (area)

func total(shapes: List[Shape]) -> Int
    example [Circle(1)] -> 3
    var width = 0
    for shape in shapes do
        width += size(shape)
    end for
    return width
end func
"""


@pytest.mark.parametrize("manifest", [True, False], ids=["manifest", "no manifest"])
@pytest.mark.parametrize(
    ("at", "new_name", "expected"),
    [
        (
            "area(shape",
            "surface",
            [
                ("Util", "export func surface(shape"),
                ("Main", "[surface(Circle(radius: 2)), U.surface(shape: "),
                ("Picked", "(surface as size, Shape, widen)"),
                ("Picked", "export import Util (surface)"),
                ("Picked", "width += size(shape)"),
            ],
        ),
        (
            "Shape =",
            "Form",
            [
                ("Util", "(shape: Form) -> Int"),
                ("Picked", "(area as size, Form, widen)"),
                ("Picked", "List[Form]"),
            ],
        ),
        (
            "Circle(radius: Int",
            "Disc",
            [
                ("Util", "| Disc(radius) ->"),
                ("Main", "area(Disc(radius: 2))"),
                ("Picked", "example [Disc(1)] -> 3"),
            ],
        ),
        (
            "width: Int",
            "across",
            [
                ("Util", "Box(across: 2)"),
                ("Util", "box with (across: box.across + 1)"),
                ("Main", "func width(w: Int)"),
                ("Main", "1.width()"),
                ("Main", "widen(Box(1)).across"),
                ("Picked", "var width = 0"),
            ],
        ),
        (
            "shape: Shape",
            "form",
            [("Util", "match form with"), ("Main", "U.area(form: Square(3))")],
        ),
    ],
    ids=["function", "type", "constructor", "field", "parameter"],
)
def test_a_rename_reaches_every_module(tmp_path, manifest, at, new_name, expected):
    # Without a manifest, neither importer is known to belong to Util.
    files = {"Main": MAIN, "Util": UTIL, "Picked": PICKED}
    project = _Project(tmp_path, files, manifest)
    renamed = project.rename("Util", UTIL.index(at), new_name)
    for name, text in expected:
        assert text in renamed[name]
    _write(tmp_path, renamed, manifest)
    for name in files:
        assert check_path(str(tmp_path / f"{name}.geno")).diagnostics == []


@pytest.mark.parametrize(
    ("at", "new_name", "message"),
    [
        ("Util (area as", "Tools", "the name of its file"),
        ("Url", "Uri", "the name of its file"),
        ("percent_encode(", "escape", "the standard library"),
        ("other(", "area", "would"),
    ],
)
def test_a_name_from_elsewhere_is_not_renamed(tmp_path, at, new_name, message):
    main = (
        "import Util (area as size)\nimport Util\nimport Url\n\n"
        "func other() -> Int\n    example () -> 1\n    return 1\nend func\n\n"
        'func main() -> Unit\n    print(percent_encode("a b"))\n'
        "    print(area(Circle(1)))\nend func\n"
    )
    project = _Project(tmp_path, {"Main": main, "Util": UTIL}, manifest=True)
    with pytest.raises(JsonRpcException, match=message):
        project.rename("Main", main.index(at), new_name)


@pytest.mark.parametrize(
    ("other", "message"),
    [
        ("import Missing\n", "Main.geno imports this program and does not load"),
        ("type = 1\n", "Main.geno imports this program and has a syntax error"),
    ],
)
def test_an_importer_that_cannot_be_edited_stops_the_rename(tmp_path, other, message):
    main = (
        "import Util\n" + other + "func main() -> Unit\n    print(area(1))\nend func\n"
    )
    util = (
        "export func area(x: Int) -> Int\n    example 1 -> 1\n    return x\nend func\n"
    )
    project = _Project(tmp_path, {"Main": main, "Util": util})
    with pytest.raises(JsonRpcException, match=message):
        project.rename("Util", util.index("area"), "size")


def test_an_application_with_a_package_can_be_renamed_in(tmp_path):
    # The package imports a private module, and the standard library's Math.
    kit = "import Deep\nimport Math\n\nexport func root(x: Float) -> Float\n"
    package = tmp_path / "geno_modules" / "vec-kit"
    package.mkdir(parents=True)
    twice = (
        "export func twice(x: Int) -> Int\n    example 1 -> 2\n"
        "    return x * 2\nend func\n"
    )
    _write(
        package,
        {
            "VecKit": kit + "    example 4.0 -> 2.0\n"
            "    return Math.sqrt(x)\nend func\n",
            "Deep": twice,
        },
        manifest=False,
    )
    (tmp_path / "geno.toml").write_text(
        '[dependencies.vec-kit]\ngit = "https://example.test/vec-kit.git"\n'
    )
    main = (
        "import VecKit\nimport Math\n\nfunc main() -> Unit\n"
        "    print(Math.twice(2))\n    print(root(9.0))\nend func\n"
    )
    project = _Project(tmp_path, {"Main": main, "Math": twice})
    renamed = project.rename("Math", twice.index("twice"), "double")
    assert renamed == {
        "Main": main.replace("twice", "double"),
        "Math": twice.replace("twice", "double"),
    }


def test_an_import_alias_is_renamed_apart_from_what_it_names(tmp_path):
    project = _Project(tmp_path, {"Main": MAIN, "Util": UTIL, "Picked": PICKED})
    renamed = project.rename("Picked", PICKED.index("size(shape)"), "extent")
    assert renamed["Picked"] == PICKED.replace("size", "extent")
    assert renamed["Util"] == UTIL
    use = PICKED.index("size(shape)")
    assert project.definition("Picked", use) == ("Util", UTIL.index("area(shape"))
    found = project.references("Picked", use)
    assert found >= {("Picked", use), ("Picked", PICKED.index("area as"))}
    renamed = project.rename("Main", MAIN.index("U.area"), "Tools")
    assert "import Util as Tools" in renamed["Main"]
    assert "Tools.area(shape:" in renamed["Main"]


@pytest.mark.parametrize(
    "program",
    [
        "cold_write_tuple_await_loop",
        "cold_write_tuple_bindings",
        "cold_write_tuple_hygiene",
        "cold_write_untyped_receiver",
        "ergonomics_07",
        "expression_ergonomics",
    ],
)
def test_every_symbol_of_a_program_can_be_renamed(program):
    path = PROGRAMS / f"{program}.geno"
    source = path.read_text(encoding="utf-8")

    def load(focus, edited):
        return _load_project_symbols(focus, edited.get(focus, source), edited)

    project = load(path, {})
    seen = set()
    for symbol in project.table.definitions:
        if symbol in seen or symbol.name == "main":
            continue
        if symbol.location.filename != project.filename_of(path):
            continue
        seen.update(project.table.renamed_with(symbol))
        new_name = ("Zq" if symbol.name[0].isupper() else "zq_") + symbol.name
        try:
            edits = plan_rename(
                project,
                load,
                Path.read_text,
                symbol.written_at,
                symbol.name,
                new_name,
                (),
            )
        except RenameRefused:
            assert symbol.name == "self"
        else:
            assert list(edits) == [path]
    assert seen
