"""Consistency checks across project-resolution consumers."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from geno.api import RunConfig, check_path, run_path
from geno.cli.watch import _resolve_watch_files
from geno.compiler import Compiler
from geno.js_compiler import JSCompiler
from geno.lexer import Lexer
from geno.lsp_server import _load_project_module_index, create_server
from geno.parser import Parser
from geno.project_graph import ProjectGraphError, explain_unknown_module
from geno.project_resolution import (
    ProjectResolutionError,
    resolve_file_context,
    resolve_project_context,
)
from geno.test_runner import run_project_test_suite
from geno.tests._script_runner import (
    GENERATED_PROGRAM_TIMEOUT,
    run_node_code,
    run_python_code,
)
from geno.tests.project_resolution_fixture_helpers import (
    write_dependency_collision_fixture,
    write_dependency_private_collision_fixture,
)
from geno.typechecker import TypeChecker

try:
    from lsprotocol import types
    from pygls.workspace import Workspace

    HAS_PYGLS = True
except ImportError:
    HAS_PYGLS = False


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    """Run the Geno CLI and capture output."""
    return subprocess.run(
        [sys.executable, "-m", "geno", *args],
        capture_output=True,
        text=True,
        timeout=15,
    )


def test_source_overrides_do_not_require_reading_source_files(tmp_path, monkeypatch):
    main = tmp_path / "Main.geno"
    helper = tmp_path / "Helper.geno"
    main_source = "import Helper\nfunc main() -> Int\n  return helper(1)\nend func\n"
    helper_source = (
        "export func helper(x: Int) -> Int\n"
        "  example 1 -> 2\n  return x + 1\nend func\n"
    )
    main.write_text(main_source)
    helper.write_text(helper_source)
    (tmp_path / "geno.toml").write_text(
        'entrypoint = "Main"\nfiles = ["Main", "Helper"]\n'
    )
    original_read_text = Path.read_text

    def unreadable_source(path, *args, **kwargs):
        if path.suffix == ".geno":
            raise PermissionError("source file cannot be read")
        return original_read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", unreadable_source)
    context = resolve_project_context(
        tmp_path, source_overrides={main: main_source, helper: helper_source}
    )

    assert context.source == main_source
    assert context.module_sources["Helper"] == helper_source


@pytest.mark.parametrize("with_manifests", [False, True])
@pytest.mark.parametrize("import_style", ["unqualified", "qualified", "alias"])
def test_manifest_dependencies_preserve_private_modules_for_direct_files(
    tmp_path, with_manifests, import_style
):
    app, alpha_utils, beta_utils = write_dependency_private_collision_fixture(tmp_path)
    if import_style != "unqualified":
        for helper, entrypoint in ((alpha_utils, "Alpha"), (beta_utils, "Beta")):
            entry = helper.parent / f"{entrypoint}.geno"
            source = entry.read_text()
            namespace = "Local" if import_style == "alias" else "Utils"
            source = source.replace(
                f"return {entrypoint.lower()}_helper()",
                f"return {namespace}.{entrypoint.lower()}_helper()",
            )
            if import_style == "alias":
                source = source.replace("import Utils", "import Utils as Local")
            entry.write_text(source)
    if with_manifests:
        for helper, entrypoint in ((alpha_utils, "Alpha"), (beta_utils, "Beta")):
            (helper.parent / "geno.toml").write_text(
                f'entrypoint = "{entrypoint}"\nfiles = ["{entrypoint}", "Utils"]\n'
            )

    for path in (tmp_path, app):
        result = run_path(path)
        assert result.ok, result.diagnostics
        assert result.value == 12

    from geno.api import run
    from geno.lexer import Lexer
    from geno.module_resolver import resolve_modules
    from geno.parser import Parser

    source = app.read_text()
    program = Parser(Lexer(source, str(app)).tokenize()).parse_program()
    result = run(source, RunConfig(modules=resolve_modules(app, program)))
    assert result.ok, result.diagnostics
    assert result.value == 12


@pytest.mark.parametrize(
    "imports",
    [
        "/* import Util */ import Util",
        "import\n    Util",
        "import /* Util */ // Util\n    Util",
        "// page\x0cbreak and line\u2028separator\nimport Util",
        "import Util import Extra",
        "export import Util",
    ],
)
def test_dependency_imports_resolve_however_they_are_spelled(tmp_path, imports):
    package = tmp_path / "geno_modules" / "dep"
    package.mkdir(parents=True)
    helper = "export func {0}(x: Int) -> Int\n    example 1 -> 2\n    return x + 1\nend func\n"
    for path, source in {
        tmp_path / "geno.toml": 'entrypoint = "Main"\n'
        '[dependencies.dep]\ngit = "https://example.test/dep"\n',
        tmp_path / "Main.geno": "import Dep\n"
        "func main() -> Int\n    return f(1)\nend func\n",
        package / "Util.geno": helper.format("u"),
        package / "Extra.geno": helper.format("extra"),
        package / "Dep.geno": f"{imports}\n"
        + helper.format("f").replace("x + 1", "Util.u(x)"),
    }.items():
        path.write_text(source, encoding="utf-8")

    checked = check_path(str(tmp_path))
    assert checked.ok, checked.diagnostics
    result = run_path(str(tmp_path))
    assert result.ok, result.diagnostics
    assert result.value == 2


def _write_direct_file_fixture(tmp_path: Path) -> tuple[Path, Path, Path]:
    """Create a direct-file project with transitive sibling imports."""
    utils_file = tmp_path / "Utils.geno"
    format_file = tmp_path / "Format.geno"
    app_file = tmp_path / "App.geno"

    utils_file.write_text(
        "func double(x: Int) -> Int\n  example 2 -> 4\n  return x * 2\nend func\n"
    )
    format_file.write_text(
        "import Utils\n"
        "func boost(x: Int) -> Int\n"
        "  example 3 -> 8\n"
        "  return double(x) + 2\n"
        "end func\n"
    )
    app_file.write_text(
        "import Format\n"
        "func compute(x: Int) -> Int\n"
        "  example 5 -> 12\n"
        "  return boost(x)\n"
        "end func\n"
        '@untested("entry point")\n'
        "func main() -> Int\n"
        "  return compute(5)\n"
        "end func\n"
    )
    return app_file, format_file, utils_file


def _write_manifest_error_fixture(tmp_path: Path) -> tuple[Path, Path]:
    """Create a manifest project with an imported module type error."""
    (tmp_path / "geno.toml").write_text(
        'entrypoint = "App"\nfiles = ["App", "Utils"]\n'
    )
    utils_file = tmp_path / "Utils.geno"
    app_file = tmp_path / "App.geno"

    utils_file.write_text(
        '@untested("consistency fixture")\n'
        "func helper(x: Int) -> Int\n"
        '  return "oops"\n'
        "end func\n"
    )
    app_file.write_text(
        "import Utils\nfunc main() -> Int\n  return helper(1)\nend func\n"
    )
    return app_file, utils_file


def _write_manifest_explicit_file_fixture(
    tmp_path: Path, *, bad_scratch: bool = False
) -> tuple[Path, Path, Path]:
    """Create a manifest project with an explicit file outside the project graph."""
    (tmp_path / "geno.toml").write_text(
        'entrypoint = "App"\nfiles = ["App", "Helper"]\n'
    )
    app_file = tmp_path / "App.geno"
    helper_file = tmp_path / "Helper.geno"
    scratch_file = tmp_path / "Scratch.geno"

    app_file.write_text(
        '@untested("entry point helper")\n'
        "func app_only() -> Int\n"
        "  return 99\n"
        "end func\n"
        '@untested("entry point")\n'
        "func main() -> Int\n"
        "  return app_only()\n"
        "end func\n"
    )
    helper_file.write_text(
        "func bump(x: Int) -> Int\n  example 1 -> 2\n  return x + 1\nend func\n"
    )
    if bad_scratch:
        scratch_file.write_text(
            "import Helper\n"
            '@untested("scratch entry point")\n'
            "func main() -> Int\n"
            '  return "oops"\n'
            "end func\n"
        )
    else:
        scratch_file.write_text(
            "import Helper\n"
            '@untested("scratch helper")\n'
            "func scratch_only() -> Int\n"
            "  return bump(1)\n"
            "end func\n"
            '@untested("scratch entry point")\n'
            "func main() -> Int\n"
            "  return scratch_only()\n"
            "end func\n"
        )

    return app_file, helper_file, scratch_file


def _write_manifest_explicit_included_file_fixture(
    tmp_path: Path,
) -> tuple[Path, Path, Path]:
    """Create a manifest project where an explicitly requested file is listed."""
    (tmp_path / "geno.toml").write_text(
        'entrypoint = "App"\nfiles = ["App", "Helper", "Scratch"]\n'
    )
    app_file = tmp_path / "App.geno"
    helper_file = tmp_path / "Helper.geno"
    scratch_file = tmp_path / "Scratch.geno"

    app_file.write_text(
        '@untested("poisoned manifest entry point")\n'
        "func main() -> Int\n"
        '  return "oops"\n'
        "end func\n"
    )
    helper_file.write_text(
        "func bump(x: Int) -> Int\n  example 1 -> 2\n  return x + 1\nend func\n"
    )
    scratch_file.write_text(
        "import Helper\n"
        '@untested("scratch entry point")\n'
        "func main() -> Int\n"
        "  return bump(1)\n"
        "end func\n"
    )

    return app_file, helper_file, scratch_file


def _write_manifest_explicit_dependency_fixture(
    tmp_path: Path, *, nested: bool = False
) -> tuple[Path, Path, Path, Path]:
    """Create a manifest project with an explicit file importing a dependency."""
    (tmp_path / "geno.toml").write_text(
        'entrypoint = "App"\nfiles = ["App"]\n\n'
        '[dependencies.helper]\ngit = "https://example.com/helper.git"\n'
    )
    app_file = tmp_path / "App.geno"
    app_file.write_text(
        '@untested("manifest entry point")\nfunc main() -> Int\n  return 99\nend func\n'
    )

    dep_dir = tmp_path / "geno_modules" / "helper"
    dep_dir.mkdir(parents=True)
    dep_manifest = dep_dir / "geno.toml"
    dep_manifest.write_text('entrypoint = "Helper"\n')
    helper_file = dep_dir / "Helper.geno"
    helper_file.write_text(
        "export func bump(x: Int) -> Int\n  example 1 -> 2\n  return x + 1\nend func\n"
    )

    scratch_dir = tmp_path / "scratchpad" if nested else tmp_path
    scratch_dir.mkdir(parents=True, exist_ok=True)
    scratch_file = scratch_dir / "Scratch.geno"
    scratch_file.write_text(
        "import Helper\n"
        '@untested("scratch entry point")\n'
        "func main() -> Int\n"
        "  return bump(1)\n"
        "end func\n"
    )

    return helper_file, dep_manifest, scratch_file, tmp_path / "geno.toml"


def _write_overlay_redirect_fixture(
    tmp_path: Path,
) -> tuple[Path, Path, Path, Path, str, str]:
    """Create a direct-file project whose transitive import can be redirected."""
    app_file = tmp_path / "App.geno"
    utils_file = tmp_path / "Utils.geno"
    leaf_file = tmp_path / "Leaf.geno"
    alt_file = tmp_path / "Alt.geno"

    app_file.write_text(
        "import Utils\n"
        '@untested("entry point")\n'
        "func main() -> Int\n"
        "  return helper()\n"
        "end func\n"
    )
    utils_file.write_text(
        "import Leaf\n"
        "func helper() -> Int\n"
        "  example () -> 1\n"
        "  return selected()\n"
        "end func\n"
    )
    leaf_file.write_text(
        "export func selected() -> Int\n  example () -> 1\n  return 1\nend func\n"
    )
    alt_file.write_text(
        "export func selected() -> Int\n  example () -> 10\n  return 10\nend func\n"
    )

    overlay_utils = (
        "import Alt\n"
        "func helper() -> Int\n"
        "  example () -> 99\n"
        "  return selected()\n"
        "end func\n"
    )
    overlay_alt = (
        "export func selected() -> Int\n  example () -> 99\n  return 99\nend func\n"
    )
    return app_file, utils_file, leaf_file, alt_file, overlay_utils, overlay_alt


def _write_dependency_overlay_fixture(
    tmp_path: Path,
) -> tuple[Path, Path, Path, Path, str, str]:
    """Create a manifest project whose dependency can be overridden in memory."""
    (tmp_path / "geno.toml").write_text(
        'entrypoint = "App"\nfiles = ["App"]\n\n'
        '[dependencies.helper]\ngit = "https://example.com/helper.git"\n'
    )
    app_file = tmp_path / "App.geno"
    helper_dir = tmp_path / "geno_modules" / "helper"
    helper_dir.mkdir(parents=True)
    helper_file = helper_dir / "Helper.geno"
    leaf_file = helper_dir / "Leaf.geno"
    alt_file = helper_dir / "Alt.geno"

    app_file.write_text(
        "import Helper\n"
        '@untested("entry point")\n'
        "func main() -> Int\n"
        "  return helper()\n"
        "end func\n"
    )
    helper_file.write_text(
        "import Leaf\n"
        "func helper() -> Int\n"
        "  example () -> 1\n"
        "  return selected()\n"
        "end func\n"
    )
    leaf_file.write_text(
        "export func selected() -> Int\n  example () -> 1\n  return 1\nend func\n"
    )
    alt_file.write_text(
        "export func selected() -> Int\n  example () -> 10\n  return 10\nend func\n"
    )

    overlay_helper = (
        "import Alt\n"
        "func helper() -> Int\n"
        "  example () -> 99\n"
        "  return selected()\n"
        "end func\n"
    )
    overlay_alt = (
        "export func selected() -> Int\n  example () -> 99\n  return 99\nend func\n"
    )
    return app_file, helper_file, leaf_file, alt_file, overlay_helper, overlay_alt


def _write_dependency_same_stem_private_chain_fixture(
    tmp_path: Path,
) -> tuple[Path, Path, Path]:
    """Create an acyclic dependency chain with same-stem private modules."""
    (tmp_path / "geno.toml").write_text(
        'entrypoint = "App"\n'
        'files = ["App"]\n\n'
        "[dependencies.alpha]\n"
        'git = "https://example.com/alpha.git"\n\n'
        "[dependencies.beta]\n"
        'git = "https://example.com/beta.git"\n'
    )
    app_file = tmp_path / "App.geno"
    alpha_dir = tmp_path / "geno_modules" / "alpha"
    beta_dir = tmp_path / "geno_modules" / "beta"
    alpha_dir.mkdir(parents=True)
    beta_dir.mkdir(parents=True)

    app_file.write_text(
        "import Alpha\n"
        '@untested("entry point")\n'
        "func main() -> Int\n"
        "  return alpha_value()\n"
        "end func\n"
    )
    (alpha_dir / "Alpha.geno").write_text(
        "import Shared\n"
        "func alpha_value() -> Int\n"
        "  example () -> 2\n"
        "  return shared_value()\n"
        "end func\n"
    )
    alpha_shared = alpha_dir / "Shared.geno"
    alpha_shared.write_text(
        "import Beta\n"
        "func shared_value() -> Int\n"
        "  example () -> 2\n"
        "  return beta_value() + 1\n"
        "end func\n"
    )
    (beta_dir / "Beta.geno").write_text(
        "import Shared\n"
        "func beta_value() -> Int\n"
        "  example () -> 1\n"
        "  return beta_shared()\n"
        "end func\n"
    )
    beta_shared = beta_dir / "Shared.geno"
    beta_shared.write_text(
        "func beta_shared() -> Int\n  example () -> 1\n  return 1\nend func\n"
    )
    return app_file, alpha_shared, beta_shared


def _write_dependency_overlay_collision_fixture(
    tmp_path: Path,
) -> tuple[Path, Path, Path, Path, str, str]:
    """Create two dependencies with colliding private overlay candidates."""
    (tmp_path / "geno.toml").write_text(
        'entrypoint = "App"\n'
        'files = ["App"]\n\n'
        "[dependencies.alpha]\n"
        'git = "https://example.com/alpha.git"\n\n'
        "[dependencies.beta]\n"
        'git = "https://example.com/beta.git"\n'
    )
    app_file = tmp_path / "App.geno"
    alpha_dir = tmp_path / "geno_modules" / "alpha"
    beta_dir = tmp_path / "geno_modules" / "beta"
    alpha_dir.mkdir(parents=True)
    beta_dir.mkdir(parents=True)

    app_file.write_text(
        "import Alpha\n"
        "import Beta\n"
        '@untested("entry point")\n'
        "func main() -> Int\n"
        "  return alpha_value() + beta_value()\n"
        "end func\n"
    )
    (alpha_dir / "Alpha.geno").write_text(
        "import Helper\n"
        '@untested("overlay fixture")\n'
        "func alpha_value() -> Int\n"
        "  return alpha_helper()\n"
        "end func\n"
    )
    (alpha_dir / "Helper.geno").write_text(
        "import Leaf\n"
        "func alpha_helper() -> Int\n"
        "  example () -> 1\n"
        "  return alpha_selected()\n"
        "end func\n"
    )
    (alpha_dir / "Leaf.geno").write_text(
        "export func alpha_selected() -> Int\n  example () -> 1\n  return 1\nend func\n"
    )
    alpha_alt = alpha_dir / "Alt.geno"
    alpha_alt.write_text(
        "export func alpha_selected() -> Int\n"
        "  example () -> 40\n"
        "  return 40\n"
        "end func\n"
    )
    unused_file = alpha_dir / "Unused.geno"
    unused_file.write_text(
        "func unused_value() -> Int\n  example () -> 100\n  return 100\nend func\n"
    )

    (beta_dir / "Beta.geno").write_text(
        "import Alt\n"
        "func beta_value() -> Int\n"
        "  example () -> 2\n"
        "  return beta_selected()\n"
        "end func\n"
    )
    beta_alt = beta_dir / "Alt.geno"
    beta_alt.write_text(
        "export func beta_selected() -> Int\n  example () -> 2\n  return 2\nend func\n"
    )

    overlay_helper = (
        "import Alt\n"
        "func alpha_helper() -> Int\n"
        "  example () -> 41\n"
        "  return alpha_selected()\n"
        "end func\n"
    )
    overlay_alt = (
        "export func alpha_selected() -> Int\n"
        "  example () -> 41\n"
        "  return 41\n"
        "end func\n"
    )
    return (
        app_file,
        alpha_alt,
        beta_alt,
        unused_file,
        overlay_helper,
        overlay_alt,
    )


def _write_nested_dependency_overlay_ambiguity_fixture(
    tmp_path: Path,
) -> tuple[Path, Path, Path, Path, Path]:
    """Create unseen same-stem modules declared by nested dependency manifests."""
    (tmp_path / "geno.toml").write_text(
        'entrypoint = "App"\n'
        'files = ["App"]\n\n'
        "[dependencies.alpha]\n"
        'git = "https://example.com/alpha.git"\n\n'
        "[dependencies.beta]\n"
        'git = "https://example.com/beta.git"\n'
    )
    app_file = tmp_path / "App.geno"
    app_file.write_text(
        "import Alpha\n"
        "import Beta\n"
        '@untested("entry point")\n'
        "func main() -> Int\n"
        "  return alpha_value() + beta_value()\n"
        "end func\n"
    )

    alpha_dir = tmp_path / "geno_modules" / "alpha"
    alpha_src = alpha_dir / "src"
    alpha_src.mkdir(parents=True)
    (alpha_dir / "geno.toml").write_text(
        'entrypoint = "Core"\nfiles = ["Core", "src/Alt", "src/Shared"]\n'
    )
    alpha_entry = alpha_dir / "Core.geno"
    alpha_entry.write_text(
        "func alpha_value() -> Int\n  example () -> 1\n  return 1\nend func\n"
    )
    alpha_shared = alpha_src / "Shared.geno"
    alpha_shared.write_text(
        "func alpha_shared() -> Int\n  example () -> 10\n  return 10\nend func\n"
    )
    (alpha_src / "Alt.geno").write_text(
        "export func alpha_alt_value() -> Int\n"
        "  example () -> 10\n"
        "  return 10\n"
        "end func\n"
    )

    beta_dir = tmp_path / "geno_modules" / "beta"
    beta_lib = beta_dir / "lib"
    beta_lib.mkdir(parents=True)
    (beta_dir / "geno.toml").write_text(
        'entrypoint = "Start"\nfiles = ["Start", "lib/Shared"]\n'
    )
    beta_entry = beta_dir / "Start.geno"
    beta_entry.write_text(
        "func beta_value() -> Int\n  example () -> 2\n  return 2\nend func\n"
    )
    beta_shared = beta_lib / "Shared.geno"
    beta_shared.write_text(
        "func beta_shared() -> Int\n  example () -> 20\n  return 20\nend func\n"
    )
    return app_file, alpha_entry, beta_entry, alpha_shared, beta_shared


def _write_stdlib_overlay_fixture(
    tmp_path: Path,
) -> tuple[Path, Path, Path, str, str]:
    """Create a manifest project whose stdlib Math import can be overridden."""
    (tmp_path / "geno.toml").write_text(
        'entrypoint = "App"\nfiles = ["App", "Local"]\n'
    )
    app_file = tmp_path / "App.geno"
    local_file = tmp_path / "Local.geno"
    std_math_file = Path(__file__).resolve().parents[1] / "std" / "Math.geno"

    local_file.write_text(
        "func seed() -> Int\n  example () -> -5\n  return 0 - 5\nend func\n"
    )
    app_file.write_text(
        "import Local\n"
        "import Math\n"
        '@untested("entry point")\n'
        "func main() -> Int\n"
        "  return abs(seed())\n"
        "end func\n"
    )

    overlay_math = (
        "func abs(x: Int) -> Int\n  example -5 -> 42\n  return 42\nend func\n"
    )
    bad_overlay_math = (
        'func abs(x: Int) -> Int\n  example -5 -> 0\n  return "bad"\nend func\n'
    )
    return app_file, local_file, std_math_file, overlay_math, bad_overlay_math


class TestProjectResolutionConsistency:
    def test_direct_file_success_stays_consistent_across_surfaces(self, tmp_path):
        """Resolver-facing success surfaces agree on one direct-file fixture."""
        app_file, format_file, utils_file = _write_direct_file_fixture(tmp_path)

        project_context = resolve_project_context(app_file)
        file_context = resolve_file_context(app_file)

        expected_imports = {"Format", "Utils"}
        expected_modules = {"App", "Format", "Utils"}
        expected_paths = {
            str(app_file.resolve()),
            str(format_file.resolve()),
            str(utils_file.resolve()),
        }

        assert project_context.entrypoint == "App"
        assert file_context.module_name == "App"
        assert set(project_context.module_sources) == expected_imports
        assert set(file_context.module_sources) == expected_imports
        assert set(project_context.dependency_graph.sorted_modules) == expected_modules
        assert set(file_context.dependency_graph.sorted_modules) == expected_modules
        assert {
            rf.module_name for rf in project_context.project.files
        } == expected_modules

        project_modules, path_to_module = _load_project_module_index(app_file)
        assert set(project_modules) == expected_modules
        assert set(path_to_module) == expected_paths
        assert path_to_module[str(app_file.resolve())] == "App"
        assert path_to_module[str(format_file.resolve())] == "Format"
        assert path_to_module[str(utils_file.resolve())] == "Utils"

        check_result = check_path(str(app_file))
        assert check_result.ok is True

        run_result = run_path(str(app_file))
        assert run_result.ok is True
        assert run_result.value == 12

        cli_check = _run_cli("check", str(app_file))
        assert cli_check.returncode == 0
        assert "Type check passed" in cli_check.stdout
        assert "3 modules" in cli_check.stdout

        cli_run = _run_cli("run", str(app_file))
        # The embedding API above reports the raw 12; the CLI is a process
        # boundary, so the same result is its exit status (spec 4.1.1).
        assert cli_run.returncode == 12
        assert cli_run.stdout == ""

        suite = run_project_test_suite(app_file)
        assert suite.success is True
        assert suite.total == 3
        assert suite.passed == 3
        assert {Path(fr.path).resolve() for fr in suite.file_results} == {
            app_file.resolve(),
            format_file.resolve(),
            utils_file.resolve(),
        }

    def test_explicit_out_of_manifest_file_resolves_requested_module(self, tmp_path):
        """Explicit file paths should resolve the requested file, not the manifest entrypoint."""
        _app_file, helper_file, scratch_file = _write_manifest_explicit_file_fixture(
            tmp_path
        )

        project_context = resolve_project_context(scratch_file)
        file_context = resolve_file_context(scratch_file)

        assert project_context.entrypoint == "Scratch"
        assert project_context.entry_file.path.resolve() == scratch_file.resolve()
        assert project_context.source == scratch_file.read_text()
        assert file_context.module_name == "Scratch"
        assert set(project_context.module_sources) == {"Helper"}
        assert set(file_context.module_sources) == {"Helper"}
        assert set(project_context.dependency_graph.sorted_modules) == {
            "Helper",
            "Scratch",
        }
        assert set(file_context.dependency_graph.sorted_modules) == {
            "Helper",
            "Scratch",
        }
        assert {rf.module_name for rf in project_context.project.files} == {
            "Helper",
            "Scratch",
        }
        assert project_context.dependency_graph.file_map["Helper"].path.resolve() == (
            helper_file.resolve()
        )

    def test_explicit_out_of_manifest_file_stays_consistent_across_api_and_cli(
        self, tmp_path
    ):
        """API and CLI surfaces should keep targeting the explicitly requested file."""
        _app_file, _helper_file, scratch_file = _write_manifest_explicit_file_fixture(
            tmp_path
        )

        check_result = check_path(str(scratch_file))
        assert check_result.ok is True

        run_result = run_path(str(scratch_file))
        assert run_result.ok is True
        assert run_result.value == 2

        cli_check = _run_cli("check", str(scratch_file))
        assert cli_check.returncode == 0
        assert "Type check passed" in cli_check.stdout
        assert "Scratch.geno" in cli_check.stdout

        cli_run = _run_cli("run", str(scratch_file))
        assert cli_run.returncode == 2
        assert cli_run.stdout == ""

        output_file = tmp_path / "scratch.py"
        cli_compile = _run_cli("compile", str(scratch_file), "-o", str(output_file))
        assert cli_compile.returncode == 0
        compiled = output_file.read_text(encoding="utf-8")
        assert "def scratch_only" in compiled
        assert "def app_only" not in compiled

    def test_explicit_in_manifest_file_ignores_unrelated_manifest_siblings(
        self, tmp_path
    ):
        """Direct file requests should use the requested file's import closure."""
        app_file, _helper_file, scratch_file = (
            _write_manifest_explicit_included_file_fixture(tmp_path)
        )

        project_context = resolve_project_context(scratch_file)
        assert project_context.entrypoint == "Scratch"
        assert set(project_context.dependency_graph.sorted_modules) == {
            "Helper",
            "Scratch",
        }

        check_result = check_path(str(scratch_file))
        assert check_result.ok is True

        run_result = run_path(str(scratch_file))
        assert run_result.ok is True
        assert run_result.value == 2

        full_project_check = check_path(str(app_file))
        assert full_project_check.ok is False

    def test_explicit_out_of_manifest_file_type_errors_do_not_silently_check_app(
        self, tmp_path
    ):
        """Checking an explicit file should fail on that file's errors, not App.geno."""
        _app_file, _helper_file, scratch_file = _write_manifest_explicit_file_fixture(
            tmp_path,
            bad_scratch=True,
        )

        check_result = check_path(str(scratch_file))
        assert check_result.ok is False
        assert any(
            diag.location is not None
            and Path(diag.location.filename).resolve() == scratch_file.resolve()
            for diag in check_result.diagnostics
        )
        assert any(
            "String" in diag.message and "Int" in diag.message
            for diag in check_result.diagnostics
        )

        cli_check = _run_cli("check", str(scratch_file))
        assert cli_check.returncode != 0
        assert "Scratch.geno" in cli_check.stderr
        assert "String" in cli_check.stderr
        assert "Int" in cli_check.stderr

    def test_explicit_out_of_manifest_file_preserves_manifest_root_and_dependencies(
        self, tmp_path
    ):
        """Explicit files should keep manifest metadata needed by downstream tools."""
        helper_file, dep_manifest, scratch_file, project_manifest = (
            _write_manifest_explicit_dependency_fixture(tmp_path, nested=True)
        )

        project_context = resolve_project_context(scratch_file)

        assert project_context.entrypoint == "Scratch"
        assert project_context.project.root == tmp_path.resolve()
        assert project_context.project.dependencies == {
            "helper": dep_manifest.parent.resolve()
        }
        assert set(project_context.dependency_graph.sorted_modules) == {
            "Helper",
            "Scratch",
        }
        helper_path = project_context.dependency_graph.file_map["Helper"].path
        assert helper_path.name == "Helper.geno"
        assert helper_path.parent.name.lower() == "helper"
        assert helper_file.name == "Helper.geno"
        assert project_manifest.exists()

    def test_direct_file_dependency_private_same_stem_chain_is_not_a_cycle(
        self, tmp_path
    ):
        """Same-stem private modules in different packages should not collide."""
        app_file, alpha_shared, beta_shared = (
            _write_dependency_same_stem_private_chain_fixture(tmp_path)
        )

        project_context = resolve_project_context(app_file)

        shared_modules = [
            resolved
            for resolved in project_context.project.files
            if resolved.module_name == "Shared"
        ]
        assert {resolved.package_name for resolved in shared_modules} == {
            "alpha",
            "beta",
        }
        assert {resolved.path.resolve() for resolved in shared_modules} == {
            alpha_shared.resolve(),
            beta_shared.resolve(),
        }
        assert len({resolved.graph_key for resolved in shared_modules}) == 2

        run_result = run_path(str(app_file))
        assert run_result.ok is True
        assert run_result.value == 2

    def test_dependency_entry_overlay_reruns_amid_same_stem_collisions(self, tmp_path):
        """Name-keyed overlays keep working when private module names collide."""
        app_file, alpha_shared, _beta_shared = (
            _write_dependency_same_stem_private_chain_fixture(tmp_path)
        )
        overlay_alpha = (
            "import Shared\n"
            "func alpha_value() -> Int\n"
            "  example () -> 43\n"
            "  return shared_value() + 41\n"
            "end func\n"
        )

        overlay_run = run_path(
            str(app_file), RunConfig(modules={"Alpha": overlay_alpha})
        )
        assert overlay_run.ok is True
        assert overlay_run.value == 43

        overlay_check = check_path(str(app_file), modules={"Alpha": overlay_alpha})
        assert overlay_check.ok is True

        project_context = resolve_project_context(app_file)
        merged = project_context.merged_module_sources({"Alpha": overlay_alpha})
        assert merged is not None
        alpha_shared_key = next(
            graph_key
            for graph_key, resolved in (
                project_context.dependency_graph.file_map.items()
            )
            if resolved.path.resolve() == alpha_shared.resolve()
        )
        assert f"import {alpha_shared_key}" in merged["Alpha"]
        assert "import Shared\n" not in merged["Alpha"]

    def test_dependency_overlay_discovers_new_package_local_disk_import(self, tmp_path):
        """An overlay can redirect to an on-disk sibling outside the base closure."""
        (
            app_file,
            alpha_alt,
            _beta_alt,
            _unused_file,
            overlay_helper,
            _overlay_alt,
        ) = _write_dependency_overlay_collision_fixture(tmp_path)
        disk_redirect = overlay_helper.replace("41", "40")

        baseline = resolve_project_context(app_file)
        assert all(
            resolved.path.resolve() != alpha_alt.resolve()
            for resolved in baseline.dependency_graph.file_map.values()
        )

        result = run_path(
            str(app_file),
            RunConfig(modules={"Helper": disk_redirect}),
        )
        assert result.ok is True, result.diagnostics
        assert result.value == 42
        assert check_path(str(app_file), modules={"Helper": disk_redirect}).ok is True

        merged = baseline.merged_module_sources({"Helper": disk_redirect})
        assert merged is not None
        assert any(
            "alpha_selected" in source and "return 40" in source
            for source in merged.values()
        )
        assert not any("unused_value" in source for source in merged.values())

    def test_dependency_overlays_bind_imported_names_package_locally(self, tmp_path):
        """An unrelated dependency's same-stem module cannot steal an overlay."""
        (
            app_file,
            _alpha_alt,
            beta_alt,
            _unused_file,
            overlay_helper,
            overlay_alt,
        ) = _write_dependency_overlay_collision_fixture(tmp_path)
        overlays = {"Alt": overlay_alt, "Helper": overlay_helper}

        result = run_path(str(app_file), RunConfig(modules=overlays))
        assert result.ok is True, result.diagnostics
        assert result.value == 43
        assert check_path(str(app_file), modules=overlays).ok is True

        context = resolve_project_context(app_file)
        beta_alt_key = next(
            graph_key
            for graph_key, resolved in context.dependency_graph.file_map.items()
            if resolved.path.resolve() == beta_alt.resolve()
        )
        overlay_keys = context.overlay_graph_keys(overlays)
        alpha_alt_key = next(
            graph_key for graph_key, name in overlay_keys.items() if name == "Alt"
        )
        assert alpha_alt_key != beta_alt_key
        merged = context.merged_module_sources(overlays)
        assert merged is not None
        assert merged[alpha_alt_key] == overlay_alt
        assert "beta_selected" in merged[beta_alt_key]

    def test_package_local_overlay_beats_same_named_public_dependency(self, tmp_path):
        """Importer context outranks an exact public graph key with the same name."""
        app_file, *_ = _write_dependency_overlay_collision_fixture(tmp_path)
        manifest = tmp_path / "geno.toml"
        manifest.write_text(
            manifest.read_text()
            + "\n[dependencies.zeta]\n"
            + 'git = "https://example.com/zeta.git"\n'
        )

        zeta_dir = tmp_path / "geno_modules" / "zeta"
        zeta_dir.mkdir()
        public_zeta = zeta_dir / "Zeta.geno"
        public_zeta_source = (
            "func zeta_value() -> Int\n  example () -> 3\n  return 3\nend func\n"
        )
        public_zeta.write_text(public_zeta_source)
        (tmp_path / "geno_modules" / "alpha" / "Zeta.geno").write_text(
            "export func alpha_selected() -> Int\n"
            "  example () -> 40\n"
            "  return 40\n"
            "end func\n"
        )
        app_file.write_text(
            "import Alpha\n"
            "import Beta\n"
            "import Zeta\n"
            '@untested("entry point")\n'
            "func main() -> Int\n"
            "  return alpha_value() + beta_value() + zeta_value()\n"
            "end func\n"
        )
        overlay_helper = (
            "import Zeta\n"
            "func alpha_helper() -> Int\n"
            "  example () -> 41\n"
            "  return alpha_selected()\n"
            "end func\n"
        )
        overlay_zeta = (
            "export func alpha_selected() -> Int\n"
            "  example () -> 41\n"
            "  return 41\n"
            "end func\n"
        )
        overlays = {"Helper": overlay_helper, "Zeta": overlay_zeta}

        result = run_path(str(app_file), RunConfig(modules=overlays))
        assert result.ok is True, result.diagnostics
        assert result.value == 46

        context = resolve_project_context(app_file)
        assert context.dependency_graph.file_map["Zeta"].path == public_zeta
        overlay_keys = context.overlay_graph_keys(overlays)
        private_zeta_key = next(
            graph_key for graph_key, name in overlay_keys.items() if name == "Zeta"
        )
        assert private_zeta_key != "Zeta"
        merged = context.merged_module_sources(overlays)
        assert merged is not None
        assert merged[private_zeta_key] == overlay_zeta
        assert merged["Zeta"] == public_zeta_source

        public_overlay = (
            "func zeta_value() -> Int\n  example () -> 30\n  return 30\nend func\n"
        )
        public_result = run_path(
            str(app_file),
            RunConfig(modules={"Zeta": public_overlay}),
        )
        assert public_result.ok is True, public_result.diagnostics
        assert public_result.value == 33
        assert context.overlay_graph_keys({"Zeta": public_overlay}) == {"Zeta": "Zeta"}

    def test_dependency_overlay_discovers_nested_manifest_module(self, tmp_path):
        """File-path overlays resolve newly imported nested package modules."""
        app_file, _alpha_entry, _beta_entry, alpha_shared, _beta_shared = (
            _write_nested_dependency_overlay_ambiguity_fixture(tmp_path)
        )
        alpha_alt = alpha_shared.parent / "Alt.geno"
        overlay_alpha = (
            "import Alt\n"
            "func alpha_value() -> Int\n"
            "  example () -> 10\n"
            "  return alpha_alt_value()\n"
            "end func\n"
        )

        baseline = resolve_project_context(app_file)
        assert all(
            resolved.path.resolve() != alpha_alt.resolve()
            for resolved in baseline.dependency_graph.file_map.values()
        )

        result = run_path(
            str(app_file),
            RunConfig(modules={"Alpha": overlay_alpha}),
        )
        assert result.ok is True, result.diagnostics
        assert result.value == 12

        merged = baseline.merged_module_sources({"Alpha": overlay_alpha})
        assert merged is not None
        assert any("alpha_alt_value" in source for source in merged.values())
        assert not any("alpha_shared" in source for source in merged.values())

        alpha_alt.write_text(
            "export func alpha_alt_value() -> Int\n"
            "  example () -> 10\n"
            '  return "bad"\n'
            "end func\n"
        )
        bad_check = check_path(str(app_file), modules={"Alpha": overlay_alpha})
        assert bad_check.ok is False
        assert any(
            diagnostic.location is not None
            and Path(diagnostic.location.filename).resolve() == alpha_alt.resolve()
            for diagnostic in bad_check.diagnostics
        )
        assert not any(
            diagnostic.location is not None
            and "GenoDep" in diagnostic.location.filename
            for diagnostic in bad_check.diagnostics
        )

    def test_ambiguous_private_overlay_name_reports_package_candidates(self, tmp_path):
        """A context-free same-stem overlay fails clearly instead of doing nothing."""
        app_file, alpha_entry, beta_entry, alpha_shared, beta_shared = (
            _write_nested_dependency_overlay_ambiguity_fixture(tmp_path)
        )
        context = resolve_project_context(app_file)
        assert context.dependency_graph.file_map["Alpha"].path == alpha_entry
        assert context.dependency_graph.file_map["Beta"].path == beta_entry
        assert all(
            resolved.module_name != "Shared"
            for resolved in context.dependency_graph.file_map.values()
        )
        overlay_shared = (
            "func shared_value() -> Int\n  example () -> 9\n  return 9\nend func\n"
        )

        with pytest.raises(ProjectResolutionError) as exc_info:
            context.merged_module_sources({"Shared": overlay_shared})

        message = str(exc_info.value)
        assert "Overlay module 'Shared' is ambiguous" in message
        assert "dependency package 'alpha'" in message
        assert "dependency package 'beta'" in message
        assert str(alpha_shared) in message
        assert str(beta_shared) in message
        assert "package's local context" in message

    def test_dependency_private_overlay_diagnostics_use_user_facing_names(
        self, tmp_path
    ):
        """A bad overlay of a dependency-private module reports its plain name."""
        app_file, _helper, _leaf, _alt, _overlay_helper, _overlay_alt = (
            _write_dependency_overlay_fixture(tmp_path)
        )
        bad_overlay_leaf = (
            "export func selected() -> Int\n"
            "  example () -> 0\n"
            '  return "bad"\n'
            "end func\n"
        )

        overlay_check = check_path(str(app_file), modules={"Leaf": bad_overlay_leaf})
        assert overlay_check.ok is False
        assert any(
            diag.location is not None and diag.location.filename == "<module:Leaf>"
            for diag in overlay_check.diagnostics
        )
        assert not any(
            diag.location is not None and "GenoDep" in diag.location.filename
            for diag in overlay_check.diagnostics
        )

    def test_watch_includes_dependency_manifest_for_explicit_out_of_manifest_file(
        self, tmp_path
    ):
        """Watch mode should still observe dependency manifests for explicit files."""
        _helper_file, dep_manifest, scratch_file, project_manifest = (
            _write_manifest_explicit_dependency_fixture(tmp_path)
        )

        watched = {path.resolve() for path in _resolve_watch_files(scratch_file)}

        assert scratch_file.resolve() in watched
        assert project_manifest.resolve() in watched
        assert dep_manifest.resolve() in watched

    @pytest.mark.skipif(not HAS_PYGLS, reason="pygls not installed")
    def test_imported_type_error_stays_consistent_across_api_cli_and_lsp(
        self, tmp_path, monkeypatch
    ):
        """Imported-module type errors are surfaced consistently."""
        app_file, utils_file = _write_manifest_error_fixture(tmp_path)

        check_result = check_path(str(app_file))
        assert check_result.ok is False
        assert any(
            diag.location is not None
            and Path(diag.location.filename).resolve() == utils_file.resolve()
            for diag in check_result.diagnostics
        )
        assert any(
            "String" in diag.message and "Int" in diag.message
            for diag in check_result.diagnostics
        )

        cli_check = _run_cli("check", str(app_file))
        assert cli_check.returncode != 0
        assert "Utils.geno" in cli_check.stderr
        assert "String" in cli_check.stderr
        assert "Int" in cli_check.stderr

        server = create_server()
        server.lsp._workspace = Workspace(
            None,
            sync_kind=types.TextDocumentSyncKind.Full,
        )
        published: list[tuple[str, list[types.Diagnostic]]] = []
        monkeypatch.setattr(
            server,
            "publish_diagnostics",
            lambda uri, diags: published.append((uri, list(diags))),
        )

        did_open = server.lsp._get_handler(types.TEXT_DOCUMENT_DID_OPEN)
        did_open(
            types.DidOpenTextDocumentParams(
                text_document=types.TextDocumentItem(
                    uri=app_file.as_uri(),
                    language_id="geno",
                    version=1,
                    text=app_file.read_text(),
                )
            )
        )

        latest = {uri: diags for uri, diags in published}
        assert latest[app_file.as_uri()] == []
        assert latest[utils_file.as_uri()]
        assert any(
            "String" in diag.message and "Int" in diag.message
            for diag in latest[utils_file.as_uri()]
        )

    @pytest.mark.skipif(not HAS_PYGLS, reason="pygls not installed")
    def test_overlay_redirects_transitive_imports_consistently_for_api_and_lsp(
        self, tmp_path, monkeypatch
    ):
        """In-memory overlays can redirect a transitive import on both surfaces."""
        (
            app_file,
            utils_file,
            _leaf_file,
            alt_file,
            overlay_utils,
            overlay_alt,
        ) = _write_overlay_redirect_fixture(tmp_path)

        baseline = resolve_project_context(app_file)
        assert set(baseline.dependency_graph.sorted_modules) == {"App", "Utils", "Leaf"}

        baseline_run = run_path(str(app_file))
        assert baseline_run.ok is True
        assert baseline_run.value == 1

        overlay_modules = {
            "Utils": overlay_utils,
            "Alt": overlay_alt,
        }
        overlay_run = run_path(str(app_file), RunConfig(modules=overlay_modules))
        assert overlay_run.ok is True
        assert overlay_run.value == 99

        overlay_check = check_path(str(app_file), modules=overlay_modules)
        assert overlay_check.ok is True

        modules, path_to_module = _load_project_module_index(
            app_file,
            source_overrides={
                utils_file: overlay_utils,
                alt_file: overlay_alt,
            },
        )
        assert set(modules) == {"App", "Utils", "Alt"}
        assert "Leaf" not in modules
        assert path_to_module[str(alt_file.resolve())] == "Alt"
        assert "selected" in modules["Alt"][2]

        server = create_server()
        server.lsp._workspace = Workspace(
            None,
            sync_kind=types.TextDocumentSyncKind.Full,
        )
        published: list[tuple[str, list[types.Diagnostic]]] = []
        monkeypatch.setattr(
            server,
            "publish_diagnostics",
            lambda uri, diags: published.append((uri, list(diags))),
        )
        did_open = server.lsp._get_handler(types.TEXT_DOCUMENT_DID_OPEN)

        did_open(
            types.DidOpenTextDocumentParams(
                text_document=types.TextDocumentItem(
                    uri=app_file.as_uri(),
                    language_id="geno",
                    version=1,
                    text=app_file.read_text(),
                )
            )
        )
        did_open(
            types.DidOpenTextDocumentParams(
                text_document=types.TextDocumentItem(
                    uri=utils_file.as_uri(),
                    language_id="geno",
                    version=1,
                    text=overlay_utils,
                )
            )
        )
        did_open(
            types.DidOpenTextDocumentParams(
                text_document=types.TextDocumentItem(
                    uri=alt_file.as_uri(),
                    language_id="geno",
                    version=1,
                    text=overlay_alt,
                )
            )
        )

        latest = {uri: diags for uri, diags in published}
        assert latest[app_file.as_uri()] == []

    @pytest.mark.skipif(not HAS_PYGLS, reason="pygls not installed")
    @pytest.mark.parametrize("watched_refresh", [False, True])
    def test_overlay_type_errors_stay_consistent_between_api_and_lsp(
        self, tmp_path, monkeypatch, watched_refresh
    ):
        """Overlay-introduced transitive type errors surface on both API and LSP."""
        (
            app_file,
            utils_file,
            _leaf_file,
            alt_file,
            overlay_utils,
            _overlay_alt,
        ) = _write_overlay_redirect_fixture(tmp_path)
        bad_overlay_alt = (
            "export func selected() -> Int\n"
            "  example () -> 0\n"
            '  return "bad"\n'
            "end func\n"
        )

        overlay_modules = {
            "Utils": overlay_utils,
            "Alt": bad_overlay_alt,
        }
        overlay_check = check_path(str(app_file), modules=overlay_modules)
        assert overlay_check.ok is False
        assert any(
            diag.location is not None and diag.location.filename == "<module:Alt>"
            for diag in overlay_check.diagnostics
        )
        assert any(
            "String" in diag.message and "Int" in diag.message
            for diag in overlay_check.diagnostics
        )

        server = create_server()
        server.lsp._workspace = Workspace(
            None,
            sync_kind=types.TextDocumentSyncKind.Full,
        )
        published: list[tuple[str, list[types.Diagnostic]]] = []
        monkeypatch.setattr(
            server,
            "publish_diagnostics",
            lambda uri, diags: published.append((uri, list(diags))),
        )
        did_open = server.lsp._get_handler(types.TEXT_DOCUMENT_DID_OPEN)

        did_open(
            types.DidOpenTextDocumentParams(
                text_document=types.TextDocumentItem(
                    uri=app_file.as_uri(),
                    language_id="geno",
                    version=1,
                    text=app_file.read_text(),
                )
            )
        )
        did_open(
            types.DidOpenTextDocumentParams(
                text_document=types.TextDocumentItem(
                    uri=utils_file.as_uri(),
                    language_id="geno",
                    version=1,
                    text=overlay_utils,
                )
            )
        )
        did_open(
            types.DidOpenTextDocumentParams(
                text_document=types.TextDocumentItem(
                    uri=alt_file.as_uri(),
                    language_id="geno",
                    version=1,
                    text=bad_overlay_alt,
                )
            )
        )

        if watched_refresh:
            changed = server.lsp._get_handler(types.WORKSPACE_DID_CHANGE_WATCHED_FILES)
            changed(
                types.DidChangeWatchedFilesParams(
                    changes=[
                        types.FileEvent(
                            uri=alt_file.as_uri(), type=types.FileChangeType.Changed
                        )
                    ]
                )
            )

        # The API locates the error in Alt; the LSP shows it in that file.
        latest = {uri: diags for uri, diags in published}
        [diag] = latest[alt_file.as_uri()]
        assert "String" in diag.message and "Int" in diag.message
        assert diag.range.start.line == 2
        assert latest[app_file.as_uri()] == []

    @pytest.mark.skipif(not HAS_PYGLS, reason="pygls not installed")
    def test_local_dependency_name_collisions_fail_consistently_across_surfaces(
        self, tmp_path, monkeypatch
    ):
        """Local-vs-dependency name collisions surface uniformly."""
        app_file, _local_utils_file, _dep_utils_file = (
            write_dependency_collision_fixture(tmp_path)
        )

        with pytest.raises(ProjectGraphError, match=r"Module name collision.*Utils"):
            resolve_project_context(app_file)

        check_result = check_path(str(app_file))
        assert check_result.ok is False
        assert any(
            "Module name collision" in diag.message and "Utils" in diag.message
            for diag in check_result.diagnostics
        )

        cli_check = _run_cli("check", str(app_file))
        assert cli_check.returncode != 0
        assert "collision" in cli_check.stderr.lower()
        assert "Utils" in cli_check.stderr

        run_result = run_path(str(app_file))
        assert run_result.ok is False
        assert any(
            "Module name collision" in diag.message and "Utils" in diag.message
            for diag in run_result.diagnostics
        )

        suite = run_project_test_suite(tmp_path)
        assert suite.success is False
        assert suite.errors == 1
        assert suite.file_results[0].error is not None
        assert "Module name collision" in suite.file_results[0].error

        cli_test = _run_cli("test", str(tmp_path))
        assert cli_test.returncode != 0
        assert "Module name collision" in (cli_test.stdout + cli_test.stderr)

        server = create_server()
        server.lsp._workspace = Workspace(
            None,
            sync_kind=types.TextDocumentSyncKind.Full,
        )
        published: list[tuple[str, list[types.Diagnostic]]] = []
        monkeypatch.setattr(
            server,
            "publish_diagnostics",
            lambda uri, diags: published.append((uri, list(diags))),
        )

        did_open = server.lsp._get_handler(types.TEXT_DOCUMENT_DID_OPEN)
        did_open(
            types.DidOpenTextDocumentParams(
                text_document=types.TextDocumentItem(
                    uri=app_file.as_uri(),
                    language_id="geno",
                    version=1,
                    text=app_file.read_text(),
                )
            )
        )

        latest = {uri: diags for uri, diags in published}
        assert latest[app_file.as_uri()]
        assert any(
            "Module name collision" in diag.message and "Utils" in diag.message
            for diag in latest[app_file.as_uri()]
        )

    @pytest.mark.skipif(not HAS_PYGLS, reason="pygls not installed")
    def test_dependency_overlays_redirect_transitive_imports_consistently(
        self, tmp_path, monkeypatch
    ):
        """Dependency overlays override on-disk dependency modules consistently."""
        (
            app_file,
            helper_file,
            leaf_file,
            alt_file,
            overlay_helper,
            overlay_alt,
        ) = _write_dependency_overlay_fixture(tmp_path)

        baseline_run = run_path(str(app_file))
        assert baseline_run.ok is True
        assert baseline_run.value == 1

        overlay_modules = {
            "Helper": overlay_helper,
            "Alt": overlay_alt,
        }
        overlay_run = run_path(str(app_file), RunConfig(modules=overlay_modules))
        assert overlay_run.ok is True
        assert overlay_run.value == 99

        overlay_check = check_path(str(app_file), modules=overlay_modules)
        assert overlay_check.ok is True

        overlay_context = resolve_project_context(
            app_file,
            source_overrides={
                helper_file: overlay_helper,
                alt_file: overlay_alt,
            },
        )
        assert overlay_context.module_sources["Helper"] == overlay_helper
        assert overlay_context.module_sources["Alt"] == overlay_alt
        assert overlay_context.module_sources["Leaf"] == leaf_file.read_text()

        root_modules, root_path_to_module = _load_project_module_index(
            app_file,
            source_overrides={
                helper_file: overlay_helper,
                alt_file: overlay_alt,
            },
        )
        assert root_path_to_module[str(helper_file.resolve())] == "Helper"
        assert "helper" in root_modules["Helper"][2]
        assert "Alt" not in root_modules

        dependency_modules, dependency_path_to_module = _load_project_module_index(
            helper_file,
            source_overrides={
                helper_file: overlay_helper,
                alt_file: overlay_alt,
            },
        )
        assert dependency_path_to_module[str(alt_file.resolve())] == "Alt"
        assert "selected" in dependency_modules["Alt"][2]

        server = create_server()
        server.lsp._workspace = Workspace(
            None,
            sync_kind=types.TextDocumentSyncKind.Full,
        )
        published: list[tuple[str, list[types.Diagnostic]]] = []
        monkeypatch.setattr(
            server,
            "publish_diagnostics",
            lambda uri, diags: published.append((uri, list(diags))),
        )
        did_open = server.lsp._get_handler(types.TEXT_DOCUMENT_DID_OPEN)

        did_open(
            types.DidOpenTextDocumentParams(
                text_document=types.TextDocumentItem(
                    uri=app_file.as_uri(),
                    language_id="geno",
                    version=1,
                    text=app_file.read_text(),
                )
            )
        )
        did_open(
            types.DidOpenTextDocumentParams(
                text_document=types.TextDocumentItem(
                    uri=helper_file.as_uri(),
                    language_id="geno",
                    version=1,
                    text=overlay_helper,
                )
            )
        )
        did_open(
            types.DidOpenTextDocumentParams(
                text_document=types.TextDocumentItem(
                    uri=alt_file.as_uri(),
                    language_id="geno",
                    version=1,
                    text=overlay_alt,
                )
            )
        )

        latest = {uri: diags for uri, diags in published}
        assert latest[app_file.as_uri()] == []

    @pytest.mark.skipif(not HAS_PYGLS, reason="pygls not installed")
    def test_dependency_overlay_type_errors_stay_consistent_between_api_and_lsp(
        self, tmp_path, monkeypatch
    ):
        """Dependency overlay type errors surface on both API and LSP."""
        (
            app_file,
            helper_file,
            _leaf_file,
            alt_file,
            overlay_helper,
            _overlay_alt,
        ) = _write_dependency_overlay_fixture(tmp_path)
        bad_overlay_alt = (
            "export func selected() -> Int\n"
            "  example () -> 0\n"
            '  return "bad"\n'
            "end func\n"
        )

        overlay_modules = {
            "Helper": overlay_helper,
            "Alt": bad_overlay_alt,
        }
        overlay_check = check_path(str(app_file), modules=overlay_modules)
        assert overlay_check.ok is False
        assert any(
            diag.location is not None and diag.location.filename == "<module:Alt>"
            for diag in overlay_check.diagnostics
        )
        assert any(
            "String" in diag.message and "Int" in diag.message
            for diag in overlay_check.diagnostics
        )

        server = create_server()
        server.lsp._workspace = Workspace(
            None,
            sync_kind=types.TextDocumentSyncKind.Full,
        )
        published: list[tuple[str, list[types.Diagnostic]]] = []
        monkeypatch.setattr(
            server,
            "publish_diagnostics",
            lambda uri, diags: published.append((uri, list(diags))),
        )
        did_open = server.lsp._get_handler(types.TEXT_DOCUMENT_DID_OPEN)

        did_open(
            types.DidOpenTextDocumentParams(
                text_document=types.TextDocumentItem(
                    uri=app_file.as_uri(),
                    language_id="geno",
                    version=1,
                    text=app_file.read_text(),
                )
            )
        )
        did_open(
            types.DidOpenTextDocumentParams(
                text_document=types.TextDocumentItem(
                    uri=helper_file.as_uri(),
                    language_id="geno",
                    version=1,
                    text=overlay_helper,
                )
            )
        )
        did_open(
            types.DidOpenTextDocumentParams(
                text_document=types.TextDocumentItem(
                    uri=alt_file.as_uri(),
                    language_id="geno",
                    version=1,
                    text=bad_overlay_alt,
                )
            )
        )

        latest = {uri: diags for uri, diags in published}
        assert latest[app_file.as_uri()] == []
        assert latest[alt_file.as_uri()]
        assert any(
            "String" in diag.message and "Int" in diag.message
            for diag in latest[alt_file.as_uri()]
        )

    @pytest.mark.skipif(not HAS_PYGLS, reason="pygls not installed")
    def test_stdlib_overlays_redirect_imports_consistently_for_api_and_lsp(
        self, tmp_path, monkeypatch
    ):
        """Explicit overlays can replace stdlib modules consistently."""
        (
            app_file,
            _local_file,
            std_math_file,
            overlay_math,
            _bad_overlay_math,
        ) = _write_stdlib_overlay_fixture(tmp_path)

        baseline_run = run_path(str(app_file))
        assert baseline_run.ok is True
        assert baseline_run.value == 5

        overlay_modules = {"Math": overlay_math}
        overlay_run = run_path(str(app_file), RunConfig(modules=overlay_modules))
        assert overlay_run.ok is True
        assert overlay_run.value == 42

        overlay_check = check_path(str(app_file), modules=overlay_modules)
        assert overlay_check.ok is True

        overlay_context = resolve_project_context(
            app_file,
            source_overrides={std_math_file: overlay_math},
        )
        assert overlay_context.module_sources["Math"] == overlay_math

        modules, path_to_module = _load_project_module_index(
            app_file,
            source_overrides={std_math_file: overlay_math},
        )
        assert path_to_module[str(std_math_file.resolve())] == "Math"
        assert "abs" in modules["Math"][2]

        server = create_server()
        server.lsp._workspace = Workspace(
            None,
            sync_kind=types.TextDocumentSyncKind.Full,
        )
        published: list[tuple[str, list[types.Diagnostic]]] = []
        monkeypatch.setattr(
            server,
            "publish_diagnostics",
            lambda uri, diags: published.append((uri, list(diags))),
        )
        did_open = server.lsp._get_handler(types.TEXT_DOCUMENT_DID_OPEN)

        did_open(
            types.DidOpenTextDocumentParams(
                text_document=types.TextDocumentItem(
                    uri=app_file.as_uri(),
                    language_id="geno",
                    version=1,
                    text=app_file.read_text(),
                )
            )
        )
        did_open(
            types.DidOpenTextDocumentParams(
                text_document=types.TextDocumentItem(
                    uri=std_math_file.as_uri(),
                    language_id="geno",
                    version=1,
                    text=overlay_math,
                )
            )
        )

        latest = {uri: diags for uri, diags in published}
        assert latest[app_file.as_uri()] == []

    @pytest.mark.skipif(not HAS_PYGLS, reason="pygls not installed")
    def test_stdlib_overlay_type_errors_stay_consistent_between_api_and_lsp(
        self, tmp_path, monkeypatch
    ):
        """Stdlib overlay type errors surface on both API and LSP."""
        (
            app_file,
            _local_file,
            std_math_file,
            _overlay_math,
            bad_overlay_math,
        ) = _write_stdlib_overlay_fixture(tmp_path)

        overlay_check = check_path(str(app_file), modules={"Math": bad_overlay_math})
        assert overlay_check.ok is False
        assert any(
            diag.location is not None and diag.location.filename == "<module:Math>"
            for diag in overlay_check.diagnostics
        )
        assert any(
            "String" in diag.message and "Int" in diag.message
            for diag in overlay_check.diagnostics
        )

        server = create_server()
        server.lsp._workspace = Workspace(
            None,
            sync_kind=types.TextDocumentSyncKind.Full,
        )
        published: list[tuple[str, list[types.Diagnostic]]] = []
        monkeypatch.setattr(
            server,
            "publish_diagnostics",
            lambda uri, diags: published.append((uri, list(diags))),
        )
        did_open = server.lsp._get_handler(types.TEXT_DOCUMENT_DID_OPEN)

        did_open(
            types.DidOpenTextDocumentParams(
                text_document=types.TextDocumentItem(
                    uri=app_file.as_uri(),
                    language_id="geno",
                    version=1,
                    text=app_file.read_text(),
                )
            )
        )
        did_open(
            types.DidOpenTextDocumentParams(
                text_document=types.TextDocumentItem(
                    uri=std_math_file.as_uri(),
                    language_id="geno",
                    version=1,
                    text=bad_overlay_math,
                )
            )
        )

        latest = {uri: diags for uri, diags in published}
        assert latest[app_file.as_uri()] == []
        assert latest[std_math_file.as_uri()]
        assert any(
            "String" in diag.message and "Int" in diag.message
            for diag in latest[std_math_file.as_uri()]
        )


