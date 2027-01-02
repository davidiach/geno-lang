"""One mistake does not hide the others, and is not reported twice."""

import subprocess
import sys

import pytest

import geno
from geno.diagnostics import ErrorCode


def _errors(source, **kwargs):
    return [
        (diagnostic.location.line, diagnostic.message)
        for diagnostic in geno.check(source, **kwargs).diagnostics
    ]


def _lines(source, **kwargs):
    return [line for line, _ in _errors(source, **kwargs)]


def _write(directory, **files):
    for name, source in files.items():
        (directory / f"{name}.geno").write_text(source, encoding="utf-8")


def _project(directory, **files):
    (directory / "geno.toml").write_text('name = "p"\n', encoding="utf-8")
    _write(directory, **files)


def _places(diagnostics):
    return [
        (diagnostic.location.filename.rsplit("/", 1)[-1], diagnostic.location.line)
        for diagnostic in diagnostics
    ]


WRONG_RETURN = """\
func {0}() -> Int
    example () -> 1
    return "a"
end func
"""
USES = """\
import {0}
func {1}() -> Int
    example () -> 1
    return {2}()
end func
"""


class TestOneFile:
    def test_an_unknown_type_does_not_hide_the_other_errors(self):
        source = """\
type Box = Box(size: Strng, count: Int)
@untested("none")
func f(x: Lst[Int], y: Foo) -> Int
    return y.size + length(x)
end func
func main() -> Unit
    let box: Box = Box("a", 1)
    let size: Int = box.size
    let count: Int = box.count
    let n: Int = f([1], 2)
    let wrong: Int = "a"
end func
"""
        errors = _errors(source)
        assert [line for line, _ in errors] == [1, 3, 3, 11], errors
        assert errors[1][1].startswith("Unknown type: 'Lst'")

    def test_an_alias_of_an_unknown_type_is_reported_once(self):
        source = """\
type Names = Lst[String]
type Loop = List[Loop]
@untested("none")
func f(a: Names, b: Names, c: Loop) -> Int
    let wrong: Int = "a"
    return length(a) + length(b) + length(c)
end func
"""
        assert _lines(source) == [1, 2, 5]

    def test_an_import_that_fails_does_not_hide_the_other_errors(self):
        source = """\
import Nope
import Math (sine, sqrt)
import Mathh as M
func main() -> Unit
    let p = other(1)
    let q = sine(1.0) + sqrt(4.0)
    let t: Thing = Thing(p)
    let z = M.twice(2)
    let wrong: Int = "a"
    match t with
        | Thing(a) -> print(a)
        | Other -> print("b")
    end match
end func
"""
        assert _lines(source) == [1, 2, 3, 9]

    def test_a_selective_import_that_fails_hides_only_its_names(self):
        source = """\
import Nope (half, Shape)
func main() -> Unit
    let q = half(1.0)
    let shape: Shape = q
    other(1)
end func
"""
        assert _errors(source) == [
            (1, "Unknown module: 'Nope'"),
            (5, "Undefined function: other"),
        ]

    def test_a_private_type_in_an_exported_signature_goes_with_the_rest(self):
        source = """\
type Point = Point(x: Int)
export func f(p: Point) -> Int
    example Point(1) -> 1
    return p.x + "a"
end func
"""
        assert _lines(source) == [2, 4]

    def test_an_impl_that_is_rejected_leaves_its_methods_callable(self):
        source = """\
type Point = Point(x: Int)
type Stack[T] = Stack(items: List[T])
trait Shown
    func shown(self: Self) -> String
end trait
impl Shwn for Point
    func named(self: Point) -> String
        example Point(1) -> "1"
        return "1"
    end func
end impl
impl Shown for Stack
    func shown(self: Stack) -> String
        example Stack([1]) -> "1"
        return 1
    end func
end impl
func main() -> Unit
    print(named(Point(1)))
    print(shown(Stack([1])))
    let wrong: Int = "a"
end func
"""
        errors = _errors(source)
        assert [line for line, _ in errors] == [6, 12, 21], errors
        assert errors[0][1] == "Unknown trait: 'Shwn'. Did you mean 'Shown'?"

    @pytest.mark.parametrize("header", ["Shwn for Point", "Shown for Pint"])
    def test_a_bound_waits_for_an_impl_with_an_error(self, header):
        source = f"""\
type Point = Point(x: Int)
trait Shown
    func shown(self) -> String
end trait
impl {header}
    func shown(self) -> String
        example Point(1) -> "1"
        return "1"
    end func
end impl
func show[T: Shown](value: T) -> String
    example Point(1) -> "1"
    return value.shown()
end func
func main() -> Unit
    print(show(Point(1)))
end func
"""
        assert _lines(source) == [5]


