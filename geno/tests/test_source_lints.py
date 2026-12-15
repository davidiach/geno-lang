"""W301 and W302: programs that check but read differently than they look."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

import geno
from geno.__main__ import main as geno_main
from geno.diagnostics import ErrorCode, Severity, apply_fix
from geno.source_lints import find_division_comments


def _warnings(source: str, code: ErrorCode):
    result = geno.check(textwrap.dedent(source))
    assert result.ok, [str(d) for d in result.diagnostics]
    return [d for d in result.diagnostics if d.code is code]


def _function(body: str, params: str = "name: String, total: Int, count: Int") -> str:
    return (
        f"func f({params}) -> String\n"
        '    example ("a", 1, 1) -> "a"\n'
        f"    {body}\n"
        "end func\n"
    )


# --- W301 -------------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        'return "Hello {name}"',
        'return "{name}: {count}"',
        'let label = "total={total}"\n    return label',
        'return ["a"].map(fn(v) -> "{v}").join("")',
        'let shown = "{name.length()}"\n    return shown',
    ],
)
def test_a_string_naming_a_binding_warns(body: str) -> None:
    (warning,) = _warnings(_function(body), ErrorCode.WARN_STRING_NOT_FSTRING)
    assert warning.severity is Severity.WARNING
    assert 'put f before the quote: f"..."' in warning.message


@pytest.mark.parametrize(
    "body",
    [
        'return "{}"',
        'return "{other}"',
        'return "{\\"key\\": 1}"',
        'return f"Hello {name}"',
        'return "Hello {{name}}"',
        'return "Hello {name}".replace("{name}", name)',
        'return format(template: "{} {}", values: [name, name])',
    ],
)
def test_other_braces_do_not_warn(body: str) -> None:
    assert _warnings(_function(body), ErrorCode.WARN_STRING_NOT_FSTRING) == []


def test_examples_are_not_linted() -> None:
    source = (
        "func f(name: String) -> String\n"
        '    example ("{name}") -> "{name}"\n'
        "    return name\n"
        "end func\n"
    )
    assert _warnings(source, ErrorCode.WARN_STRING_NOT_FSTRING) == []


def test_the_fix_makes_an_f_string() -> None:
    source = _function('return "Hello {name}"')
    (warning,) = _warnings(source, ErrorCode.WARN_STRING_NOT_FSTRING)
    fixed = apply_fix(source, warning.fixes[0])
    assert 'return f"Hello {name}"' in fixed
    assert _warnings(fixed, ErrorCode.WARN_STRING_NOT_FSTRING) == []


# --- W302 -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "divisor"),
    [
        ("let avg = total // count\n    return name", "count"),
        ("let half = total // 2\n    return name", "2"),
        ("let part = total // (count + 1)\n    return name", "(count + 1)"),
        ("let part = total // count - 1\n    return name", "count - 1"),
    ],
)
def test_floor_division_warns(body: str, divisor: str) -> None:
    (warning,) = _warnings(_function(body), ErrorCode.WARN_DIVISION_COMMENT)
    assert f"so '// {divisor}' is ignored" in warning.message
    assert warning.location.line == 3


@pytest.mark.parametrize(
    "body",
    [
        "let timeout = total // seconds\n    return name",
        "let start = total // 1-based\n    return name",
        "let next = total // the next one\n    return name",
        "// count\n    return name",
        'let url = "http://example.com" // count\n    return name',
        "return name // TODO\n",
    ],
)
def test_comments_in_words_do_not_warn(body: str) -> None:
    assert _warnings(_function(body), ErrorCode.WARN_DIVISION_COMMENT) == []


def test_a_comment_inside_a_string_or_block_comment_is_not_code() -> None:
    source = 'let s = "a // 2"\n/* x // 2 */\nlet t = 1\n'
    assert find_division_comments(source, "<t>") == []


def test_the_fix_divides() -> None:
    source = _function('let avg = total // count\n    return f"{avg}{name}"')
    (warning,) = _warnings(source, ErrorCode.WARN_DIVISION_COMMENT)
    fixed = apply_fix(source, warning.fixes[0])
    assert "let avg = total / count" in fixed


def test_geno_check_prints_both_warnings_and_passes(tmp_path: Path, capsys) -> None:
    path = tmp_path / "lints.geno"
    path.write_text(_function('let avg = total // count\n    return "{name}"'))
    try:
        geno_main(["check", str(path)])
    except SystemExit as exc:
        assert exc.code in (0, None)
    out = capsys.readouterr()
    text = out.out + out.err
    assert "[W301]" in text
    assert "[W302]" in text
    assert "2 warnings" in text


def test_a_javascript_template_loses_its_dollar_signs() -> None:
    source = _function('return "Hi ${name}, ${count}"')
    (warning,) = _warnings(source, ErrorCode.WARN_STRING_NOT_FSTRING)
    fixed = apply_fix(source, warning.fixes[0])
    assert 'return f"Hi {name}, {count}"' in fixed


# --- W303 -------------------------------------------------------------------


def test_a_statement_after_return_or_break_warns() -> None:
    source = (
        "func f(xs: List[Int]) -> Int\n"
        "    example ([1]) -> 1\n"
        "    for x in xs do\n"
        "        if x > 0 then\n"
        "            break\n"
        '            print("never")\n'
        "        end if\n"
        "    end for\n"
        "    return 1\n"
        '    print("never either")\n'
        "end func\n"
    )
    found = _warnings(source, ErrorCode.WARN_UNREACHABLE)
    assert sorted((w.location.line, w.message) for w in found) == [
        (6, "This statement never runs: it follows a 'break' in the same block"),
        (10, "This statement never runs: it follows a 'return' in the same block"),
    ]


def test_a_return_at_the_end_of_each_branch_does_not_warn() -> None:
    source = (
        "func f(x: Int) -> Int\n"
        "    example (1) -> 1\n"
        "    if x > 0 then\n        return 1\n    else\n        return 2\n    end if\n"
        "end func\n"
    )
    assert _warnings(source, ErrorCode.WARN_UNREACHABLE) == []