APP_MATH = (
    "export func sqrt(x: Float) -> Float\n"
    "    example 16.0 -> 8.0\n"
    "    return x / 2.0\n"
    "end func\n"
)


def _write_package_project(
    root: Path, packages: dict[str, dict[str, str]], **modules: str
) -> Path:
    """Write an application with installed packages; return its Main.geno."""
    manifest = 'entrypoint = "Main"\n'
    for package, files in packages.items():
        manifest += f'[dependencies.{package}]\ngit = "https://example.test/x"\n'
        directory = root / "geno_modules" / package
        directory.mkdir(parents=True)
        for name, source in files.items():
            (directory / name).write_text(source, encoding="utf-8")
    (root / "geno.toml").write_text(manifest, encoding="utf-8")
    for name, source in modules.items():
        (root / f"{name}.geno").write_text(source, encoding="utf-8")
    return root / "Main.geno"


def _vec_kit(imported: str, call: str, result: str) -> str:
    return (
        f"import {imported}\n"
        "export func norm(x: Float, y: Float) -> Float\n"
        f"    example 3.0, 4.0 -> {result}\n"
        f"    return {imported}.{call}\n"
        "end func\n"
    )


def _printed_on_every_lane(root: Path, capsys, *, repl: bool = True) -> set[str]:
    """Everything the program prints, over the ways to run a project.

    *repl* includes the import lookup of the REPL, which runs the source of
    the entry module as it is."""
    from geno.api import run
    from geno.cli.build import bundle_project
    from geno.module_resolver import resolve_modules

    main = root / "Main.geno"
    config = RunConfig(capabilities={"print"})
    printed: set[str] = set()

    def note(result) -> None:
        assert result.ok, result.diagnostics
        printed.add(result.output.strip())

    for path in (root, main):
        checked = check_path(str(path))
        assert checked.ok, checked.diagnostics
        note(run_path(str(path), config))
        for flags in ([], ["--unsafe"]):
            completed = _run_cli("run", *flags, str(path))
            assert completed.returncode == 0, completed.stderr
            printed.add(completed.stdout.strip())
        graph = resolve_project_context(path).dependency_graph
        TypeChecker().check_project_graph(graph)
        for completed in (
            run_python_code(
                Compiler().compile_project(graph),
                python_executable=sys.executable,
                args=["--cap", "print"],
            ),
            run_node_code(JSCompiler().compile_project(graph), args=["--cap", "print"]),
        ):
            assert completed.returncode == 0, completed.stderr
            printed.add(completed.stdout.strip())

    source = main.read_text(encoding="utf-8")
    if repl:
        program = Parser(Lexer(source, str(main)).tokenize(), source).parse_program()
        modules = resolve_modules(main, program)
        note(run(source, config=RunConfig(modules=modules, capabilities={"print"})))
    bundle_project(str(root / "geno.toml"))
    bundle = json.loads(capsys.readouterr().out)
    entry = bundle["modules"].pop(bundle["entrypoint"])
    config = RunConfig(modules=bundle["modules"], capabilities={"print"})
    note(run(entry, config=config))

    result = run_project_test_suite(root)
    assert result.success, result
    return printed


