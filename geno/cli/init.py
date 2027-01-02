"""``geno init`` — create a new project."""

from __future__ import annotations

import sys
from pathlib import Path


def init_project(name: str, template: str = "minimal"):
    """Create a new Geno project directory."""
    from ..init import create_project, kept_files

    is_current_directory = name == "."
    if (
        not name.strip()
        or ("/" in name and not is_current_directory)
        or "\\" in name
        or (name.startswith(".") and not is_current_directory)
        or name.startswith("~")
        or Path(name).is_absolute()
    ):
        print(f"Error: '{name}' is not a valid project name", file=sys.stderr)
        sys.exit(1)

    project_path = Path(name)

    try:
        kept = kept_files(project_path, template)
        created_files = create_project(project_path, template)
        print(f"Created project '{name}':")
        for f in created_files:
            print(f"  {f}")
        if kept:
            print("Kept the files that were there:")
        for name in kept:
            print(f"  {project_path / name}{_ignore_advice(project_path / name)}")
    except (OSError, ValueError) as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)


def _ignore_advice(path: Path) -> str:
    """What to add to a kept .gitignore, or ""."""
    if path.name != ".gitignore":
        return ""
    if "geno_modules" in path.read_text(encoding="utf-8", errors="replace"):
        return ""
    return " (add geno_modules/, where `geno install` puts packages)"
