"""``geno build`` and ``geno bundle`` — app building and bundling."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING

from ._util import (
    _format_source_snippet,
    _print_error,
    print_start_notice,
    refuse_to_overwrite_source,
    report_deep_nesting_error,
    report_unreadable_source,
    write_text_output,
)

if TYPE_CHECKING:
    from ..dependency_graph import DependencyGraph


def build_app(
    filename: str,
    output: str | None = None,
    width: int = 800,
    height: int = 600,
    title: str = "Geno App",
    single_file: bool = False,
    source_map: bool = False,
):
    """Build a Geno app.

    Default: outputs a dist/ directory with index.html and app.js.
    Source maps are emitted only when requested.
    With --single-file: outputs a self-contained HTML file (legacy behavior).
    """
    from ..dependency_graph import (
        CircularDependencyError,
        DependencyGraphError,
        NameCollisionError,
    )
    from ..js_compiler import (
        JSCompileError,
        JSCompiler,
        _browser_canvas_prologue,
        _canvas_shell_markup,
        _coerce_canvas_dimension,
        _offset_source_map_lines,
        compile_project_to_html,
    )
    from ..lexer import LexerError
    from ..parser import ParseError, ParseErrors
    from ..project_graph import ProjectGraphError
    from ..project_resolution import ProjectResolutionError, resolve_project_context
    from ..target_profile import (
        ManifestTargetError,
        TargetProfile,
        resolve_manifest_targets,
    )
    from ..typechecker import TypeChecker, TypeError

    # Infer single-file mode when output path ends in .html
    if not single_file and output and output.endswith(".html"):
        single_file = True
    if single_file and output:
        refuse_to_overwrite_source(output, filename)

    # Validate caller-supplied dimensions BEFORE the CLI error boundary: this
    # is a programmatic-input contract (embedding callers rely on the raised
    # ValueError — HTML-injection guard), not a project-file error, so it must
    # not be swallowed by the manifest ValueError handler below (M-07).
    safe_width = _coerce_canvas_dimension(width, "width")
    safe_height = _coerce_canvas_dimension(height, "height")

    try:
        resolved = resolve_project_context(filename)
        pg = resolved.project
        dg = resolved.dependency_graph

        # geno build targets browser — enforce the browser target profile
        manifest_targets = resolve_manifest_targets(pg.root)
        if manifest_targets and "browser" not in manifest_targets:
            raise ValueError(
                "Target 'browser' is not declared in geno.toml. "
                f"Declared targets: {', '.join(manifest_targets)}."
            )
        checker = TypeChecker(target_profile=TargetProfile.load("browser"))
        checker.check_project_graph(dg)
        print_start_notice(resolved.start_notice)

        if single_file:
            # Legacy single-file HTML output
            html = compile_project_to_html(
                dg,
                width=safe_width,
                height=safe_height,
                title=title,
                source_map=source_map,
            )
            if output is None:
                output = (dg.entry_module or pg.files[0].module_name) + ".html"

            write_text_output(output, html, create_parents=True)
            print(f"Built to {output}")
        else:
            # Directory output: dist/ with index.html and app.js
            dist_dir = Path(output) if output else Path("dist")

            # Compile JS via the unified project pipeline
            compiler = JSCompiler(track_source_map=source_map)
            # `geno build` enforces the browser profile above, and a browser
            # artifact has no process exit status: an `Int` result keeps being
            # displayed.
            js_code = compiler.compile_project(dg, node_host=False)
            try:
                dist_dir.mkdir(parents=True, exist_ok=True)
            except OSError as e:
                print(
                    f"Error: cannot create output directory {dist_dir}: {e}",
                    file=sys.stderr,
                )
                sys.exit(1)

            sources_content: dict[str, str] = {}
            if source_map:
                for mod_name in dg.sorted_modules:
                    rf = dg.file_map.get(mod_name)
                    if rf:
                        sources_content[str(rf.path)] = dg.original_sources[mod_name]

            # Write app.js, optionally with source map reference.
            # The canvas prologue must precede the compiled code: the drawing
            # and mouse builtins are guarded on `_geno_canvas`/`_geno_ctx`, so
            # without it every draw call and mouse listener silently no-ops.
            browser_prologue = _browser_canvas_prologue()
            js_path = dist_dir / "app.js"
            source_map_comment = (
                "\n//# sourceMappingURL=app.js.map\n" if source_map else ""
            )
            write_text_output(js_path, browser_prologue + js_code + source_map_comment)

            if source_map:
                # Write source map
                sm_json = compiler.generate_source_map(
                    out_file="app.js",
                    sources_content=sources_content,
                )
                map_path = dist_dir / "app.js.map"
                sm_json = _offset_source_map_lines(
                    sm_json, browser_prologue.count("\n")
                )
                write_text_output(map_path, sm_json)

            # Write index.html referencing app.js, through the same shell the
            # single-file build uses so the two cannot drift.
            index_html = _canvas_shell_markup(
                title=title,
                width=safe_width,
                height=safe_height,
                body_script='<script src="app.js"></script>',
            )
            index_path = dist_dir / "index.html"
            write_text_output(index_path, index_html)

            print(f"Built to {dist_dir}/")
            print(f"  {dist_dir}/index.html")
            print(f"  {dist_dir}/app.js")
            if source_map:
                print(f"  {dist_dir}/app.js.map")

    except ProjectGraphError as e:
        print(f"Project Error: {e}", file=sys.stderr)
        sys.exit(1)
    except ProjectResolutionError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    except CircularDependencyError as e:
        print(f"Circular Dependency: {e}", file=sys.stderr)
        sys.exit(1)
    except NameCollisionError as e:
        print(f"Name Collision: {e}", file=sys.stderr)
        sys.exit(1)
    except DependencyGraphError as e:
        print(f"Dependency Error: {e}", file=sys.stderr)
        sys.exit(1)
    except ManifestTargetError as e:
        print(f"Manifest Error: {e}", file=sys.stderr)
        sys.exit(1)
    except FileNotFoundError:
        print(f"Error: File not found: {filename}", file=sys.stderr)
        sys.exit(1)
    except OSError as e:
        report_unreadable_source(e)
    except JSCompileError as e:
        _print_error("Build Error", e)
        sys.exit(1)
    except ValueError as e:
        # Malformed geno.toml (TOMLDecodeError subclasses ValueError) or an
        # undeclared browser target — report cleanly instead of a raw traceback
        # (M-07).
        print(f"Build Error: {e}", file=sys.stderr)
        sys.exit(1)
    except RecursionError:
        report_deep_nesting_error(filename)
    except LexerError as e:
        _print_error("Lexer Error", e)
        sys.exit(1)
    except ParseErrors as e:
        print(f"Parse Errors ({len(e.errors)} errors):", file=sys.stderr)
        for err in e.errors:
            snippet = _format_source_snippet(getattr(err, "location", None))
            print(f"  {err}{snippet}", file=sys.stderr)
        sys.exit(1)
    except ParseError as e:
        _print_error("Parse Error", e)
        sys.exit(1)
    except TypeError as e:
        _print_error("Type Error", e)
        sys.exit(1)


def _require_imported_modules(graph: DependencyGraph, manifest_path: Path) -> None:
    """Raise the type checker's error for an import of a module not in *graph*.

    *manifest_path* is the manifest of the application, whatever its name."""
    from ..ast_nodes import ImportStatement
    from ..project_graph import explain_unknown_module, module_display_name
    from ..types import GenoTypeError

    for name in graph.sorted_modules:
        manifest = None if graph.file_map[name].is_dependency else manifest_path
        for defn in graph.parsed[name].definitions:
            if (
                isinstance(defn, ImportStatement)
                and defn.module_name not in graph.file_map
            ):
                module = module_display_name(defn.module_name)
                message = f"Unknown module: '{module}'"
                raise GenoTypeError(
                    explain_unknown_module(
                        message, defn.location.filename, manifest_path=manifest
                    ),
                    defn.location,
                )


def bundle_project(config_path: str, output: str | None = None):
    """Bundle a Geno project into a JSON artifact using geno.toml."""
    import json as json_mod

    from ..types import GenoTypeError

    if output:
        refuse_to_overwrite_source(output, config_path)

    try:
        config_file = Path(config_path)
        if not config_file.exists():
            print(f"Error: Config file not found: {config_path}", file=sys.stderr)
            sys.exit(1)

        from ..dependency_graph import DependencyGraph
        from ..project_graph import ProjectGraph
        from ..project_resolution import _package_locks_for

        with _package_locks_for(config_file):
            project = ProjectGraph.discover(config_file, manifest_path=config_file)
            graph = DependencyGraph.resolve(project)
            entrypoint = graph.entry_module or "Main"
            if entrypoint not in graph.file_map:
                raise ValueError(
                    f"Entrypoint module '{entrypoint}' not found in project files"
                )
            _require_imported_modules(graph, config_file)
            print_start_notice(graph.start_notice(entrypoint, config_file.name))
            modules = {
                name: graph.normalized_sources[name] for name in graph.sorted_modules
            }

        artifact = {
            "version": "1",
            "entrypoint": entrypoint,
            "modules": modules,
        }

        json_str = json_mod.dumps(artifact, indent=2)
        if output:
            write_text_output(output, json_str)
            print(f"Bundled to {output}")
        else:
            print(json_str)

    except GenoTypeError as e:
        _print_error("Type Error", e)
        sys.exit(1)
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