class TestPackageImportScope:
    """A package's imports never reach the application's modules."""

    @pytest.mark.parametrize("app_imports_it", [False, True])
    def test_application_module_does_not_replace_a_standard_module(
        self, tmp_path, capsys, app_imports_it
    ):
        own = ("import Math\n", "    print(Math.sqrt(16.0))\n")
        _write_package_project(
            tmp_path,
            {
                "vec-kit": {
                    "VecKit.geno": _vec_kit("Math", "sqrt(x * x + y * y)", "5.0")
                }
            },
            Main="import VecKit\n"
            + (own[0] if app_imports_it else "")
            + "func main() -> Unit\n    print(norm(3.0, 4.0))\n"
            + (own[1] if app_imports_it else "")
            + "end func\n",
            Math=APP_MATH,
        )

        expected = "5.0\n8.0" if app_imports_it else "5.0"
        assert _printed_on_every_lane(tmp_path, capsys) == {expected}

    @pytest.mark.parametrize("declared", [False, True])
    def test_only_a_declared_package_replaces_a_standard_module(
        self, tmp_path, capsys, declared
    ):
        manifest = 'entrypoint = "VecKit"\n'
        if declared:
            manifest += '[dependencies.math]\ngit = "https://example.test/x"\n'
        norm = _vec_kit("Math", "sqrt(x * x + y * y)", "12.5" if declared else "5.0")
        _write_package_project(
            tmp_path,
            {
                "vec-kit": {"geno.toml": manifest, "VecKit.geno": norm},
                "math": {"Math.geno": APP_MATH},
            },
            Main="import VecKit\nimport Math\n"
            "func main() -> Unit\n"
            "    print(norm(3.0, 4.0))\n    print(Math.sqrt(16.0))\nend func\n",
        )

        expected = "12.5\n8.0" if declared else "5.0\n8.0"
        assert _printed_on_every_lane(tmp_path, capsys) == {expected}

    def test_undeclared_package_is_still_found(self, tmp_path, capsys):
        settings = APP_MATH.replace("sqrt", "half")
        _write_package_project(
            tmp_path,
            {
                "vec-kit": {"VecKit.geno": _vec_kit("Settings", "half(x + y)", "3.5")},
                "settings": {"Settings.geno": settings},
            },
            Main="import VecKit\n"
            "func main() -> Unit\n    print(norm(3.0, 4.0))\nend func\n",
        )

        assert _printed_on_every_lane(tmp_path, capsys) == {"3.5"}

    def test_module_only_the_application_has_is_unknown_to_a_package(self, tmp_path):
        main = _write_package_project(
            tmp_path,
            {"vec-kit": {"VecKit.geno": _vec_kit("Settings", "half(x + y)", "3.5")}},
            Main="import VecKit\nimport Settings\n"
            "func main() -> Unit\n    print(half(3.0))\nend func\n",
            Settings=APP_MATH.replace("sqrt", "half"),
        )

        by_directory = _run_cli("check", str(tmp_path))
        assert by_directory.returncode == 1
        assert "VecKit.geno:1:1: Unknown module: 'Settings'" in by_directory.stderr
        by_file = _run_cli("check", str(main))
        assert by_file.returncode == 1
        assert "Module 'Settings' not found" in by_file.stderr

    def test_overlay_module_does_not_replace_a_standard_module(self, tmp_path):
        """A module passed to the API belongs to the application."""
        main = _write_package_project(
            tmp_path,
            {
                "vec-kit": {
                    "VecKit.geno": _vec_kit("Math", "sqrt(x * x + y * y)", "5.0")
                }
            },
            Main="import VecKit\nimport Math\n"
            "func main() -> Float\n    return norm(3.0, 4.0) + Math.sqrt(16.0)\n"
            "end func\n",
        )
        overlaid = _vec_kit("Math", "sqrt(x * x + y * y) + 1.0", "6.0")

        for path in (tmp_path, main):
            for modules, value in (
                ({}, 9.0),
                ({"Math": APP_MATH}, 13.0),
                ({"Math": APP_MATH, "VecKit": overlaid}, 14.0),
            ):
                result = run_path(str(path), RunConfig(modules=modules))
                assert result.ok, result.diagnostics
                assert result.value == value

    def test_language_server_index_follows_the_package_scope(self, tmp_path):
        main = _write_package_project(
            tmp_path,
            {
                "vec-kit": {
                    "VecKit.geno": _vec_kit("Math", "sqrt(x * x + y * y)", "5.0")
                }
            },
            Main="import VecKit\n"
            "func main() -> Unit\n    print(norm(3.0, 4.0))\nend func\n",
            Math=APP_MATH,
        )

        application, _ = _load_project_module_index(main)
        package, _ = _load_project_module_index(
            tmp_path / "geno_modules" / "vec-kit" / "VecKit.geno"
        )

        assert Path(application["Math"][0]) == (tmp_path / "Math.geno").resolve()
        assert Path(package["Math"][0]).parent.name == "std"


