"""
Geno Test Harness
=================

Automatically generates and runs tests from function specifications.
Extracts `example`, `requires`, and `ensures` clauses and validates
that implementations match their specifications.

Ported from Stitch's harness system, adapted for Geno.
"""

import dataclasses
import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Dict, List

from ._serve import install_clock_callbacks
from .ast_nodes import (
    EnsuresClause,
    ExampleClause,
    FunctionDef,
    ImplDef,
    Program,
    RequiresClause,
)
from .capabilities import DEFAULT_ALLOWED_CAPABILITIES
from .values import _UNBOUND, ConstructorValue

if TYPE_CHECKING:
    from .diagnostics import GenoStack
    from .panic_outcome import CallFailure
    from .tokens import SourceLocation

# What the harness runners grant a program: the direct interpreter's default
# (``geno test`` grants the same), for interpreted and compiled runs alike.
HARNESS_CAPABILITIES = DEFAULT_ALLOWED_CAPABILITIES

# =============================================================================
# Result Types
# =============================================================================


def runtime_failure_message(exc: BaseException) -> str:
    """The message of a runtime failure, without the location or label.

    A Geno runtime error's ``str()`` carries its location and a
    ``Runtime Error:`` label of its own, so reports that add their own
    prefix use its ``message`` instead (proposal 0018).
    """
    message = getattr(exc, "message", None)
    return message if isinstance(message, str) else str(exc)


@dataclass
class SpecViolation:
    """Represents a specification violation.

    A runtime failure also records where it happened and, when the
    interpreter captured one, its bounded Geno stack (proposal 0018). Both
    stay out of ``message``.
    """

    kind: str  # "example", "requires", "ensures"
    function: str
    message: str
    inputs: Dict[str, Any] | None = None
    expected: Any | None = None
    actual: Any | None = None
    location: "SourceLocation | None" = None
    stack: "GenoStack | None" = None


@dataclass(frozen=True)
class CaseOutcome:
    """How one example or test block ended, for comparing backends.

    ``geno test --backend all`` matches the outcomes of the same case on each
    backend (proposal 0024). ``ordinal`` is an example's position among its
    function's examples. ``actual`` is the rendered value of an example that
    returned something other than it expected.
    """

    kind: str  # "example" or "test"
    function: str
    ordinal: int
    passed: bool
    actual: str | None = None
    message: str | None = None


@dataclass
class HarnessResult:
    """Result of running all harness tests."""

    total: int = 0
    passed: int = 0
    failed: int = 0
    violations: List[SpecViolation] = field(default_factory=list)
    untested: List[tuple] = field(default_factory=list)  # (name, reason) pairs
    # One entry per case `geno test` ran, in the order it ran them.
    outcomes: List[CaseOutcome] = field(default_factory=list)

    @property
    def success(self) -> bool:
        return self.failed == 0

    def __repr__(self) -> str:
        status = "PASS" if self.success else "FAIL"
        return f"HarnessResult({status}: {self.passed}/{self.total} passed)"


@dataclass
class FunctionHarness:
    """Test harness for a single function.

    For methods defined inside an ``impl`` block, ``impl_trait`` and
    ``impl_target`` identify the implementation so the runner can dispatch
    through the interpreter's ``trait_impls`` table.  The ``name`` is the
    fully qualified ``"Target.Trait.method"`` form in that case so two impls
    of the same trait method on the same target remain distinguishable.
    """

    name: str
    param_names: List[str]
    examples: List[ExampleClause]
    requires: List[RequiresClause]
    ensures: List[EnsuresClause]
    required_param_count: int | None = None
    impl_trait: str | None = None
    impl_target: str | None = None

    @property
    def base_name(self) -> str:
        """The bare method/function name (without the ``Target.`` prefix)."""
        if self.impl_target is not None and self.impl_trait is not None:
            prefix = f"{self.impl_target}.{self.impl_trait}."
            if self.name.startswith(prefix):
                return self.name[len(prefix) :]
        return self.name

    @property
    def target_method_name(self) -> str:
        """Compatibility alias for matching ``Target.method`` filters."""
        if self.impl_target is not None and self.impl_trait is not None:
            return f"{self.impl_target}.{self.base_name}"
        return self.name


