"""Regression tests for VS Code Geno snippets."""

import json
import re
from pathlib import Path

import pytest

from geno.api import check

ROOT = Path(__file__).resolve().parents[2]


FUNCTION = {"1": "f", "2": "x: Int", "3": "Int", "4": "1", "5": "1", "0": "return x"}
SHAPE = {"1": "T", "2": "A", "3": "v: Int", "0": "B"}
IN_MAIN = "func main() -> Unit\n{}\nend func\n"
IN_FUNCTION = "func f(x: Int) -> Int\n{}\n    return x\nend func\n"
TRAIT = "trait T1\n    func m(self: Self) -> Int\nend trait\n\ntype P = P(a: Int)\n\n"

# Each snippet's tab stops, filled in the way a user would, and the program
# around it.
FILLED = {
    "Function": (FUNCTION, "{}"),
    "Function (no spec)": (FUNCTION, "{}"),
    "Export Function": (FUNCTION, "{}"),
    "Async Function": (
        {"1": "fetch", "2": "url: String", "3": "String", "0": "return url"},
        "{}",
    ),
    "If/Then": ({"1": "true", "0": "print(1)"}, IN_MAIN),
    "If/Else": ({"1": "true", "2": "print(1)", "0": "print(2)"}, IN_MAIN),
    "If/Else If/Else": (
        {"1": "true", "2": "print(1)", "3": "false", "4": "print(2)", "0": "print(3)"},
        IN_MAIN,
    ),
    "Match": (
        {"1": "Some(1)", "2": "Some(x)", "3": "print(x)", "0": "print(0)"},
        IN_MAIN,
    ),
    "Match Option": (
        {"1": "Some(1)", "2": "v", "3": "print(v)", "0": "print(0)"},
        IN_MAIN,
    ),
    "Match Result": (
        {"1": "r", "2": "v", "3": "print(v)", "4": "e", "0": "print(e)"},
        IN_MAIN.format("    let r: Result[Int, String] = Ok(1)\n{}"),
    ),
    "Type": (SHAPE, "{}"),
    "Export Type": (SHAPE, "{}"),
    "Type (record)": ({"1": "T", "2": "v", "3": "Int"}, "{}"),
    "Trait": ({"1": "T1", "2": "m", "3": "Int"}, "{}"),
    "Impl": (
        {
            "1": "T1",
            "2": "P",
            "3": "m",
            "4": "Int",
            "5": "P(1)",
            "6": "1",
            "0": "return self.a",
        },
        TRAIT + "{}",
    ),
    "For Loop": ({"1": "i", "2": "[1, 2]", "0": "print(i)"}, IN_MAIN),
    "While Loop": ({"1": "false", "0": "print(1)"}, IN_MAIN),
    "Let binding": ({"1": "a", "2": "Int", "0": "1"}, IN_MAIN),
    "Var binding": ({"1": "a", "2": "Int", "0": "1"}, IN_MAIN),
    "Import": ({"0": "Math"}, "{}"),
    "Example clause": ({"1": "1", "0": "1"}, IN_FUNCTION),
    "Requires clause": (
        {"0": "x > 0"},
        IN_FUNCTION.format("{}\n    example 1 -> 1"),
    ),
    "Ensures clause": (
        {"0": "result > 0"},
        IN_FUNCTION.format("{}\n    example 1 -> 1"),
    ),
    "Pipeline": (
        {"1": "let a = [1]", "2": "sum()", "0": "to_string()"},
        IN_MAIN,
    ),
}


def _snippets() -> dict[str, dict]:
    path = ROOT / "vscode-geno" / "snippets" / "geno.json"
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", _snippets())
def test_filled_in_snippet_passes_the_default_check(name: str):
    values, program = FILLED[name]
    body = "\n".join(_snippets()[name]["body"])
    text = re.sub(r"\$\{(\d+)(?::[^}]*)?\}", lambda stop: values[stop[1]], body)

    result = check(program.replace("{}", text))

    assert result.ok, [diagnostic.message for diagnostic in result.diagnostics]


def test_snippets_json_has_no_duplicate_keys_and_preserves_match_result_prefixes():
    snippets_path = ROOT / "vscode-geno" / "snippets" / "geno.json"
    duplicates: list[str] = []

    def check_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
        seen: set[str] = set()
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in seen:
                duplicates.append(key)
            seen.add(key)
            result[key] = value
        return result

    snippets = json.loads(
        snippets_path.read_text(encoding="utf-8"),
        object_pairs_hook=check_pairs,
    )

    assert duplicates == []
    prefixes = snippets["Match Result"]["prefix"]
    assert "matchres" in prefixes
    assert "matchresult" in prefixes