class TestPackageNamedInPascalCase:
    """`MyLib` is imported as MyLib, or by the name Geno 0.7 gave it, Mylib."""

    LIB = (
        "export type Box = Box(size: Int)\n"
        "export func box(x: Int) -> Box\n"
        "    example 1 -> Box(1)\n    return Box(x)\nend func\n"
    )

    @pytest.mark.parametrize("entry", ["MyLib", "Mylib", "Lib"])
    @pytest.mark.parametrize("name", ["MyLib", "Mylib"])
    def test_both_names_import_the_same_module(self, tmp_path, capsys, name, entry):
        _write_package_project(
            tmp_path,
            {
                "MyLib": {
                    "geno.toml": f'entrypoint = "{entry}"\n',
                    f"{entry}.geno": self.LIB,
                }
            },
            Main=f"import {name}\nimport Other\n"
            "func main() -> Unit\n"
            f"    print(same(box(1), {name}.box(1)))\nend func\n",
            Other="import Mylib (Box as Old)\nimport MyLib (Box as New)\n"
            "export func same(a: Old, b: New) -> Bool\n"
            "    example Old(1), New(2) -> false\n    return a == b\nend func\n",
        )

        printed = _printed_on_every_lane(tmp_path, capsys, repl=name == "MyLib")
        assert printed == {"true"}

    def test_module_of_the_application_keeps_its_name(self, tmp_path, capsys):
        _write_package_project(
            tmp_path,
            {"MyLib": {"MyLib.geno": self.LIB}},
            Main="import MyLib\nimport Mylib\n"
            "func main() -> Unit\n"
            "    print(MyLib.sqrt(16.0))\n    print(Mylib.box(1))\nend func\n",
            MyLib=APP_MATH,
        )

        printed = _printed_on_every_lane(tmp_path, capsys, repl=False)
        assert printed == {"8.0\nBox(size: 1)"}

    @pytest.mark.parametrize("packages", [("MyLib", "my-lib"), ("my-lib", "MyLib")])
    def test_other_package_keeps_its_name_in_any_order(
        self, tmp_path, capsys, packages
    ):
        source = (
            'export func origin() -> String\n    example -> "{0}"\n'
            '    return "{0}"\nend func\n'
        )
        _write_package_project(
            tmp_path,
            {name: {"MyLib.geno": source.format(name)} for name in packages},
            Main="import MyLib\nimport Mylib\n"
            "func main() -> Unit\n"
            "    print(MyLib.origin())\n    print(Mylib.origin())\nend func\n",
        )

        assert _printed_on_every_lane(tmp_path, capsys) == {"my-lib\nMyLib"}

    @pytest.mark.parametrize("name", ["MyLib", "Mylib"])
    def test_package_and_overlay_use_either_name(self, tmp_path, name):
        size = (
            f"import {name}\nexport func {{0}}(x: Int) -> Int\n"
            f"    return {name}.box(x).size\nend func\n"
        )
        main = _write_package_project(
            tmp_path,
            {
                "MyLib": {"MyLib.geno": self.LIB},
                "vec-kit": {"VecKit.geno": size.format("kit")},
            },
            Main="import VecKit\nimport Other\n"
            "func main() -> Int\n    return kit(1) + other(1)\nend func\n",
            Other=size.format("other"),
        )
        doubled = self.LIB.replace("Box(1)", "Box(2)").replace("Box(x)", "Box(x * 2)")
        other = size.format("other").replace(".size", ".size + 1")

        for path in (tmp_path, main):
            for modules, value in (
                ({}, 2),
                ({name: doubled}, 4),
                ({name: doubled, "Other": other}, 5),
            ):
                config = RunConfig(modules=modules, example_policy="off")
                result = run_path(str(path), config)
                assert result.ok, result.diagnostics
                assert result.value == value