def example_call_args(
    input_val: Any, *, param_count: int, required_count: int
) -> list[Any]:
    """Convert an evaluated example input into function call arguments.

    A tuple expression in an example is historically the way to pass multiple
    arguments.  When the target has exactly one parameter, though, a non-empty
    tuple is an ordinary tuple value for that single parameter.
    """
    if required_count == 0 and input_val == ():
        return []
    if param_count == 1:
        return [input_val]
    if isinstance(input_val, tuple):
        return list(input_val)
    return [input_val]


def example_numbers_match(a: int | float, b: int | float) -> bool:
    """Compare an example's numeric result with its expectation.

    Two Ints compare exactly. When either side is a Float the tolerance is
    relative, so an expectation rounded to the same number of significant
    digits passes at any magnitude, with a small absolute floor near zero.
    ``geno test`` and the harness runners share this one comparator, so an
    example passes or fails the same way on either (#111).
    """
    if type(a) is int and type(b) is int:
        return a == b
    try:
        return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-12)
    except OverflowError:
        # An Int beyond Float range cannot be within tolerance of a Float.
        return bool(a == b)


# =============================================================================
# Harness Extraction
# =============================================================================


def _harness_from_function_def(
    func_def: FunctionDef,
    *,
    impl_trait: str | None = None,
    impl_target: str | None = None,
) -> FunctionHarness | None:
    """Build a ``FunctionHarness`` from one ``FunctionDef`` if it has any
    spec clauses worth running.  Returns ``None`` otherwise."""
    if not (
        func_def.specs.examples or func_def.specs.requires or func_def.specs.ensures
    ):
        return None
    qualified_name = (
        f"{impl_target}.{impl_trait}.{func_def.name}"
        if impl_target is not None and impl_trait is not None
        else func_def.name
    )
    return FunctionHarness(
        name=qualified_name,
        param_names=[p.name for p in func_def.params],
        examples=func_def.specs.examples,
        requires=func_def.specs.requires,
        ensures=func_def.specs.ensures,
        required_param_count=sum(
            1 for param in func_def.params if param.default_value is None
        ),
        impl_trait=impl_trait,
        impl_target=impl_target,
    )


def extract_harnesses(program: Program) -> List[FunctionHarness]:
    """
    Extract test harnesses from a program's definitions.

    Top-level ``func``s become plain harnesses (``impl_trait`` /
    ``impl_target`` are ``None``).  Methods inside an ``impl Trait for
    Target`` block are surfaced as well — otherwise ``geno test`` would
    silently skip every contract, example, and postcondition that lives on
    a trait implementation (F-0022).
    """
    harnesses: List[FunctionHarness] = []

    for defn in program.definitions:
        if isinstance(defn, FunctionDef):
            harness = _harness_from_function_def(defn)
            if harness is not None:
                harnesses.append(harness)
        elif isinstance(defn, ImplDef):
            for method in defn.methods:
                harness = _harness_from_function_def(
                    method,
                    impl_trait=defn.trait_name,
                    impl_target=defn.target_type,
                )
                if harness is not None:
                    harnesses.append(harness)

    return harnesses


def _coerce_value_for_compiled_harness(value: Any, globals_dict: dict[str, Any]) -> Any:
    """Convert interpreter values into compiled-runtime values."""
    if isinstance(value, ConstructorValue):
        if value.constructor == "None" and "None_" in globals_dict:
            return globals_dict["None_"]
        from .compiler import Compiler

        constructor = globals_dict.get(Compiler._target_name(value.constructor))
        if callable(constructor):
            fields = {
                name: _coerce_value_for_compiled_harness(field_value, globals_dict)
                for name, field_value in value.fields.items()
            }
            return constructor(**fields)
        return value

    if isinstance(value, list):
        return [
            _coerce_value_for_compiled_harness(item, globals_dict) for item in value
        ]

    if isinstance(value, tuple):
        return tuple(
            _coerce_value_for_compiled_harness(item, globals_dict) for item in value
        )

    if isinstance(value, dict):
        return {
            _coerce_value_for_compiled_harness(key, globals_dict): (
                _coerce_value_for_compiled_harness(item, globals_dict)
            )
            for key, item in value.items()
        }

    return value


