"""Side-effect-free compiler validation for target-aware checks."""

from __future__ import annotations

from typing import TYPE_CHECKING, Callable, Mapping

if TYPE_CHECKING:
    from .ast_nodes import Program
    from .base_compiler import BackendCompileError
    from .dependency_graph import DependencyGraph
    from .target_profile import TargetProfile


#: Target whose backend the default ``geno run`` lowers through. Programs with
#: no declared target are still executed by that backend, so target-less
#: surfaces validate against it to stay consistent with ``geno run``.
DEFAULT_RUN_TARGET = "python-cli"


class TargetValidationError(Exception):
    """Raised when checked source cannot be lowered for an execution target."""

    def __init__(self, target: str, error: BackendCompileError):
        self.target = target
        self.backend_error = error
        self.message = f"Target '{target}': {error.message}"
        self.location = error.location
        super().__init__(self.message)


def _validate(action: Callable[[], object], profile: TargetProfile) -> None:
    """Run one compiler action and normalize backend-specific failures."""
    # The selected backend is already loaded by the caller. Importing the
    # other compiler just for its exception adds startup work to every check.
    error_type: type[BackendCompileError]
    if profile.backend_kind == "python":
        from .compiler import CompileError

        error_type = CompileError
    else:
        from .js_compiler import JSCompileError

        error_type = JSCompileError

    try:
        action()
    except error_type as exc:
        raise TargetValidationError(profile.target, exc) from None


def validate_program_for_target(
    program: Program,
    profile: TargetProfile,
) -> None:
    """Validate one already-typechecked program without writing an artifact."""
    if profile.backend_kind == "python":
        from .compiler import Compiler

        _validate(lambda: Compiler().compile(program), profile)
        return
    if profile.backend_kind == "javascript":
        from .js_compiler import JSCompiler

        _validate(lambda: JSCompiler().compile(program), profile)
        return
    raise RuntimeError(
        f"Target '{profile.target}' has no compiler backend in target metadata."
    )


def validate_program_collection_for_target(
    program: Program,
    modules: Mapping[str, Program],
    profile: TargetProfile,
    *,
    entrypoint_name: str | None = None,
) -> None:
    """Validate an in-memory module collection with project lowering rules."""
    from .ast_nodes import ImportStatement
    from .dependency_graph import DependencyGraph, _topological_sort
    from .project_graph import ProjectGraph

    use_project_lowering = bool(modules) or profile.target == "browser"
    if not use_project_lowering:
        validate_program_for_target(program, profile)
        return

    entrypoint = entrypoint_name or "_geno_api_entrypoint"
    while entrypoint in modules:
        entrypoint += "_"

    parsed = dict(modules)
    parsed[entrypoint] = program
    edges = {
        name: [
            definition.module_name
            for definition in module_program.definitions
            if isinstance(definition, ImportStatement)
        ]
        for name, module_program in parsed.items()
    }
    project = ProjectGraph(root=None, entrypoint=entrypoint, files=[], dependencies={})
    graph = DependencyGraph(
        project=project,
        edges=edges,
        parsed=parsed,
        sorted_modules=_topological_sort(edges),
    )
    validate_project_for_target(graph, profile)


def validate_project_for_target(
    dependency_graph: DependencyGraph,
    profile: TargetProfile,
) -> None:
    """Validate an already-typechecked project, including module namespaces."""
    # Raw Python/Node compilation uses the standalone compiler for one module,
    # while multi-module artifacts (and browser builds) use project lowering.
    use_project_lowering = (
        len(dependency_graph.sorted_modules) > 1 or profile.target == "browser"
    )
    if profile.backend_kind == "python":
        from .compiler import Compiler

        python_compiler = Compiler()
        if use_project_lowering:
            _validate(
                lambda: python_compiler.compile_project(dependency_graph), profile
            )
        else:
            _validate(
                lambda: python_compiler.compile(
                    dependency_graph.parsed[dependency_graph.sorted_modules[0]]
                ),
                profile,
            )
        return
    if profile.backend_kind == "javascript":
        from .js_compiler import JSCompiler

        js_compiler = JSCompiler()
        if use_project_lowering:
            _validate(lambda: js_compiler.compile_project(dependency_graph), profile)
        else:
            _validate(
                lambda: js_compiler.compile(
                    dependency_graph.parsed[dependency_graph.sorted_modules[0]]
                ),
                profile,
            )
        return
    raise RuntimeError(
        f"Target '{profile.target}' has no compiler backend in target metadata."
    )


def _has_entrypoint(program: Program) -> bool:
    """Report whether the entrypoint module defines a runnable ``main`` function."""
    from .ast_nodes import FunctionDef

    return any(
        isinstance(definition, FunctionDef) and definition.name == "main"
        for definition in program.definitions
    )


def validate_default_run_lowering(dependency_graph: DependencyGraph) -> None:
    """Validate a target-less project against the default ``geno run`` backend.

    Without a declared target, ``geno check``/``geno test`` skipped backend
    lowering entirely, so a program using a reserved runtime name (say a
    parameter called ``len``) passed both and then failed the default
    ``geno run``, which compiles to Python (#70). Validating here keeps those
    surfaces in agreement.

    Library modules that define no ``main`` are never executed by ``geno run``,
    and standalone lowering reserves more names than project lowering does, so
    they stay exempt rather than being rejected for a program role they do not
    have.
    """
    from .target_profile import TargetProfile

    entrypoint = dependency_graph.project.entrypoint or (
        dependency_graph.sorted_modules[-1] if dependency_graph.sorted_modules else None
    )
    if entrypoint is None or not _has_entrypoint(dependency_graph.parsed[entrypoint]):
        return
    validate_project_for_target(
        dependency_graph, TargetProfile.load(DEFAULT_RUN_TARGET)
    )


def validate_default_run_lowering_for_program(
    program: Program,
    modules: Mapping[str, Program] | None = None,
    *,
    entrypoint_name: str | None = None,
) -> None:
    """Validate one target-less program against the default ``geno run`` backend."""
    from .target_profile import TargetProfile

    module_programs = dict(modules or {})
    if not _has_entrypoint(program):
        return
    validate_program_collection_for_target(
        program,
        module_programs,
        TargetProfile.load(DEFAULT_RUN_TARGET),
        entrypoint_name=entrypoint_name,
    )