class TestPrivateModuleNames:
    """A package's private module is shown under the name its source imports."""

    NEED = (
        "export func need(x: Int) -> Int\n"
        "    requires x < 5\n"
        "    example 1 -> 1\n"
        "    return x\n"
        "end func\n"
    )

    def _write(self, root: Path, entry: str, **files: str) -> Path:
        package = {f"{name}.geno": source for name, source in files.items()}
        return _write_package_project(
            root,
            {"err-kit": {"ErrKit.geno": entry, "Deep.geno": self.NEED, **package}},
            Main="import ErrKit\n"
            "func main() -> Unit\n    print(ErrKit.pre(9))\nend func\n",
        )

    def test_runtime_reports_name_the_module(self, tmp_path, capsys):
        from geno.api import run
        from geno.cli.build import bundle_project

        self._write(
            tmp_path,
            "import Deep\n"
            "export func pre(x: Int) -> Int\n"
            "    example 1 -> 1\n    return Deep.need(x)\nend func\n",
        )
        message = "Precondition failed: Deep.need(x: 9) requires x < 5"

        result = run_path(str(tmp_path), RunConfig(capabilities={"print"}))
        diagnostic = result.diagnostics[0]
        assert diagnostic.message == message
        assert [frame.function for frame in diagnostic.stack.frames] == [
            "main",
            "ErrKit.pre",
            "Deep.need",
        ]
        assert diagnostic.contract.function == "Deep.need"

        # A bundle holds the sources alone, so a report can only name modules.
        bundle_project(str(tmp_path / "geno.toml"))
        modules = json.loads(capsys.readouterr().out)["modules"]
        config = RunConfig(capabilities={"print"}, modules=modules)
        diagnostic = run(modules.pop("Main"), config=config).diagnostics[0]
        assert diagnostic.message == message
        assert diagnostic.location.filename == "<module:err-kit/Deep>"

        graph = resolve_project_context(tmp_path).dependency_graph
        TypeChecker().check_project_graph(graph)
        outputs = [
            _run_cli("run", *flags, str(tmp_path)).stderr
            for flags in ([], ["--unsafe"])
        ]
        outputs.append(
            run_python_code(
                Compiler().compile_project(graph),
                python_executable=sys.executable,
                args=["--cap", "print"],
            ).stderr
        )
        outputs.append(
            run_node_code(
                JSCompiler().compile_project(graph), args=["--cap", "print"]
            ).stderr
        )
        for output in outputs:
            assert message in output
            assert "in Deep.need" in output
            assert "GenoDep" not in output

    @pytest.mark.parametrize(
        ("entry", "message"),
        [
            ("import Deep (nope)\n", "Module 'Deep' does not export 'nope'"),
            (
                "import Deep\nimport Other\n",
                "'need' is ambiguous: it is exported by both Deep and Other. "
                "Qualify it as Deep.need or Other.need",
            ),
            ("import Loop\n", "Circular import detected: Loop -> Round -> Loop"),
        ],
    )
    def test_static_errors_name_the_module(self, tmp_path, entry, message):
        self._write(
            tmp_path,
            f"{entry}export func pre(x: Int) -> Int\n"
            "    example 1 -> 1\n    return need(x)\nend func\n",
            Other=self.NEED,
            Loop="import Round\n" if "Loop" in entry else "",
            Round="import Loop\n" if "Loop" in entry else "",
        )

        completed = _run_cli("check", str(tmp_path))
        assert completed.returncode == 1
        assert message in completed.stderr
        assert "GenoDep" not in completed.stderr

    def test_a_name_that_only_looks_generated_is_shown_as_written(self, tmp_path):
        main = tmp_path / "Main.geno"
        main.write_text("import GenoDepFFFFFFFFF__41\n", encoding="utf-8")

        completed = _run_cli("check", str(tmp_path))
        assert completed.returncode == 1
        assert "Unknown module: 'GenoDepFFFFFFFFF__41'" in completed.stderr

    def test_typescript_declarations_name_the_module(self, tmp_path):
        """Two foreign types of one name are told apart by their module."""
        token = (
            "export type Token = Token(id: {0})\n"
            "export func make(x: {0}) -> Token\n"
            "    example {1} -> Token({1})\n    return Token(x)\nend func\n"
        )
        entry = (
            "export import Deep (Token)\nimport Deep\n"
            "export func {0}(x: {1}) -> Token\n"
            "    example {2} -> Token({2})\n    return Deep.make(x)\nend func\n"
        )
        _write_package_project(
            tmp_path,
            {
                "one": {
                    "One.geno": entry.format("one", "Int", "1"),
                    "Deep.geno": token.format("Int", "1"),
                },
                "two": {
                    "Two.geno": entry.format("two", "String", '"a"'),
                    "Deep.geno": token.format("String", '"a"'),
                },
            },
            Main="import One\nimport Two (Token as Other, two)\n"
            "export func first(x: Int) -> Token\n"
            "    example 1 -> one(1)\n    return one(x)\nend func\n"
            "export func second(x: String) -> Other\n"
            '    example "a" -> two("a")\n    return two(x)\nend func\n'
            "func main() -> Unit\n    print(first(1))\nend func\n",
        )

        output = tmp_path / "out.mjs"
        completed = _run_cli(
            "compile", str(tmp_path), "--target", "js", "--esm", "-o", str(output)
        )
        assert completed.returncode == 0, completed.stderr
        declarations = output.with_suffix(".d.mts").read_text(encoding="utf-8")
        assert "second(x: string): Deep_Token;" in declarations
        assert "GenoDep" not in declarations