# =============================================================================
# Harness Runner
# =============================================================================


class HarnessRunner:
    """
    Runs test harnesses against function implementations.

    Can work with either:
    - Interpreter: Pass the interpreter instance
    - Compiled code: Pass the globals dict from compile_and_exec
    """

    def __init__(
        self,
        get_function: Callable[[str], Callable | None],
        *,
        eval_example_input: Callable[[ExampleClause], Any] | None = None,
        eval_example_output: Callable[[ExampleClause], Any] | None = None,
        classify_failure: Callable[[BaseException], "CallFailure | None"] | None = None,
        format_value: Callable[[Any], str] = repr,
    ):
        """
        Args:
            get_function: Callable that takes a function name and returns
                         the function implementation, or None if not found.
            classify_failure: How a panics example reads the exception its
                call raised (``geno.panic_outcome``); the interpreter's
                classifier by default, the compiled runtime's for compiled
                functions.
            format_value: Renders a value a panics example's call returned.
        """
        self.get_function = get_function
        self.eval_example_input = eval_example_input
        self.eval_example_output = eval_example_output
        if classify_failure is None:
            from .panic_outcome import classify_call_failure

            classify_failure = classify_call_failure
        self.classify_failure = classify_failure
        self.format_value = format_value

    def run_harnesses(self, harnesses: List[FunctionHarness]) -> HarnessResult:
        """Run all harnesses and collect results."""
        result = HarnessResult()

        for harness in harnesses:
            violations = self.run_harness(harness)
            result.total += len(harness.examples)
            result.failed += len(violations)
            result.passed += len(harness.examples) - len(violations)
            result.violations.extend(violations)

        return result

    def run_harness(self, harness: FunctionHarness) -> List[SpecViolation]:
        """Run a single function's harness."""
        violations = []

        func = self.get_function(harness.name)
        if func is None:
            violations.append(
                SpecViolation(
                    kind="error",
                    function=harness.name,
                    message=f"Function '{harness.name}' not found",
                )
            )
            return violations

        for example in harness.examples:
            violation = self._run_example(harness, func, example)
            if violation:
                violations.append(violation)

        return violations

    def _run_example(
        self, harness: FunctionHarness, func: Callable, example: ExampleClause
    ) -> SpecViolation | None:
        """Run a single example test."""
        from .panic_outcome import check_panics_example

        calling_panics_example = False
        try:
            inputs = self._eval_example_input(example)
            expected = (
                None if example.expects_panic else self._eval_example_output(example)
            )
            args = example_call_args(
                inputs,
                param_count=len(harness.param_names),
                required_count=(
                    harness.required_param_count
                    if harness.required_param_count is not None
                    else len(harness.param_names)
                ),
            )

            # Call the function
            calling_panics_example = example.expects_panic
            actual = func(*args)
            if calling_panics_example:
                return self._panics_violation(
                    harness,
                    example,
                    check_panics_example(
                        None, example.panic_message, returned=self.format_value(actual)
                    ),
                )

            # Compare results
            if not self._values_equal(actual, expected):
                return SpecViolation(
                    kind="example",
                    function=harness.name,
                    message=f"Example failed: expected {expected!r}, got {actual!r}",
                    inputs={"args": args},
                    expected=expected,
                    actual=actual,
                    location=getattr(example, "location", None),
                )

            return None

        except Exception as e:
            # Only the call of a panics example can satisfy it: an input that
            # panics is a broken example.
            failure = self.classify_failure(e) if calling_panics_example else None
            if failure is not None:
                return self._panics_violation(
                    harness,
                    example,
                    check_panics_example(failure, example.panic_message),
                )
            return SpecViolation(
                kind="example",
                function=harness.name,
                message=f"Runtime error: {runtime_failure_message(e)}",
                inputs={"args": str(example.input_expr)},
            )

    @staticmethod
    def _panics_violation(
        harness: FunctionHarness, example: ExampleClause, reason: str | None
    ) -> SpecViolation | None:
        if reason is None:
            return None
        return SpecViolation(
            kind="example",
            function=harness.name,
            message=f"Example failed: {reason}",
            inputs={"args": str(example.input_expr)},
            location=getattr(example, "location", None),
        )

    def _eval_example_input(self, example: ExampleClause) -> Any:
        """Evaluate the input expression of an example."""
        if self.eval_example_input is not None:
            return self.eval_example_input(example)
        return example.input_expr

    def _eval_example_output(self, example: ExampleClause) -> Any:
        """Evaluate the expected output of an example."""
        if self.eval_example_output is not None:
            return self.eval_example_output(example)
        return example.output_expr

    def _values_equal(self, a: Any, b: Any) -> bool:
        """Compare an example's result with its expectation.

        Numbers go through ``example_numbers_match``. Lists, tuples, maps and
        constructor values are compared part by part, so a Float inside one
        gets the same tolerance it would get on its own.
        """
        # Int is a subtype of Float, so a numeric pair compares by value.
        if type(a) in (int, float) and type(b) in (int, float):
            return example_numbers_match(a, b)

        if isinstance(a, (list, tuple)) and type(a) is type(b):
            return len(a) == len(b) and all(
                self._values_equal(x, y) for x, y in zip(a, b)
            )
        if isinstance(a, dict) and isinstance(b, dict):
            return a.keys() == b.keys() and all(
                self._values_equal(a[key], b[key]) for key in a
            )
        # Interpreted constructors carry named fields; compiled ones are
        # slotted dataclass instances.
        if isinstance(a, ConstructorValue) and isinstance(b, ConstructorValue):
            return (
                a.constructor == b.constructor
                and a.fields.keys() == b.fields.keys()
                and all(self._values_equal(a.fields[k], b.fields[k]) for k in a.fields)
            )
        if (
            dataclasses.is_dataclass(a)
            and not isinstance(a, type)
            and type(a) is type(b)
        ):
            return all(
                self._values_equal(getattr(a, f.name), getattr(b, f.name))
                for f in dataclasses.fields(a)
            )

        return bool(a == b)


