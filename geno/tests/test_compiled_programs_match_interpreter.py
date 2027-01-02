"""Compiled programs behave like the interpreter where they used not to.

Every case runs on the interpreter, the default ``geno run`` lane, standalone
compiled Python and, when Node is installed, compiled JavaScript.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from geno.tests.test_runtime_diagnostics_parity import _lanes, _parse, _write


def _run_everywhere(source: str, tmp_path: Path) -> dict[str, Any]:
    return _lanes(_write(tmp_path, "program.geno", source), tmp_path, esm=False)


def _assert_prints(source: str, expected: str, tmp_path: Path) -> None:
    for lane, result in _run_everywhere(source, tmp_path).items():
        assert (result.returncode, result.stdout) == (0, expected), (
            lane,
            result.stderr[-2000:],
        )


# ---------------------------------------------------------------------------
# Typed holes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "column"),
    [
        ("let x: Int = ?todo: Int\n  print(x)", 16),
        ("let x: Int = ?todo: Int where x > 0\n  print(x)", 16),
        ("print([1].map(fn(x) -> ?todo: Int))", 26),
        ("print(1 + (?todo: Int))", 14),
    ],
)
def test_a_typed_hole_stops_the_program(body: str, column: int, tmp_path: Path) -> None:
    source = f'func main() -> Unit with io\n  print("before")\n  {body}\nend func\n'
    for lane, result in _run_everywhere(source, tmp_path).items():
        report = _parse(result.stderr)
        assert (result.returncode, result.stdout) == (1, "before\n"), lane
        assert report.message == (
            "Runtime Error: Typed hole '?todo' has not been filled"
        ), lane
        assert report.frames[-1][0] == f"program.geno:3:{column}", lane
