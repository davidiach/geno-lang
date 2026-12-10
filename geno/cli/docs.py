"""``geno doc`` — generate HTML documentation."""

from __future__ import annotations

import sys
from typing import Any

from ._util import write_text_output


def generate_docs(path: str, output: str, title: str):
    """Generate HTML documentation for a Geno file or project."""
    from ..doc_generator import generate_html

    try:
        modules = _resolve_doc_modules(path)
    except FileNotFoundError:
        print(f"Error: File not found: {path}", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        print(f"Error parsing {path}: {e}", file=sys.stderr)
        sys.exit(1)

    if not modules:
        print("No Geno files found.", file=sys.stderr)
        sys.exit(1)

    html = generate_html(modules, title=title)
    write_text_output(output, html)
    print(f"Documentation generated: {output}")
    total_funcs = sum(len(m.functions) for m in modules)
    total_types = sum(len(m.types) + len(m.type_aliases) for m in modules)
    total_traits = sum(len(m.traits) for m in modules)
    print(
        f"  {len(modules)} module(s), {total_funcs} function(s), "
        f"{total_types} type(s), {total_traits} trait(s)"
    )


def _resolve_doc_modules(path: str):
    """Resolve the modules that should be included in generated docs."""
    from ..doc_generator import parse_module
    from ..project_resolution import resolve_project_context

    resolved = resolve_project_context(path)
    inferred = _inferred_effects(resolved.dependency_graph)
    modules = []
    for rf in resolved.project.files:
        source = resolved.dependency_graph.original_sources[rf.graph_key]
        modules.append(
            parse_module(source, str(rf.path), inferred.get(rf.graph_key, {}))
        )
    return modules


def _inferred_effects(
    dependency_graph: Any,
) -> dict[str, dict[tuple[str, int], frozenset[str]]]:
    """Per module, the inferred effects of each function that declares none.

    Keyed by the function's name and line, as hover reads them (proposal
    0019, Unresolved Question 4). Empty when the project does not check:
    documentation is still generated, from the signatures as written.
    """
    from ..ast_nodes import FunctionDef
    from ..typechecker import TypeChecker
    from ..typechecker import TypeError as GenoTypeError
    from ..types import FuncType

    checker = TypeChecker()
    try:
        checker.check_project_graph(dependency_graph, retain_module_checkers=True)
    except (GenoTypeError, RecursionError):
        # `geno doc` documents programs that do not check, or that nest too
        # deeply for the checker, from their signatures alone.
        return {}
    inferred: dict[str, dict[tuple[str, int], frozenset[str]]] = {}
    for module_name, module_checker in checker.module_checkers.items():
        if not module_checker.effects_settled:
            continue
        functions: dict[tuple[str, int], frozenset[str]] = {}
        for defn in dependency_graph.parsed[module_name].definitions:
            if not isinstance(defn, FunctionDef) or defn.effects:
                continue
            function_type = module_checker.global_env.lookup(defn.name)
            if isinstance(function_type, FuncType):
                functions[(defn.name, defn.location.line)] = function_type.effects
        inferred[module_name] = functions
    return inferred