# =============================================================================
# Convenience Functions
# =============================================================================


def run_harness_from_source(source: str, check_examples: bool = True) -> HarnessResult:
    """
    Parse source, extract harnesses, and run them.

    This is a convenience function that does everything in one call.
    """
    from .interpreter import Interpreter
    from .lexer import Lexer
    from .parser import Parser
    from .typechecker import TypeChecker

    # Parse
    lexer = Lexer(source)
    tokens = lexer.tokenize()
    parser = Parser(tokens, source)
    program = parser.parse_program()

    # Type check
    checker = TypeChecker()
    checker.check_program(program)

    # Create interpreter; examples are checked manually below. Its grants are
    # explicit, and the compiled runner uses the same ones, so an effectful
    # example behaves alike in both.
    interp = Interpreter(check_examples=False, capabilities=HARNESS_CAPABILITIES)
    install_clock_callbacks(interp)

    # Load definitions without executing main; the harness drives the calls.
    interp.run(program, execute_main=False)

    # Extract harnesses.  ``run_harness_from_source`` pre-dates impl-method
    # extraction (F-0022) and its ``HarnessRunner`` dispatch is purely
    # name-based, so it can't resolve ``trait_impls``.  Route the impl
    # harnesses through ``trait_impls`` explicitly instead of silently
    # failing with "function not found" on the qualified
    # ``Target.Trait.method`` name.
    # name.  The primary ``geno test`` path in ``test_runner.py`` has its
    # own, richer resolver and does not go through this function.
    harnesses = extract_harnesses(program)

    def get_func(name: str) -> Callable | None:
        for harness in harnesses:
            if (
                harness.name != name
                or harness.impl_trait is None
                or harness.impl_target is None
            ):
                continue
            impl_closures = interp.trait_impls.get(
                (harness.impl_trait, harness.impl_target)
            )
            if impl_closures is None:
                return None
            method_closure = impl_closures.get(harness.base_name)
            if method_closure is None:
                return None
            return lambda *args, _mc=method_closure: interp.call_example(
                _mc, list(args)
            )
        closure = interp.global_env.lookup(name)
        if closure is _UNBOUND:
            return None
        return lambda *args, _c=closure: interp.call_example(_c, list(args))

    def eval_output(example: ExampleClause) -> Any:
        return interp.expected_value(example, interp.global_env)

    runner = HarnessRunner(
        get_func,
        eval_example_input=lambda example: interp.eval_example_input(
            example, interp.global_env
        ),
        eval_example_output=eval_output,
        format_value=interp._format_value,
    )
    return runner.run_harnesses(harnesses)