def _outputs_of_every_run(root: Path) -> set[str]:
    """What the project in the directory *root* prints, over the ways to run it."""
    graph = resolve_project_context(root).dependency_graph
    TypeChecker().check_project_graph(graph)
    return {
        run_path(str(root), RunConfig(capabilities={"print"})).output,
        *(_run_cli("run", *flags, str(root)).stdout for flags in ([], ["--unsafe"])),
        run_python_code(
            Compiler().compile_project(graph),
            python_executable=sys.executable,
            args=["--cap", "print"],
        ).stdout,
        run_node_code(
            JSCompiler().compile_project(graph), args=["--cap", "print"]
        ).stdout,
    }


@pytest.mark.parametrize(
    ("mains", "entry"),
    [
        ((), "Main"),
        (("App",), "App"),
        (("App", "Main", "Zed"), "Main"),
        (("App", "Zed"), None),
    ],
)
def test_every_command_agrees_on_the_entry_module(tmp_path, capsys, mains, entry):
    """Without `entrypoint`: the only module with `main`, else Main."""
    from geno.cli.build import bundle_project

    helper = (
        "export func {0}_helper(x: Int) -> Int\n"
        "    example 1 -> 1\n    return x\nend func\n"
    )
    main = 'func main() -> Unit\n    print("{0}")\nend func\n'
    (tmp_path / "geno.toml").write_text('name = "x"\n', encoding="utf-8")
    for name in ("App", "ZTest", *mains, *(["Main"] if entry == "Main" else [])):
        source = main if name in mains or name == "Main" else helper
        (tmp_path / f"{name}.geno").write_text(
            source.format(name if source is main else name.lower()), encoding="utf-8"
        )

    outputs = _outputs_of_every_run(tmp_path)
    if entry is not None:
        assert outputs == {f"{entry}\n"}
        bundle_project(str(tmp_path / "geno.toml"))
        assert json.loads(capsys.readouterr().out)["entrypoint"] == entry
    else:
        # Nothing selects one: the last module runs, and a bundle needs one.
        assert len(outputs) == 1
        with pytest.raises(SystemExit):
            bundle_project(str(tmp_path / "geno.toml"))
        assert "Entrypoint module 'Main' not found" in capsys.readouterr().err


