"""The fixes that add a missing import and the missing arms of a match."""

from __future__ import annotations

import subprocess
import sys

import pytest

import geno
from geno.diagnostics import apply_fixes


def _main(*lines: str) -> str:
    body = "".join(f"    {line}\n" for line in lines)
    return f"func main() -> Unit\n{body}end func\n"


def _errors(source: str) -> list:
    return geno.check(source).diagnostics


class TestMissingImport:
    def test_the_one_module_with_the_function_is_imported(self):
        source = _main("print(sin(0.5) + sin(1.5))", 'print(char_at("ab", 1))')
        fixed = geno.fix(source)
        assert fixed.source == f"import Math\nimport String\n{source}"
        assert fixed.applied == 2
        assert fixed.check.ok

    def test_the_import_goes_below_the_others(self):
        imports = "// Numbers\nimport Math (\n    sin,\n    cos\n)\nexport import Map\n"
        source = f"{imports}\n" + _main("print(chunk([sin(1.0)], 2))")
        fixed = geno.fix(source)
        assert fixed.source == source.replace("Map\n", "Map\nimport List\n")
        assert fixed.check.ok

    @pytest.mark.parametrize(
        ("imported", "call", "fixed_import"),
        [
            ("import Math (sin)", "cos(1.0)", "import Math (sin, cos)"),
            ("import Math (sin as s)", "cos(1.0)", "import Math (sin as s, cos)"),
            ("import Math (sin,)", "cos(1.0)", "import Math (sin, cos,)"),
        ],
    )
    def test_a_selective_import_takes_the_name(self, imported, call, fixed_import):
        source = f"{imported}\n" + _main(f"print({call})")
        assert "which this file imports in part" in _errors(source)[0].message
        fixed = geno.fix(source)
        assert fixed.source.splitlines()[0] == fixed_import
        assert fixed.check.ok

    def test_a_module_imported_by_another_name_is_qualified(self):
        fixed = geno.fix("import Math as M\n" + _main("print(sin(1.0))"))
        assert "print(M.sin(1.0))" in fixed.source
        assert fixed.check.ok

    @pytest.mark.parametrize(
        "call",
        [
            "flatten([[1]])",  # List and Option have it
            "group_by(fn(x) -> x, [1])",  # the arguments are in another order
            "sin([0.5])",
            'chunk("abc", 2)',
            "chunk([1])",
            'parse("12")',  # a date for DateTime, a number for the author
        ],
    )
    def test_no_import_where_it_may_not_be_what_is_meant(self, call):
        source = _main(f"print(to_string({call}))")
        assert "import" in _errors(source)[0].message or "chunk(" in call
        assert geno.fix(source).source == source

    def test_names_of_another_project_module(self, tmp_path):
        """A function, a type and a constructor need one import."""
        (tmp_path / "geno.toml").write_text('name = "p"\n', encoding="utf-8")
        (tmp_path / "Shapes.geno").write_text(
            "export type Shape = Circle(r: Float) | Dot\n"
            "export func area(s: Shape) -> Float\n    example Dot -> 0.0\n"
            "    return 0.0\nend func\n",
            encoding="utf-8",
        )
        (tmp_path / "Other.geno").write_text(
            "import Shapes\nexport func dot() -> Shape\n    example () -> Dot\n"
            "    return Dot\nend func\n",
            encoding="utf-8",
        )
        main = tmp_path / "Main.geno"
        source = "import Other\n" + _main(
            "let c: Shape = Circle(1.0)", "print(area(c))", "print(area(dot()))"
        )
        main.write_text(source, encoding="utf-8")
        completed = subprocess.run(
            [sys.executable, "-m", "geno", "check", "--fix", str(main)],
            capture_output=True,
            text=True,
        )
        assert completed.returncode == 0, completed.stderr
        assert "Applied 1 fix" in completed.stdout
        assert main.read_text(encoding="utf-8") == source.replace(
            "import Other\n", "import Other\nimport Shapes\n"
        )


MATCHES = """\
type Color = Red | Green(shade: Int, next: Color) | Blue
func statement(c: Color) -> Int
    example Red -> 1
    match c with
        | Red ->
            return 1
    end match
end func
func partial(c: Color) -> Int
    example Red -> 1
    return match c with
        | Red | Blue -> 1
        | Green(1, _) -> 2
    end match
end func
func inline(o: Option[Bool], b: Bool) -> Int
    example None, true -> 1
    let first = match o with | None -> 1 end match
    return first + match b with | true -> 0 end match
end func
func others(n: Int, pair: (Color, Bool), xs: List[Int]) -> Int
    example 1, (Red, true), [] -> 3
    let a = match n with
        | 1 -> 1
    end match
    let b = match pair with
        | (Red, _) -> 1
    end match
    let c = match xs with
        | [] -> 1
    end match
    return a + b + c
end func
"""


class TestMissingArms:
    def test_the_arms_are_offered_and_not_applied(self):
        found = _errors(MATCHES)
        assert [d.location.line for d in found] == [4, 11, 18, 19, 23, 26, 29]
        assert all(d.fixes[0].to_dict()["placeholder"] for d in found)
        assert geno.fix(MATCHES).source == MATCHES
        fixed, count = apply_fixes(MATCHES, [d.fixes[0] for d in found])
        assert count == len(found)
        assert geno.check(fixed).ok, geno.check(fixed).diagnostics
        added = [line for line in fixed.splitlines() if "todo" in line]
        assert added == [
            '        | Green(_, _) -> panic("todo")',
            '        | Blue -> panic("todo")',
            '        | _ -> panic("todo")',
            "    let first = match o with | None -> 1 | Some(_) -> "
            'panic("todo") end match',
            "    return first + match b with | true -> 0 | false -> "
            'panic("todo") end match',
            '        | _ -> panic("todo")',
            '        | _ -> panic("todo")',
            '        | _ -> panic("todo")',
        ]

    def test_geno_check_does_not_promise_to_apply_them(self, tmp_path):
        main = tmp_path / "Main.geno"
        main.write_text(MATCHES, encoding="utf-8")
        completed = subprocess.run(
            [sys.executable, "-m", "geno", "check", "--fix", str(main)],
            capture_output=True,
            text=True,
        )
        assert completed.returncode == 1
        assert "fix:" not in completed.stderr
        assert main.read_text(encoding="utf-8") == MATCHES

    def test_a_match_on_many_constructors_gets_a_default_arm(self):
        names = " | ".join(f"C{i}" for i in range(40))
        source = (
            f"type Many = {names}\nfunc f(m: Many) -> Int\n    example C1 -> 1\n"
            "    return match m with\n        | C1 -> 1\n    end match\nend func\n"
        )
        (error,) = _errors(source)
        assert error.fixes[0].title == "Add '| _ -> ...'"