class TestValuesWithAnError:
    """A value whose expression has an error is silent wherever it is used."""

    def test_uses_of_an_unknown_method_add_no_error(self):
        source = """\
func main() -> Unit
    let xs = [3, 1]
    let top = xs.max_by(fn(x) -> x)
    let n = top.length() + 1
    let more = [top]
    let named = {"a": top}
    let found = named.get("a")
    let pair = (top, 1)
    let (a, b) = top
    let first: Int = top[0]
    let same = if top == 1 then top else 1 end if
    let each = more.map(fn(x) -> x + 1)
    let sum = each.fold(0, fn(p, q) -> p + q)
    let f = fn(x: Int) -> top
    let called = f(1)
    var last = top
    last = last.next()
    for x in top do
        print(x.name)
    end for
    match top.first() with
        | Some(x) -> print(x + n)
        | None -> print(f"{top}{sum}{called}{same}")
    end match
    let wrong: Int = "a"
end func
"""
        errors = _errors(source)
        assert [line for line, _ in errors] == [3, 25], errors
        assert "no method 'max_by'" in errors[0][1]

    def test_a_value_from_an_erroring_lambda_is_silent(self):
        source = """\
func pick[T](xs: List[T], other: T) -> T
    example [1], 2 -> 2
    return other
end func
func main() -> Unit
    let ys = [1].map(fn(x) -> x.half())
    let zs = ys.map(fn(y) -> y + 1)
    let one = pick(ys, 1)
    let p = undefined_name
    let q = p.x + one
    let wrong: Int = "a"
    print(zs)
    print(q)
end func
"""
        assert _lines(source) == [6, 9, 11]

    def test_a_value_that_nothing_decides_is_still_reported(self):
        source = """\
func main() -> Unit
    let wrong: Int = "a"
    let xs = []
    let o = None
end func
"""
        assert _lines(source) == [2, 3, 4]


class TestProject:
    def test_every_independent_broken_module_is_reported(self, tmp_path):
        _project(
            tmp_path,
            A=WRONG_RETURN.format("a"),
            B=WRONG_RETURN.format("b"),
            C=USES.format("Missing", "c", "missing"),
            # It depends on a broken module, so its own error waits.
            Main=USES.format("A", "user", "a") + WRONG_RETURN.format("own"),
            Other=WRONG_RETURN.format("other"),
        )
        result = geno.check_path(str(tmp_path))
        assert _places(result.diagnostics) == [
            ("A.geno", 3),
            ("B.geno", 3),
            ("C.geno", 1),
            ("Other.geno", 3),
        ]
        completed = subprocess.run(
            [sys.executable, "-m", "geno", "check", str(tmp_path)],
            capture_output=True,
            text=True,
        )
        assert completed.returncode == 1
        assert completed.stderr.count("Type Error:") == 4, completed.stderr

    def test_one_round_of_fixes_covers_every_module(self, tmp_path):
        typo = (
            'func {0}(x: Strin) -> Int\n    example "a" -> 1\n    return 1\nend func\n'
        )
        _project(tmp_path, A=typo.format("a"), B=typo.format("b"))
        completed = subprocess.run(
            [sys.executable, "-m", "geno", "check", "--fix", str(tmp_path)],
            capture_output=True,
            text=True,
        )
        assert completed.returncode == 0, completed.stderr
        assert "Applied 2 fixes" in completed.stdout

    def test_modules_passed_to_check_are_all_reported(self):
        result = geno.check(
            "import A\nimport B\nfunc main() -> Unit\n    print(1)\nend func\n",
            modules={"A": WRONG_RETURN.format("a"), "B": WRONG_RETURN.format("b")},
        )
        assert [d.location.filename for d in result.diagnostics] == [
            "<module:A>",
            "<module:B>",
        ]

    def test_a_missing_module_goes_with_the_other_errors_of_a_file(self, tmp_path):
        _write(
            tmp_path,
            Main="import Missing\nimport A\n"
            'func main() -> Unit\n    missing(a())\n    let n: Int = "a"\nend func\n',
            A="export func a() -> Int\n    example () -> 1\n    return 1\nend func\n",
        )
        main = tmp_path / "Main.geno"
        result = geno.check_path(str(main))
        assert _places(result.diagnostics) == [("Main.geno", 1), ("Main.geno", 5)]
        missing = result.diagnostics[0]
        assert missing.code is ErrorCode.PROJECT_RESOLUTION_ERROR
        assert missing.message == (
            f"Module 'Missing' not found. Searched for 'Missing.geno' in {tmp_path}"
        )
        for command, errors in (("check", 2), ("run", 0)):
            completed = subprocess.run(
                [sys.executable, "-m", "geno", command, str(main)],
                capture_output=True,
                text=True,
            )
            assert completed.returncode == 1
            assert "Module 'Missing' not found. Searched for" in completed.stderr
            assert completed.stderr.count("Type Error:") == errors