SHOW_BOUND = """trait Show
    func show(self) -> String
end trait
@no_example
export func describe[T: Show](x: T) -> String
    return "<" + show(x) + ">"
end func
"""
NAMED_ALIKE = """import Show
trait Show
    func show(self) -> String
end trait
type P = P(n: Int) | Zero
type R = R(n: Int)
impl Show for P
    func show(self) -> String
        example Zero -> "{0}"
        return "{0}"
    end func
end impl
impl Show for R
    func show(self) -> String
        example R(1) -> "{0}"
        return "{0}"
    end func
end impl
export func {0}(n: Int) -> String
    example 1 -> "<{0}><{0}><{0}><{0}>"
    let decoded: R = result_unwrap(json_decode[R]("{{\\"n\\": 1}}"))
    let written = describe(P(n)) + describe(Zero)
    return written + describe(R(n) with (n: 2)) + describe(decoded)
end func
"""


@pytest.mark.parametrize(
    "imports", ["import One\nimport Two", "import Two\nimport One"]
)
def test_types_of_one_name_keep_their_own_impl(tmp_path, imports):
    """A bound in another module used the impl of the module loaded last."""
    main = "\nfunc main() -> Unit\n    print(one(1) + two(1))\nend func\n"
    for name, source in {
        "Show": SHOW_BOUND,
        "One": NAMED_ALIKE.format("one"),
        "Two": NAMED_ALIKE.format("two"),
        "Main": imports + main,
    }.items():
        (tmp_path / f"{name}.geno").write_text(source, encoding="utf-8")
    assert _outputs_of_every_run(tmp_path) == {"<one>" * 4 + "<two>" * 4 + "\n"}


def test_one_trait_tells_types_with_a_shared_constructor_apart(tmp_path):
    """Only one module has the trait, so no two traits share a name."""
    main = [
        "import One (A as OneA)\nimport Two (A as TwoA)\n"
        "trait Show\n    func show(self) -> String\nend trait\n"
        "type T3 = A(n: Int)\n"
    ]
    for type_name, value in (("T1", "OneA"), ("T2", "TwoA"), ("T3", "A")):
        main.append(
            f"impl Show for {type_name}\n    func show(self) -> String\n"
            f'        example {value}(1) -> "{value}"\n        return "{value}"\n'
            "    end func\nend impl\n"
        )
    main.append(
        "@no_example\nfunc describe[T: Show](x: T) -> String\n"
        '    return "<" + show(x) + ">" + x.show()\nend func\n'
        "func main() -> Unit\n"
        "    print(describe(OneA(1)) + describe(TwoA(1)) + describe(A(1)))\n"
        "end func\n"
    )
    for name, source in {
        "One": "export type T1 = A(n: Int) | B1\n",
        "Two": "export type T2 = A(n: Int) | B2\n",
        "Main": "".join(main),
    }.items():
        (tmp_path / f"{name}.geno").write_text(source, encoding="utf-8")
    assert _outputs_of_every_run(tmp_path) == {"<OneA>OneA<TwoA>TwoA<A>A\n"}


def test_a_main_module_without_main_is_not_chosen_before_modules_with_one(tmp_path):
    """Running it would print nothing: the last module runs, as in 0.7.0."""
    (tmp_path / "Main.geno").write_text(APP_MATH, encoding="utf-8")
    for name in ("App", "Zed"):
        (tmp_path / f"{name}.geno").write_text(
            f'func main() -> Unit\n    print("{name}")\nend func\n', encoding="utf-8"
        )
    for flags in ([], ["--unsafe"]):
        assert _run_cli("run", *flags, str(tmp_path)).stdout == "Zed\n"


@pytest.mark.parametrize("helper", ["Rates", "Main"])
def test_an_imported_main_with_parameters_is_an_ordinary_function(tmp_path, helper):
    """The importer passes it arguments, so no command starts the program there."""
    (tmp_path / "geno.toml").write_text('name = "x"\n', encoding="utf-8")
    (tmp_path / f"{helper}.geno").write_text(
        "export func main(x: Int) -> Int\n    example 2 -> 4\n"
        "    return x * x\nend func\n",
        encoding="utf-8",
    )
    (tmp_path / "Util.geno").write_text(
        f"import {helper}\nexport func dbl(x: Int) -> Int\n    example 1 -> 2\n"
        f"    return {helper}.main(x) + 1\nend func\n",
        encoding="utf-8",
    )
    for command in (["check"], ["test"], ["run"], ["run", "--unsafe"], ["compile"]):
        result = _run_cli(*command, str(tmp_path))
        assert (result.returncode, result.stderr) == (0, ""), command

    app = "\nfunc main() -> Unit\n    print(dbl(3))\nend func\n"
    with (tmp_path / "Util.geno").open("a", encoding="utf-8") as util:
        util.write(app)
    for flags in ([], ["--unsafe"]):
        assert _run_cli("run", *flags, str(tmp_path)).stdout == "10\n"


@pytest.mark.parametrize(
    "main",
    [
        "type State = State(x: Int)\n"
        "func init() -> State\n    return State(x: 0)\nend func\n"
        "func update(s: State) -> State\n    return State(x: s.x + 1)\nend func\n"
        "func render(s: State) -> Unit\n"
        '    draw_text(text: "hi", x: s.x, y: 1, size: 9, color: "red")\nend func\n',
        "export func view(x: Int) -> Int\n    example 1 -> 1\n    return x\nend func\n",
    ],
    ids=["the app of spec 9.12", "a library"],
)
def test_a_browser_project_without_entrypoint_needs_no_lifecycle(tmp_path, main):
    (tmp_path / "geno.toml").write_text('target = "browser"\n', encoding="utf-8")
    (tmp_path / "Main.geno").write_text(main, encoding="utf-8")
    page = str(tmp_path / "page.html")
    for command in (["check"], ["test"], ["run"], ["build", "-o", page]):
        result = _run_cli(*command, str(tmp_path))
        assert (result.returncode, result.stderr) == (0, ""), command
    assert check_path(str(tmp_path)).diagnostics == []
    assert run_path(str(tmp_path)).diagnostics == []

    (tmp_path / "geno.toml").write_text(
        'target = "browser"\nentrypoint = "Main"\n', encoding="utf-8"
    )
    assert "Browser" in _run_cli("check", str(tmp_path)).stderr


APP_LIFECYCLE = (
    "export type State = State(x: Int)\n"
    "export func init() -> State\n    return State(x: 0)\nend func\n"
    "export func update(s: State, dt: Float) -> State\n    return s\nend func\n"
    "export func render(s: State) -> Unit\n"
    '    draw_text(text: "hi", x: s.x, y: 1, size: 9, color: "red")\nend func\n'
)


@pytest.mark.parametrize("app", ["Main", "App"])
@pytest.mark.parametrize(
    ("importer", "source"),
    [
        ("app", "export func main() -> Unit\n    print(0)\nend func\n"),
        (
            "test",
            'import {app}\ntest "init"\n    assert {app}.init().x == 0\nend test\n',
        ),
    ],
    ids=["an imported helper with main", "a test module"],
)
def test_build_starts_the_app_of_a_project_without_entrypoint(
    tmp_path, app, importer, source
):
    lifecycle = "import Other\n" + APP_LIFECYCLE if importer == "app" else APP_LIFECYCLE
    (tmp_path / f"{app}.geno").write_text(lifecycle, encoding="utf-8")
    (tmp_path / "Other.geno").write_text(source.format(app=app), encoding="utf-8")
    page = tmp_path / "page.html"
    built = _run_cli("build", str(tmp_path), "-o", str(page))
    assert built.returncode == 0, built.stderr
    assert "// App mode: game loop" in page.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "part",
    [
        'export func main() -> Unit\n    print("demo")\nend func\n',
        "export func init() -> Int\n    example () -> 0\n    return 0\nend func\n"
        "export func update(x: Int) -> Int\n    example 0 -> 1\n"
        "    return x + 1\nend func\n"
        'export func render(x: Int) -> String\n    example 1 -> "1"\n'
        '    return f"{x}"\nend func\n',
    ],
    ids=["main", "init, update and render"],
)
@pytest.mark.parametrize("export", ["export ", ""], ids=["export", "no export"])
def test_a_library_is_not_replaced_by_the_part_that_could_run(tmp_path, part, export):
    """A host imports the compiled library, and `geno run` starts nothing."""
    (tmp_path / "Part.geno").write_text(part, encoding="utf-8")
    whole = "import Part\n" + APP_MATH.replace("sqrt", "half")
    (tmp_path / "Whole.geno").write_text(
        whole.replace("export ", export), encoding="utf-8"
    )
    for flags in ([], ["--unsafe"]):
        assert _run_cli("run", *flags, str(tmp_path)).stdout == ""
    for flags in (["-o", "lib.py"], ["--target", "js", "--esm", "-o", "lib.mjs"]):
        *options, output = flags
        compiled = _run_cli("compile", str(tmp_path), *options, str(tmp_path / output))
        assert compiled.returncode == 0, compiled.stderr
    python_host = "import lib; print(lib.half(3.0))"
    node_host = "import('./lib.mjs').then((lib) => console.log(lib.half(3.0)))"
    for command in ([sys.executable, "-c", python_host], ["node", "-e", node_host]):
        host = subprocess.run(
            command, cwd=tmp_path, capture_output=True, text=True, timeout=15
        )
        assert host.stdout == "1.5\n", host.stderr


