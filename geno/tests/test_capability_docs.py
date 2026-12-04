"""The published capability tables list exactly the gated builtins.

`docs/reference/capabilities.md` and `docs/runtime/execution-surface.md` each
enumerate, per capability, the builtins it unlocks. Both are hand-written
copies of `builtin_manifest`; these tests are what keep a copy from drifting
when a gated builtin is added, renamed, or moved to another capability.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from geno.builtin_registry import CAPABILITY_MAP

ROOT = Path(__file__).resolve().parents[2]
CAPABILITIES = sorted(CAPABILITY_MAP)


def _backticked(text: str) -> set[str]:
    return set(re.findall(r"`([a-z_][a-z0-9_]*)`", text))


def _reference_rows() -> dict[str, set[str]]:
    text = (ROOT / "docs" / "reference" / "capabilities.md").read_text(encoding="utf-8")
    table = text.split("## Quick Reference", 1)[1].split("\n\n", 2)[1]
    rows: dict[str, set[str]] = {}
    for line in table.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) == 3 and cells[0].startswith("`"):
            rows[cells[0].strip("`")] = _backticked(cells[1])
    return rows


def _execution_surface_rows() -> dict[str, set[str]]:
    text = (ROOT / "docs" / "runtime" / "execution-surface.md").read_text(
        encoding="utf-8"
    )
    section = text.split("## Capability-Gated Builtins", 1)[1].split("\n## ", 1)[0]
    rows: dict[str, set[str]] = {}
    for line in section.splitlines():
        match = re.match(r"- (.*?) requires? `([a-z_]+)`", line)
        if match:
            rows[match.group(2)] = _backticked(match.group(1))
    return rows


@pytest.mark.parametrize("capability", CAPABILITIES)
def test_capability_reference_lists_the_manifest_builtins(capability: str) -> None:
    assert _reference_rows().get(capability) == set(CAPABILITY_MAP[capability])


@pytest.mark.parametrize("capability", CAPABILITIES)
def test_execution_surface_lists_the_manifest_builtins(capability: str) -> None:
    assert _execution_surface_rows().get(capability) == set(CAPABILITY_MAP[capability])


def test_reference_table_has_no_unknown_capability() -> None:
    # `ffi` gates extern calls, not builtins, so the manifest has no row for it.
    assert set(_reference_rows()) - set(CAPABILITY_MAP) == {"ffi"}


def test_execution_surface_has_no_unknown_capability() -> None:
    assert set(_execution_surface_rows()) == set(CAPABILITY_MAP)