def run_harness_from_compiled(source: str) -> HarnessResult:
    """
    Compile source to Python, execute, and run harnesses.

    Impl-method harnesses are skipped here: the compiled-Python code path
    does not expose trait-implementation closures under the qualified
    ``Target.Trait.method`` name that ``extract_harnesses`` now emits.  The
    primary ``geno test`` runner uses the interpreter path and covers
    those; this helper stays scoped to top-level functions.
    """
    import asyncio
    import inspect

    from .compiler import compile_and_exec, compiled_python_name
    from .interpreter import Interpreter
    from .lexer import Lexer
    from .parser import Parser

    # Parse for harness extraction
    lexer = Lexer(source)
    tokens = lexer.tokenize()
    parser = Parser(tokens, source)
    program = parser.parse_program()

    # Compile and execute, with the interpreter runner's grants.
    globals_dict = compile_and_exec(
        source, sandboxed=True, timeout=None, capabilities=HARNESS_CAPABILITIES
    )

    evaluator = Interpreter(check_examples=False, capabilities=HARNESS_CAPABILITIES)
    evaluator.run(program, execute_main=False)

    # Extract only top-level harnesses (impl methods aren't reachable via
    # the compiled-globals dict under their qualified names).
    harnesses = [h for h in extract_harnesses(program) if h.impl_trait is None]

    # Create runner that gets functions from compiled globals
    def get_func(name: str) -> Callable | None:
        func = globals_dict.get(compiled_python_name(program, name))
        if func is None:
            return None

        def call(*args: Any) -> Any:
            value = func(*args)
            if not inspect.isawaitable(value):
                return value

            async def settle() -> Any:
                return await value

            return asyncio.run(settle())

        return call

    def eval_compiled_input(example: ExampleClause) -> Any:
        return _coerce_value_for_compiled_harness(
            evaluator.eval_example_input(example, evaluator.global_env),
            globals_dict,
        )

    def eval_compiled_output(example: ExampleClause) -> Any:
        return _coerce_value_for_compiled_harness(
            evaluator.expected_value(example, evaluator.global_env), globals_dict
        )

    from .panic_outcome import classify_compiled_failure

    runner = HarnessRunner(
        get_func,
        eval_example_input=eval_compiled_input,
        eval_example_output=eval_compiled_output,
        classify_failure=classify_compiled_failure,
    )
    return runner.run_harnesses(harnesses)


def generate_test_report(result: HarnessResult) -> str:
    """Generate a human-readable test report."""
    lines = []
    lines.append("=" * 60)
    lines.append("GENO TEST HARNESS REPORT")
    lines.append("=" * 60)
    lines.append("")
    lines.append(f"Total:  {result.total}")
    lines.append(f"Passed: {result.passed}")
    lines.append(f"Failed: {result.failed}")
    lines.append("")

    if result.violations:
        lines.append("-" * 60)
        lines.append("VIOLATIONS:")
        lines.append("-" * 60)
        for v in result.violations:
            lines.append(f"  [{v.kind.upper()}] {v.function}: {v.message}")
            if v.inputs:
                lines.append(f"    Inputs: {v.inputs}")
            if v.expected is not None:
                lines.append(f"    Expected: {v.expected!r}")
            if v.actual is not None:
                lines.append(f"    Actual:   {v.actual!r}")
            lines.append("")

    lines.append("=" * 60)
    status = "PASS" if result.success else "FAIL"
    lines.append(f"RESULT: {status}")
    lines.append("=" * 60)

    return "\n".join(lines)