COUNTER = (
    "export func init() -> Int\n    example () -> 0\n    return 0\nend func\n"
    "export func update(x: Int) -> Int\n    example 0 -> 1\n    return x + 1\nend func\n"
    "export func render(x: Int) -> Unit\n    print(x)\nend func\n"
)


@pytest.mark.parametrize(
    ("apps", "output"), [((), ""), (("App", "Bee"), "Bee\n")], ids=["library", "apps"]
)
def test_a_package_is_never_the_program(tmp_path, apps, output):
    """Without `entrypoint` the last module of the project itself runs."""
    program = 'func main() -> Unit\n    print("{0}")\nend func\n'
    _write_package_project(
        tmp_path,
        {"zoo": {"Zoo.geno": program.format("Zoo")}},
        Area=APP_MATH,
        **{name: program.format(name) for name in apps},
    )
    manifest = tmp_path / "geno.toml"
    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace('entrypoint = "Main"\n', ""),
        encoding="utf-8",
    )
    assert _outputs_of_every_run(tmp_path) == {output}


@pytest.mark.parametrize("target", ["python-cli", "node-cli"])
class TestAnAppLifecycleWithoutTheBrowser:
    """`init`, `update` and `render` start nothing in a project for other targets."""

    @pytest.fixture(autouse=True)
    def counter(self, tmp_path, target):
        (tmp_path / "geno.toml").write_text(f'target = "{target}"\n', encoding="utf-8")
        (tmp_path / "Counter.geno").write_text(COUNTER, encoding="utf-8")

    def test_a_library_keeps_its_entry_module(self, tmp_path):
        (tmp_path / "Half.geno").write_text(
            APP_MATH.replace("sqrt", "half"), encoding="utf-8"
        )
        output = str(tmp_path / "lib.mjs")
        compiled = _run_cli(
            "compile", str(tmp_path), "--target", "js", "--esm", "-o", output
        )
        assert compiled.returncode == 0, compiled.stderr
        host = subprocess.run(
            ["node", "-e", "import('./lib.mjs').then((m) => console.log(m.half(3.0)))"],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=GENERATED_PROGRAM_TIMEOUT,
        )
        assert host.stdout == "1.5\n", host.stderr

    def test_the_module_with_main_runs(self, tmp_path):
        (tmp_path / "App.geno").write_text(
            "import Counter\nfunc main() -> Unit\n"
            "    Counter.render(Counter.update(1))\nend func\n",
            encoding="utf-8",
        )
        (tmp_path / "CounterTest.geno").write_text(
            'import Counter\ntest "init"\n    assert Counter.init() == 0\nend test\n',
            encoding="utf-8",
        )
        for flags in ([], ["--unsafe"]):
            assert _run_cli("run", *flags, str(tmp_path)).stdout == "2\n"


class TestAnImportOfTheEntryModule:
    """A project may hold modules that import the one it runs, such as tests."""

    @pytest.fixture(
        params=[None, 'name = "x"\n', 'entrypoint = "App"\n'],
        ids=["no manifest", "no entrypoint", "entrypoint"],
    )
    def project(self, request, tmp_path):
        if request.param is not None:
            (tmp_path / "geno.toml").write_text(request.param, encoding="utf-8")
        (tmp_path / "App.geno").write_text(
            "export type Size = Size(side: Int)\n"
            "export func area(s: Size) -> Int\n    example Size(2) -> 4\n"
            "    return s.side * s.side\nend func\n"
            "func main() -> Unit\n    print(area(Size(3)))\nend func\n",
            encoding="utf-8",
        )
        (tmp_path / "AppTest.geno").write_text(
            'import App\n\nlet label: String = "test"\n\n'
            "func main_area(x: Int) -> Int\n    example 1 -> 1\n"
            "    return App.area(Size(x))\nend func\n\n"
            'test "area"\n    print(label)\n    assert main_area(5) == 25\nend test\n',
            encoding="utf-8",
        )
        return tmp_path

    def test_it_is_checked_and_does_not_run(self, project):
        from geno.mcp_server import GenoMcpServer, McpServerConfig

        assert _run_cli("check", str(project)).returncode == 0
        assert check_path(str(project)).diagnostics == []
        server = GenoMcpServer(McpServerConfig(root=project))
        assert server._tool_check({"path": "."})["diagnostics"] == []

        config = RunConfig(capabilities={"print"})
        assert run_path(str(project), config).output == "9\n"
        ran = _run_cli("run", "--json", "--cap", "print", str(project))
        assert json.loads(ran.stdout)["output"] == "9\n"
        for flags in ([], ["--unsafe"]):
            assert _run_cli("run", *flags, str(project)).stdout == "9\n"

    def test_its_errors_are_reported(self, project):
        tests = project / "AppTest.geno"
        tests.write_text(
            tests.read_text(encoding="utf-8").replace("Size(x)", '"x"'),
            encoding="utf-8",
        )
        [checked] = check_path(str(project)).diagnostics
        [ran] = run_path(str(project)).diagnostics
        assert checked.location == ran.location
        assert (checked.location.filename, checked.location.line) == (str(tests), 7)
        assert checked.message in _run_cli("check", str(project)).stderr

    @pytest.mark.skipif(not HAS_PYGLS, reason="pygls not installed")
    def test_the_editor_checks_it(self, project, monkeypatch):
        server = create_server()
        server.lsp._workspace = Workspace(
            None, sync_kind=types.TextDocumentSyncKind.Full
        )
        published: dict[str, list[types.Diagnostic]] = {}
        monkeypatch.setattr(
            server,
            "publish_diagnostics",
            lambda uri, diagnostics: published.update({uri: list(diagnostics)}),
        )
        did_open = server.lsp._get_handler(types.TEXT_DOCUMENT_DID_OPEN)
        opened = [project / "App.geno", project / "AppTest.geno"]
        for path in opened:
            did_open(
                types.DidOpenTextDocumentParams(
                    text_document=types.TextDocumentItem(
                        uri=path.as_uri(),
                        language_id="geno",
                        version=1,
                        text=path.read_text(encoding="utf-8"),
                    )
                )
            )
        assert {path.as_uri(): [] for path in opened}.items() <= published.items()


def test_a_project_check_chooses_the_entry_module_once(tmp_path, monkeypatch):
    from geno import dependency_graph

    for name in ("Area", "Bell", "Cell", "Dome"):
        (tmp_path / f"{name}.geno").write_text(
            APP_MATH.replace("sqrt", name.lower()), encoding="utf-8"
        )
    graph = resolve_project_context(tmp_path).dependency_graph
    scanned: list[Path] = []
    is_application_file = dependency_graph._is_application_file

    def recorded(resolved_file):
        scanned.append(resolved_file.path)
        return is_application_file(resolved_file)

    monkeypatch.setattr(dependency_graph, "_is_application_file", recorded)
    TypeChecker().check_project_graph(graph)
    assert len(scanned) <= len(graph.file_map)


@pytest.mark.parametrize(
    ("manifest", "file_name", "reason"),
    [
        ('files = ["Main"]', "Lib.geno", "`files` in geno.toml does not list Lib.geno"),
        (None, "lib.geno", "The file lib.geno must be named Lib.geno"),
    ],
)
def test_unknown_module_of_a_project_says_why(tmp_path, manifest, file_name, reason):
    """`geno run Main.geno` finds these files, so the bare name says too little."""
    if manifest is not None:
        (tmp_path / "geno.toml").write_text(
            f'entrypoint = "Main"\n{manifest}\n', encoding="utf-8"
        )
    main = tmp_path / "Main.geno"
    main.write_text(
        "import Lib\nfunc main() -> Unit\n    print(half(3.0))\nend func\n",
        encoding="utf-8",
    )
    (tmp_path / file_name).write_text(
        APP_MATH.replace("sqrt", "half"), encoding="utf-8"
    )
    error = f"{main}:1:1: Unknown module: 'Lib'. {reason}\n"

    for command in (["check"], ["run"], ["run", "--unsafe"], ["compile"]):
        completed = _run_cli(*command, str(tmp_path))
        assert completed.returncode == 1
        assert error in completed.stderr
    assert _run_cli("run", str(main)).stdout == "1.5\n"
    if manifest is not None:
        bundled = _run_cli("bundle", "--config", str(tmp_path / "geno.toml"))
        assert error in bundled.stderr
        assert check_path(str(tmp_path)).diagnostics[0].message in error
        assert run_path(str(tmp_path)).diagnostics[0].message in error


@pytest.mark.parametrize(
    ("manifest", "lists_others"),
    [
        (None, False),
        ('entrypoint = "Main"\n', False),
        ('files = ["Main", "Lib"]\n', False),
        ('files = ["Main"]\n', True),
    ],
)
def test_the_files_advice_needs_a_list_that_lacks_the_module(
    tmp_path, manifest, lists_others
):
    if manifest is not None:
        (tmp_path / "geno.toml").write_text(manifest, encoding="utf-8")
    for name in ("Main", "Lib"):
        (tmp_path / f"{name}.geno").write_text("", encoding="utf-8")
    message = "Unknown module: 'Lib'"
    explained = explain_unknown_module(message, str(tmp_path / "Main.geno"))
    advice = ". `files` in geno.toml does not list Lib.geno" if lists_others else ""
    assert explained == message + advice


@pytest.mark.parametrize("unused", [None, 'name = "x"\n', "name =\n"])
def test_bundle_blames_the_files_list_of_the_manifest_it_uses(tmp_path, unused):
    if unused is not None:
        (tmp_path / "geno.toml").write_text(unused, encoding="utf-8")
    (tmp_path / "prod.toml").write_text(
        'name = "x"\nfiles = ["Main"]\n', encoding="utf-8"
    )
    (tmp_path / "Main.geno").write_text("import Lib\n", encoding="utf-8")
    (tmp_path / "Lib.geno").write_text("", encoding="utf-8")
    bundled = _run_cli("bundle", "--config", str(tmp_path / "prod.toml"))
    advice = "Unknown module: 'Lib'. `files` in prod.toml does not list Lib.geno"
    assert advice in bundled.stderr


def test_unknown_module_without_a_file_has_no_reason(tmp_path):
    main = tmp_path / "Main.geno"
    main.write_text("import Lib\nfunc main() -> Unit\n    print(1)\nend func\n")

    completed = _run_cli("check", str(tmp_path))
    assert "Unknown module: 'Lib'\n" in completed.stderr


@pytest.mark.parametrize("command", [["check"], ["run"], ["run", "--unsafe"]])
@pytest.mark.parametrize(
    ("entry", "other"), [("App", None), ("Main", None), ("Zed", "App")]
)
def test_the_entry_module_without_entrypoint_has_its_main_checked(
    tmp_path, entry, other, command
):
    """Of App and Zed, the last one runs."""
    (tmp_path / "geno.toml").write_text('name = "x"\n', encoding="utf-8")
    source = "func main(x: Int) -> Int\n    example 1 -> 1\n    return x\nend func\n"
    (tmp_path / f"{entry}.geno").write_text(source, encoding="utf-8")
    if other is not None:
        (tmp_path / f"{other}.geno").write_text(
            "func main() -> Unit\n    print(1)\nend func\n", encoding="utf-8"
        )
    result = _run_cli(*command, str(tmp_path))
    assert result.returncode == 1
    assert "The entrypoint `main` must take no parameters" in result.stderr