AND = "func {0}() -> Bool\n    example () -> true\n    return true && true\nend func\n"
CUT = "func {0}() -> Int\n    example () -> 1\n    return 1 +\nend func\n"
BROKEN_MAIN = "import A\nimport B\nfunc main() -> Unit\n    let x == 1\nend func\n"


class TestSyntaxErrors:
    """A lexer error in one file, a parse error in another."""

    FILES = {"A": AND.format("a"), "B": CUT.format("b"), "Main": BROKEN_MAIN}
    PLACES = [("A.geno", 3), ("B.geno", 4), ("Main.geno", 4)]

    def test_all_files_of_a_project_are_reported(self, tmp_path):
        _project(tmp_path, **self.FILES)
        assert _places(geno.check_path(str(tmp_path)).diagnostics) == self.PLACES

    @pytest.mark.parametrize("main_is_broken", [True, False])
    def test_all_files_that_a_file_imports_are_reported(self, tmp_path, main_is_broken):
        _write(tmp_path, **self.FILES)
        places = [self.PLACES[2], *self.PLACES[:2]]
        if not main_is_broken:
            _write(tmp_path, Main=BROKEN_MAIN.replace("==", "="))
            places = self.PLACES[:2]
        main = str(tmp_path / "Main.geno")
        assert _places(geno.check_path(main).diagnostics) == places
        for command in ("check", "run", "compile"):
            completed = subprocess.run(
                [sys.executable, "-m", "geno", command, main],
                capture_output=True,
                text=True,
            )
            assert completed.returncode == 1
            assert f"Parse Errors ({len(places)} errors):" in completed.stderr

    def test_all_modules_passed_to_check_are_reported(self):
        modules = {"A": self.FILES["A"], "B": self.FILES["B"]}
        for source, own in ((BROKEN_MAIN, ["<api>"]), (BROKEN_MAIN[:18], [])):
            result = geno.check(source, modules=modules)
            assert [d.location.filename for d in result.diagnostics] == [
                *own,
                "<module:A>",
                "<module:B>",
            ]


@pytest.mark.parametrize("keyword", ["let", "var"])
def test_a_variable_without_an_element_type_is_reported_once(keyword: str) -> None:
    source = (
        "func main() -> Unit\n"
        f"    {keyword} xs = []\n"
        "    let ys: List[Int] = xs.append(1)\n"
        "    let n: Int = xs\n"
        "    print(ys.length() + n)\n"
        "end func\n"
    )
    [diagnostic] = geno.check(source).diagnostics
    assert "Cannot infer a concrete type" in diagnostic.message


def test_an_assignment_to_a_variable_without_an_element_type_is_silent() -> None:
    source = (
        "func main() -> Unit\n"
        "    var xs = []\n"
        "    xs = xs.append(1)\n"
        "    print(xs)\n"
        "end func\n"
    )
    [diagnostic] = geno.check(source).diagnostics
    assert "Cannot infer a concrete type" in diagnostic.message
