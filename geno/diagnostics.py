"""
Geno Diagnostics
=================

Structured error codes and diagnostic types for machine-readable error reporting.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum, auto

from .tokens import BYTE_ORDER_MARK, SourceLocation


class Severity(Enum):
    """Severity level for diagnostics."""

    ERROR = auto()
    WARNING = auto()
    INFO = auto()


class ErrorCode(Enum):
    """
    Canonical error codes for all Geno error types.

    Naming convention: <PHASE>_<CATEGORY>.

    Codes are stable once published. The first code in each phase (E100,
    E200, E300) and ``RUNTIME_UNKNOWN`` (E499) are intentional fallbacks for
    errors that do not yet have a more specific category. The other codes are
    reserved for the named condition and should be attached at the point where
    that condition is recognized. This lets tools depend on granular codes
    without requiring every possible error to have its own category.
    """

    # Lexer errors (1xx)
    LEX_UNEXPECTED_CHAR = "E100"
    LEX_UNTERMINATED_STRING = "E101"
    LEX_UNTERMINATED_COMMENT = "E102"
    LEX_INVALID_ESCAPE = "E103"

    # Parse errors (2xx)
    PARSE_UNEXPECTED_TOKEN = "E200"
    PARSE_EXPECTED_TOKEN = "E201"
    PARSE_INVALID_SYNTAX = "E202"
    PARSE_RECOVERY = "E203"
    PROJECT_RESOLUTION_ERROR = "E204"
    PARSE_REMOVED_SYNTAX = "E205"  # Form removed in this series; names its replacement

    # Type errors (3xx)
    TYPE_MISMATCH = "E300"
    TYPE_UNDEFINED_VAR = "E301"
    TYPE_UNDEFINED_FUNC = "E302"
    TYPE_UNDEFINED_TYPE = "E303"
    TYPE_WRONG_ARITY = "E304"
    TYPE_NOT_CALLABLE = "E305"
    TYPE_IMMUTABLE_ASSIGN = "E306"
    TYPE_UNKNOWN_FIELD = "E307"
    TYPE_PATTERN_MISMATCH = "E308"
    TYPE_DUPLICATE_DEFINITION = "E309"

    # Effect errors (31x)
    EFFECT_VIOLATION = "E310"  # Function performs undeclared effect
    EFFECT_UNKNOWN = "E311"  # Unrecognized effect name in annotation
    EFFECT_MISMATCH = "E312"  # Callback has incompatible effects

    # Generic errors (32x)
    TYPE_GENERIC_PARAMS = "E320"  # Invalid type parameter list on a function
    TYPE_GENERIC_INFERENCE = "E321"  # Generic function value's types not inferred
    TYPE_UNKNOWN_BOUND = "E322"  # Type parameter bound names no bound or trait
    TYPE_UNSATISFIED_BOUND = "E323"  # Type argument misses a parameter's bound

    # Specification clause errors (33x)
    # An example's expected value is written as a panic (`-> panic(...)`)
    # instead of the 0.7 draft `panics` form (proposal 0017).
    TYPE_EXAMPLE_PANIC_FORM = "E330"
    # An f-string format spec (`{x:.2f}`) is malformed or does not fit the
    # type of the value it formats (proposal 0023).
    TYPE_FORMAT_SPEC = "E331"
    # `json_decode` or `json_encode` is used at a type with no JSON form, or
    # as a function value, where its type is not known (proposal 0021).
    TYPE_JSON_FORM = "E332"
    # An extern function's parameter or return type cannot cross the host
    # boundary (proposal 0025).
    TYPE_EXTERN_TYPE = "E333"

    # Warnings (W3xx): reported with Severity.WARNING once a program passes
    # the type checker; the program is still accepted.
    WARN_REDECLARED_VAR = "W300"  # let/var redeclares a mutable var in scope
    WARN_STRING_NOT_FSTRING = "W301"  # "{name}" without f interpolates nothing
    WARN_DIVISION_COMMENT = "W302"  # a // b: // starts a comment in Geno
    WARN_UNREACHABLE = "W303"  # a statement after return/break/continue
    WARN_UNUSED_VALUE = "W304"  # a line that computes a value and drops it
    WARN_UNUSED_RESULT = "W305"  # a Result nobody looks at, with its error
    WARN_NOT_AWAITED = "W306"  # an async call that nothing awaits
    WARN_INT_DIVISION = "W307"  # Int / Int drops a fraction a Float would hold
    WARN_UNREACHABLE_ARM = "W308"  # earlier arms of the match take every value
    WARN_REFUSED_PATTERN = "W309"  # a literal regex the runtime always refuses
    WARN_UNFILLED_HOLE = "W310"  # ?name: Type stops the program that reaches it

    # Runtime errors (4xx)
    RUNTIME_DIVISION_BY_ZERO = "E400"
    RUNTIME_INDEX_OUT_OF_BOUNDS = "E401"
    RUNTIME_KEY_NOT_FOUND = "E402"
    RUNTIME_UNDEFINED_VAR = "E403"
    RUNTIME_WRONG_ARITY = "E404"
    RUNTIME_NOT_CALLABLE = "E405"
    RUNTIME_NO_MATCH = "E406"
    RUNTIME_PRECONDITION_FAILED = "E407"
    RUNTIME_POSTCONDITION_FAILED = "E408"
    RUNTIME_EXAMPLE_FAILED = "E409"
    RUNTIME_TYPE_ERROR = "E410"
    RUNTIME_UNFILLED_HOLE = "E411"
    RUNTIME_CAPABILITY_DENIED = "E412"
    RUNTIME_HOST_CALLBACK_MISSING = "E413"
    RUNTIME_PANIC = "E414"  # The program called panic(...)
    RUNTIME_UNKNOWN = "E499"

    # Sandbox / resource errors (5xx)
    SANDBOX_SECURITY_VIOLATION = "E500"
    SANDBOX_TIMEOUT = "E501"
    SANDBOX_RECURSION_LIMIT = "E502"
    SANDBOX_STEP_LIMIT = "E503"
    SANDBOX_RESOURCE_LIMIT = "E504"
    SANDBOX_OUTPUT_LIMIT = "E505"


def runtime_error_code_for_message(message: str) -> ErrorCode | None:
    """Classify standardized interpreter errors that predate structured codes.

    Runtime error sites should pass a code directly when practical. This
    compatibility classifier keeps common errors stable while those older
    call sites are migrated; an unrecognized message deliberately returns
    ``None`` so the API can use ``RUNTIME_UNKNOWN``.
    """

    if message.startswith("Division by zero"):
        return ErrorCode.RUNTIME_DIVISION_BY_ZERO
    if message.startswith("Index ") and " out of bounds " in message:
        return ErrorCode.RUNTIME_INDEX_OUT_OF_BOUNDS
    if message.startswith("Key not found:"):
        return ErrorCode.RUNTIME_KEY_NOT_FOUND
    return None


def error_parts(error: object) -> list[tuple[SourceLocation | None, str]]:
    """Split a toolchain error into ``(location, message)`` parts.

    ``str()`` of some errors already carries a phase label (a type error renders
    as ``"<loc>: Type Error: <msg>"``), so callers that print their own label
    must build the line from these structured parts instead of ``str(error)``.
    Aggregate errors (``TypeErrors``) yield one part per contained error; an
    error without a ``message`` falls back to its ``str()``.
    """
    errors = getattr(error, "errors", None) or [error]
    parts: list[tuple[SourceLocation | None, str]] = []
    for err in errors:
        message = getattr(err, "message", None)
        if isinstance(message, str):
            parts.append((getattr(err, "location", None), message))
        else:
            parts.append((None, str(err)))
    return parts


def format_labeled_error(label: str, error: object) -> list[str]:
    """Render ``"<label>: <loc>: <message>"`` lines, one per contained error."""
    lines = []
    for location, message in error_parts(error):
        where = f"{location}: " if location is not None else ""
        lines.append(f"{label}: {where}{message}")
    return lines


@dataclass(frozen=True)
class TextEdit:
    """Replace the text from ``line``:``column`` up to ``end_line``:``end_column``.

    Positions are 1-based and the end is exclusive, so an insertion has the
    same start and end.
    """

    line: int
    column: int
    end_line: int
    end_column: int
    text: str

    def to_dict(self) -> dict:
        return {
            "start": {"line": self.line, "column": self.column},
            "end": {"line": self.end_line, "column": self.end_column},
            "text": self.text,
        }


@dataclass(frozen=True)
class Fix:
    """A change that resolves a diagnostic, applied as all of its edits.

    One with a ``placeholder`` writes text for the author to fill in, such as
    the body of a new match arm. It is offered, and never applied unasked.
    """

    title: str
    edits: tuple[TextEdit, ...]
    placeholder: bool = False

    def to_dict(self) -> dict:
        found = {
            "title": self.title,
            "edits": [edit.to_dict() for edit in self.edits],
        }
        return {**found, "placeholder": True} if self.placeholder else found


def replace_fix(location: SourceLocation, old: str, new: str, title: str = "") -> Fix:
    """A fix that replaces the ``old`` text written at ``location`` with ``new``."""
    return Fix(
        title or f"Change '{old}' to '{new}'",
        (
            TextEdit(
                location.line,
                location.column,
                location.line,
                location.column + len(old),
                new,
            ),
        ),
    )


def insert_fix(title: str, insertions: list[tuple[SourceLocation, str]]) -> Fix:
    """A fix that inserts each text before its location."""
    return Fix(
        title,
        tuple(
            TextEdit(loc.line, loc.column, loc.line, loc.column, text)
            for loc, text in insertions
        ),
    )


def applicable_fix(fixes: Sequence[Fix]) -> Fix | None:
    """The fix of a diagnostic that ``geno check --fix`` applies, if any."""
    return next((fix for fix in fixes if not fix.placeholder), None)


def fix_round_limit(source: str) -> int:
    """How many rounds of fixes ``source`` can need, one fix in each.

    The lexer and the parser report one error at a time, and the shortest text
    that a fix changes, with what separates it from the next, is three
    characters long (`&&a`). Every round changes the text, so this only ends a
    run of fixes that undo each other.
    """
    return 10 + len(source) // 3


def apply_fix(source: str, fix: Fix) -> str:
    """Return ``source`` with every edit of ``fix`` applied."""
    return apply_fixes(source, [fix])[0]


def apply_fixes(source: str, fixes: list[Fix]) -> tuple[str, int]:
    """Apply each fix whose edits do not overlap an earlier one's.

    Returns the new text and how many fixes were applied.
    """
    if source.startswith(BYTE_ORDER_MARK):
        fixed, count = apply_fixes(source.removeprefix(BYTE_ORDER_MARK), fixes)
        return BYTE_ORDER_MARK + fixed, count
    offsets = [0]
    for line in source.split("\n"):
        offsets.append(offsets[-1] + len(line) + 1)

    def offset(line: int, column: int) -> int:
        return offsets[min(line, len(offsets) - 1) - 1] + column - 1

    batches = [
        [
            (offset(e.line, e.column), offset(e.end_line, e.end_column), e.text)
            for e in fix.edits
        ]
        for fix in fixes
    ]
    combined = _splice_disjoint_edits(source, batches)
    if combined is not None:
        return combined, len(batches)

    # Overlaps require original fix priority and all-or-nothing selection
    # per fix. Retain reverse slicing for overlapping edits within a fix
    # and for out-of-bounds or reversed coordinates.
    taken: list[tuple[int, int]] = []
    edits: list[tuple[int, int, str]] = []
    applied = 0
    for spans in batches:
        if any(
            (start < other_end and other_start < end)
            or (start == end == other_start == other_end)
            for start, end, _text in spans
            for other_start, other_end in taken
        ):
            continue
        taken.extend((start, end) for start, end, _text in spans)
        edits.extend(spans)
        applied += 1
    result = source
    for start, end, text in sorted(edits, reverse=True):
        result = result[:start] + text + result[end:]
    return result, applied


def _splice_disjoint_edits(
    source: str, batches: list[list[tuple[int, int, str]]]
) -> str | None:
    """Splice disjoint edits once, or defer to priority-based selection."""
    # Joining would bypass overloaded string concatenation. Don't sort or
    # slice with nonstandard coordinates from fixes that may be rejected.
    if type(source) is not str:
        return None
    edits = []
    for batch in batches:
        for edit in batch:
            start, end, text = edit
            if type(start) is not int or type(end) is not int or type(text) is not str:
                return None
            edits.append(edit)

    # Sorting by (start, end) puts an insertion before a replacement at
    # the same start, just as applying them in reverse order would.
    edits.sort()
    parts: list[str] = []
    cursor = 0
    last_insertion = None
    for start, end, text in edits:
        if not cursor <= start <= end <= len(source):
            return None
        if start == end:
            if start == last_insertion:
                return None
            last_insertion = start
        parts.extend((source[cursor:start], text))
        cursor = end
    parts.append(source[cursor:])
    return "".join(parts)


def location_to_dict(location: SourceLocation) -> dict:
    """The JSON form of a location: ``{"line", "column", "filename"}``."""
    return {
        "line": location.line,
        "column": location.column,
        "filename": location.filename,
    }


@dataclass(frozen=True)
class StackFrame:
    """One frame of a Geno runtime stack (proposal 0018).

    ``function`` is the frame's display name (``f``, ``Type.method``,
    ``Module.f``, or the ``<example>`` origin). ``location`` is the position
    inside that function: the call it was making, or the failure itself for
    the innermost frame; ``None`` when no Geno position exists.
    """

    function: str
    location: SourceLocation | None = None

    def to_dict(self) -> dict:
        d: dict = {"function": self.function}
        if self.location is not None:
            d["location"] = location_to_dict(self.location)
        return d


@dataclass(frozen=True)
class GenoStack:
    """A bounded Geno call stack, outermost frame first.

    ``omitted`` counts the frames left out between the kept head and tail
    (``runtime_report.STACK_HEAD`` and ``STACK_TAIL`` frames).
    """

    frames: tuple[StackFrame, ...]
    omitted: int = 0

    def to_dicts(self) -> list[dict]:
        return [frame.to_dict() for frame in self.frames]


@dataclass(frozen=True)
class ContractDetails:
    """What a failed ``requires``/``ensures`` clause saw (proposal 0018).

    ``arguments`` are the call's ``(name, rendered value)`` pairs, ``result``
    the rendered result of an ``ensures`` failure (``None`` for
    ``requires``), and ``checked_values`` the parameters an ``ensures`` saw
    rebound to a different value. Values are already bounded.
    """

    clause: str
    reason: str
    clause_index: int
    function: str | None
    clause_text: str | None
    arguments: tuple[tuple[str, str], ...]
    result: str | None = None
    checked_values: tuple[tuple[str, str], ...] = ()

    def to_dict(self) -> dict:
        d: dict = {
            "clause": self.clause,
            "reason": self.reason,
            "clause_index": self.clause_index,
            "function": self.function,
            "clause_text": self.clause_text,
            "arguments": [
                {"name": name, "value": value} for name, value in self.arguments
            ],
            "result": self.result,
        }
        if self.checked_values:
            d["checked_values"] = [
                {"name": name, "value": value} for name, value in self.checked_values
            ]
        return d


@dataclass(frozen=True)
class Diagnostic:
    """
    A structured diagnostic message.

    Designed for machine consumption: error codes are stable identifiers
    that agents/tools can match on without parsing human-readable text, and
    ``fixes`` are edits a tool can apply when the correction is unambiguous.
    A runtime failure can also carry its Geno ``stack`` and, for a contract
    failure, the ``contract`` details (proposal 0018).
    """

    code: ErrorCode
    message: str
    severity: Severity
    location: SourceLocation | None = None
    fixes: tuple[Fix, ...] = ()
    stack: GenoStack | None = None
    contract: ContractDetails | None = None

    def __str__(self) -> str:
        parts = [f"[{self.code.value}]"]
        if self.location:
            parts.append(str(self.location))
        parts.append(self.message)
        return " ".join(parts)

    def to_dict(self) -> dict:
        """Serialize to a JSON-compatible dictionary."""
        d: dict = {
            "code": self.code.value,
            "message": self.message,
            "severity": self.severity.name.lower(),
        }
        if self.location:
            d["location"] = location_to_dict(self.location)
        if self.fixes:
            d["fixes"] = [fix.to_dict() for fix in self.fixes]
        if self.stack is not None:
            d["stack"] = self.stack.to_dicts()
            if self.stack.omitted > 0:
                d["stack_omitted"] = self.stack.omitted
        if self.contract is not None:
            d["contract"] = self.contract.to_dict()
        return d
