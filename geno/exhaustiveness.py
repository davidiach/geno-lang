"""
Pattern exhaustiveness analysis for Geno type checking.

This module keeps the finite-case pattern matrix logic separate from the
broader typechecker while preserving TypeChecker as the caller-facing API.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Sequence
from functools import partial
from typing import Any, cast

from .ast_nodes import (
    ConstructorPattern,
    ListPattern,
    LiteralPattern,
    MatchArm,
    MatchExpr,
    MatchStatement,
    Pattern,
    RestPattern,
    TuplePattern,
    VariablePattern,
    WildcardPattern,
)
from .diagnostics import ErrorCode, Fix, TextEdit
from .execution_limits import check_front_end_deadline
from .tokens import SourceLocation
from .types import (
    AnyType,
    BoolType,
    BytesType,
    FloatType,
    IntType,
    ListType,
    NeverType,
    OptionType,
    ResultType,
    StringType,
    TupleType,
    Type,
    TypeDefInfo,
    TypeError,
    UserType,
)

# Case splits spent on the element patterns of the lists of one length. The
# number needed can grow exponentially; a match that needs more has to have a
# default arm.
_MAX_ELEMENT_CASE_SPLITS = 20_000

# More missing cases than this get one catch-all arm from the fix.
_MAX_ADDED_ARMS = 20

# Steps spent on finding out whether one arm of a match can be reached. An arm
# that needs more is taken to be reachable.
_MAX_REACHABILITY_STEPS = 20_000


class _TooManySteps(Exception):
    """An arm needs more than ``_MAX_REACHABILITY_STEPS``."""


class ExhaustivenessMixin:
    """Mixin for TypeChecker pattern exhaustiveness helpers."""

    # What is left of that budget while element patterns are analysed.
    _element_case_splits: int | None = None

    def _user_type_info(self, type_: UserType) -> TypeDefInfo | None:
        raise NotImplementedError

    def _error(
        self,
        message: str,
        location: SourceLocation,
        error_code: ErrorCode | None = None,
        fixes: Sequence[Fix] = (),
    ) -> TypeError:
        raise NotImplementedError

    def _substitute_type_vars(self, t: Type, substitutions: dict[str, Type]) -> Type:
        raise NotImplementedError

    def _check_pattern_exhaustiveness(
        self, scrutinee_type: Type, match: MatchStatement | MatchExpr
    ) -> None:
        """Check that patterns exhaustively cover all cases."""
        location = match.location
        patterns = [arm.pattern for arm in match.arms if arm.guard is None]

        # Unguarded wildcard or variable patterns cover everything.
        if any(
            isinstance(pattern, (WildcardPattern, VariablePattern))
            for pattern in patterns
        ):
            return

        if isinstance(scrutinee_type, ListType):
            if not self._find_missing_pattern_vectors(
                [scrutinee_type], [[pattern] for pattern in patterns], location, limit=1
            ):
                return
            self._error(
                f"Non-exhaustive patterns: match on {scrutinee_type} "
                "requires a default arm: add '| _ -> ...' as the last arm",
                location,
                fixes=_arms_fix(match, ["_"]),
            )
            return

        if isinstance(scrutinee_type, TupleType):
            arity = len(scrutinee_type.element_types)
            if self._tuple_patterns_are_exhaustive(patterns, arity):
                return
            self._report_missing_patterns(scrutinee_type, patterns, match)
            return

        # Finite types (Bool, Option, Result, ADTs) get full case analysis below.
        # No other type (Int, Map, Unit, a function, a type parameter) has
        # patterns that enumerate it, so require a catch-all arm. An expression
        # that already failed to check, or that diverges, is left unchecked.
        if not self._supports_exhaustiveness(scrutinee_type):
            if not isinstance(scrutinee_type, (AnyType, NeverType)):
                self._error(
                    f"Non-exhaustive patterns: match on {scrutinee_type} "
                    "requires a default arm: add '| _ -> ...' as the last arm",
                    location,
                    fixes=_arms_fix(match, ["_"]),
                )
            return

        if isinstance(scrutinee_type, (UserType, OptionType, ResultType)):
            if isinstance(scrutinee_type, OptionType):
                expected_ctors = {"Some", "None"}
            elif isinstance(scrutinee_type, ResultType):
                expected_ctors = {"Ok", "Err"}
            else:
                type_info = self._user_type_info(scrutinee_type)
                expected_ctors = set(type_info.variants) if type_info else set()
            if expected_ctors:
                covered: set[str] = set()
                for pattern in patterns:
                    if isinstance(pattern, ConstructorPattern):
                        subs = pattern.subpatterns
                        if not subs or all(
                            type(sp) in (WildcardPattern, VariablePattern)
                            for sp in subs
                        ):
                            covered.add(
                                pattern._resolved_constructor or pattern.constructor
                            )
                if len(covered) >= len(expected_ctors) and expected_ctors <= covered:
                    return

        self._report_missing_patterns(scrutinee_type, patterns, match)

    def _report_missing_patterns(
        self,
        scrutinee_type: Type,
        patterns: list[Pattern],
        match: MatchStatement | MatchExpr,
    ) -> None:
        """Report the cases that no pattern covers, with a fix that adds them."""
        missing = [
            self._render_pattern_vector(vector)
            for vector in self._find_missing_pattern_vectors(
                [scrutinee_type],
                [[pattern] for pattern in patterns],
                match.location,
                limit=_MAX_ADDED_ARMS + 1,
            )
        ]
        if not missing:
            return
        self._error(
            f"Non-exhaustive patterns: missing {', '.join(missing[:3])}. Add an arm "
            f"for each, as in '| {_as_pattern(missing[0])} -> ...', or a catch-all "
            "'| _ -> ...'",
            match.location,
            fixes=_arms_fix(match, self._arms_for(scrutinee_type, patterns, missing)),
        )

    def _arms_for(
        self, scrutinee_type: Type, patterns: list[Pattern], missing: list[str]
    ) -> list[str]:
        """The patterns that cover all that ``patterns`` leave.

        Each of the ``missing`` cases is only an example, so a constructor gets
        an arm of its own where no pattern names it, and the rest share ``_``.
        """
        if isinstance(scrutinee_type, BoolType):
            return missing
        fields = {"Some": 1, "Ok": 1, "Err": 1}
        if isinstance(scrutinee_type, UserType):
            info = self._user_type_info(scrutinee_type)
            variants = info.variants if info is not None else {}
            fields = {name: len(shape) for name, shape in variants.items()}
        elif not isinstance(scrutinee_type, (OptionType, ResultType)):
            return ["_"]
        written = {
            pattern._resolved_constructor or pattern.constructor
            for pattern in patterns
            if isinstance(pattern, ConstructorPattern)
        }
        names = list(dict.fromkeys(case.partition("(")[0] for case in missing))
        if len(missing) > _MAX_ADDED_ARMS or not written.isdisjoint(names):
            return ["_"]
        return [
            f"{name}({', '.join('_' * fields[name])})" if fields.get(name) else name
            for name in names
        ]

    def _find_unreachable_arms(
        self, scrutinee_type: Type, arms: list[MatchArm]
    ) -> Iterator[tuple[int, int | None]]:
        """The index of each arm that the arms before it leave nothing for, with
        that of the one arm that matches all it does (None: it takes several).

        A last ``| _ ->`` beside arms that name every case is not one: it is a
        default that is written to be safe.
        """
        # The unguarded arms so far, by what their pattern starts with.
        by_head: dict[object, list[int]] = {}
        catchall: int | None = None
        for index, arm in enumerate(arms):
            pattern = arm.pattern
            if catchall is not None:
                yield index, catchall
                continue
            if self._is_catchall_pattern(pattern):
                if arm.guard is None:
                    catchall = index
                continue
            head: object = type(pattern)
            if isinstance(pattern, LiteralPattern):
                head = (isinstance(pattern.value, bool), pattern.value)
            elif isinstance(pattern, ConstructorPattern):
                head = pattern._resolved_constructor or pattern.constructor
            earlier = by_head.get(head, [])
            if not earlier or self._arm_is_useful(
                scrutinee_type, [arms[other].pattern for other in earlier], pattern
            ):
                if arm.guard is None:
                    by_head.setdefault(head, []).append(index)
                continue
            yield (
                index,
                next(
                    (
                        other
                        for other in earlier
                        if not self._arm_is_useful(
                            scrutinee_type, [arms[other].pattern], pattern
                        )
                    ),
                    None,
                ),
            )

    def _arm_is_useful(
        self, type_: Type, earlier: list[Pattern], pattern: Pattern
    ) -> bool:
        try:
            return self._vector_is_useful(
                [type_],
                [[other] for other in earlier],
                [pattern],
                [_MAX_REACHABILITY_STEPS],
            )
        except _TooManySteps:
            return True

    def _vector_is_useful(
        self,
        types: list[Type],
        rows: list[list[Pattern]],
        vector: list[Pattern],
        steps: list[int],
    ) -> bool:
        """Whether *vector* matches a value that none of the *rows* matches."""
        steps[0] -= 1 + len(rows)
        if steps[0] < 0:
            raise _TooManySteps
        if not rows:
            return True
        if not types or any(all(map(self._is_catchall_pattern, row)) for row in rows):
            return False
        first, others = vector[0], vector[1:]
        first_type, other_types = types[0], types[1:]
        wildcard = WildcardPattern(location=first.location)

        def narrowed(
            field_types: Sequence[Type],
            parts: Callable[[Pattern], list[Pattern] | None],
            own: list[Pattern],
        ) -> bool:
            """The same question for the values of one case, a field a column."""
            size = len(field_types)
            inner = []
            for row in rows:
                if self._is_catchall_pattern(row[0]):
                    inner.append([wildcard] * size + row[1:])
                    continue
                fields = parts(row[0])
                if fields is not None:
                    inner.append(fields + row[1:])
            return self._vector_is_useful(
                [*field_types, *other_types], inner, own + others, steps
            )

        if isinstance(first, TuplePattern):
            if not isinstance(first_type, TupleType):
                return True
            return narrowed(
                first_type.element_types,
                lambda p: p.elements if isinstance(p, TuplePattern) else None,
                first.elements,
            )
        if isinstance(first, ListPattern):
            return self._list_is_useful(types, rows, vector, narrowed)
        if isinstance(first, LiteralPattern):
            value = first.value
            return narrowed(
                (),
                lambda p: (
                    []
                    if isinstance(p, LiteralPattern)
                    and isinstance(p.value, bool) is isinstance(value, bool)
                    and p.value == value
                    else None
                ),
                [],
            )

        def fields_of(name: str, size: int) -> Callable[[Pattern], Any]:
            def fields(pattern: Pattern) -> list[Pattern] | None:
                if (
                    not isinstance(pattern, ConstructorPattern)
                    or (pattern._resolved_constructor or pattern.constructor) != name
                ):
                    return None
                written = pattern.subpatterns[:size]
                return written + [wildcard] * (size - len(written))

            return fields

        cases = self._constructor_cases_for_type(first_type)
        if isinstance(first, ConstructorPattern):
            name = first._resolved_constructor or first.constructor
            field_types = dict(cases or ()).get(name)
            if field_types is None:
                return True
            fields = fields_of(name, len(field_types))
            return narrowed(field_types, fields, cast(list[Pattern], fields(first)))
        # A catch-all matches some value unless each case is covered.
        if isinstance(first_type, BoolType) and any(
            isinstance(row[0], LiteralPattern) for row in rows
        ):
            return any(
                self._vector_is_useful(
                    types,
                    rows,
                    [LiteralPattern(location=first.location, value=value), *others],
                    steps,
                )
                for value in (True, False)
            )
        if isinstance(first_type, TupleType):
            return narrowed(
                first_type.element_types,
                lambda p: p.elements if isinstance(p, TuplePattern) else None,
                [wildcard] * len(first_type.element_types),
            )
        if isinstance(first_type, ListType) and any(
            isinstance(row[0], ListPattern) for row in rows
        ):
            any_list = ListPattern(
                location=first.location, elements=[RestPattern(location=first.location)]
            )
            return self._list_is_useful(types, rows, [any_list, *others], narrowed)
        if cases and any(isinstance(row[0], ConstructorPattern) for row in rows):
            return any(
                narrowed(
                    field_types,
                    fields_of(name, len(field_types)),
                    [wildcard] * len(field_types),
                )
                for name, field_types in cases
            )
        # No pattern lists every Int or String, so only a catch-all covers it.
        return self._vector_is_useful(
            other_types,
            [row[1:] for row in rows if self._is_catchall_pattern(row[0])],
            others,
            steps,
        )

    def _list_is_useful(
        self,
        types: list[Type],
        rows: list[list[Pattern]],
        vector: list[Pattern],
        narrowed: Callable[..., bool],
    ) -> bool:
        """``_vector_is_useful`` for a list pattern: some length has a value.

        Past the longest pattern all lengths match alike, as for
        ``_find_missing_list_vectors``.
        """
        pattern = cast(ListPattern, vector[0])
        if not isinstance(types[0], ListType):
            return True
        element_type = types[0].element_type
        lists = [pattern, *(row[0] for row in rows if isinstance(row[0], ListPattern))]
        parts = [self._split_list_pattern(cast(ListPattern, item)) for item in lists]
        longest = max(len(head) for head, _, _ in parts) + max(
            len(tail) for _, tail, _ in parts
        )
        longest = max(longest, *(len(head) + len(tail) for head, tail, _ in parts)) + 1

        def elements(item: Pattern, length: int) -> list[Pattern] | None:
            if not isinstance(item, ListPattern):
                return None
            head, tail, has_rest = self._split_list_pattern(item)
            gap = length - len(head) - len(tail)
            if gap < 0 or (gap and not has_rest):
                return None
            wildcard = WildcardPattern(location=item.location)
            return [*head, *[wildcard] * gap, *tail]

        for length in range(longest + 1):
            own = elements(pattern, length)
            if own is not None and narrowed(
                [element_type] * length, partial(elements, length=length), own
            ):
                return True
        return False

    def _supports_exhaustiveness(self, t: Type) -> bool:
        """Return whether this type has a finite set of statically-known cases."""
        if isinstance(t, (BoolType, OptionType, ResultType)):
            return True
        if isinstance(t, UserType):
            return self._user_type_info(t) is not None
        return False

    def _tuple_patterns_are_exhaustive(
        self, patterns: list[Pattern], arity: int
    ) -> bool:
        """Return whether the tuple patterns cover every value of the tuple type.

        Every value of a tuple type has exactly the type's arity, so a single
        pattern of that arity whose elements are all catch-alls already matches
        every possible value. A constrained element (a literal, say) leaves
        values uncovered, so such patterns do not count toward coverage and the
        full matrix analysis decides instead.
        """
        return any(
            isinstance(pattern, TuplePattern)
            and len(pattern.elements) == arity
            and all(self._is_catchall_pattern(element) for element in pattern.elements)
            for pattern in patterns
        )

    def _constructor_cases_for_type(
        self, t: Type
    ) -> list[tuple[str, tuple[Type, ...]]] | None:
        """Return constructor cases for a finite ADT type, if known."""
        if isinstance(t, OptionType):
            return [("Some", (t.value_type,)), ("None", ())]
        if isinstance(t, ResultType):
            return [("Ok", (t.ok_type,)), ("Err", (t.err_type,))]
        if isinstance(t, UserType):
            type_info = self._user_type_info(t)
            if type_info is None:
                return None
            if type_info.type_params and t.type_args:
                substitutions = {
                    param: arg for param, arg in zip(type_info.type_params, t.type_args)
                }
                return [
                    (
                        constructor,
                        tuple(
                            self._substitute_type_vars(field_type, substitutions)
                            for _field_name, field_type in fields
                        ),
                    )
                    for constructor, fields in type_info.variants.items()
                ]
            return [
                (constructor, tuple(field_type for _field_name, field_type in fields))
                for constructor, fields in type_info.variants.items()
            ]
        return None

    @staticmethod
    def _is_catchall_pattern(pattern: Pattern) -> bool:
        return isinstance(pattern, (WildcardPattern, VariablePattern))

    @staticmethod
    def _split_list_pattern(
        pattern: ListPattern,
    ) -> tuple[list[Pattern], list[Pattern], bool]:
        """The elements before and after the rest pattern, and if there is one."""
        for index, element in enumerate(pattern.elements):
            if isinstance(element, RestPattern):
                return pattern.elements[:index], pattern.elements[index + 1 :], True
        return pattern.elements, [], False

    def _find_missing_list_vectors(
        self,
        types: list[Type],
        rows: list[list[Pattern]],
        location: SourceLocation,
        limit: int,
    ) -> list[list[str]]:
        """``_find_missing_pattern_vectors`` for a first column of lists.

        Each length is a case with one column per element. Past the longest
        pattern, and once no element is in reach of both a pattern's start and
        another's end, all longer lists match alike, so one length stands for
        them.
        """
        list_rows: list[tuple[list[Pattern], list[Pattern], bool, list[Pattern]]] = []
        for row in rows:
            if self._is_catchall_pattern(row[0]):
                list_rows.append(([], [], True, row[1:]))
            elif isinstance(row[0], ListPattern):
                list_rows.append((*self._split_list_pattern(row[0]), row[1:]))
        max_size = max(
            (len(head) + len(tail) for head, tail, *_ in list_rows), default=0
        )
        longest = max(
            max_size + 1,
            max((len(head) for head, *_ in list_rows), default=0)
            + max((len(tail) for _, tail, *_ in list_rows), default=0),
        )
        element_type = cast(ListType, types[0]).element_type
        wildcard = WildcardPattern(location=location)
        has_rest_pattern = any(has_rest for _, _, has_rest, _ in list_rows)
        missing: list[list[str]] = []
        for length in range(longest + 1):
            columns: list[list[Pattern]] = []
            others: list[list[Pattern]] = []
            for head, tail, has_rest, other in list_rows:
                gap = length - len(head) - len(tail)
                if gap == 0 or (has_rest and gap > 0):
                    columns.append([*head, *[wildcard] * gap, *tail])
                    others.append(other)
            # A column of catch-alls decides nothing.
            tested = [
                index
                for index in range(length)
                if not all(self._is_catchall_pattern(row[index]) for row in columns)
            ]
            if tested and not self._find_missing_pattern_vectors(
                types[1:],
                [
                    other
                    for row, other in zip(columns, others)
                    if all(map(self._is_catchall_pattern, row))
                ],
                location,
                limit=1,
            ):
                continue  # covered whatever the elements are
            starts_budget = bool(tested) and self._element_case_splits is None
            if starts_budget:
                self._element_case_splits = _MAX_ELEMENT_CASE_SPLITS
            try:
                vectors = self._find_missing_pattern_vectors(
                    [element_type] * len(tested) + types[1:],
                    [
                        [row[index] for index in tested] + other
                        for row, other in zip(columns, others)
                    ],
                    location,
                    limit=limit - len(missing),
                )
            finally:
                if starts_budget:
                    self._element_case_splits = None
            for vector in vectors:
                if length == 1 and max_size == 0 and not has_rest_pattern:
                    witness = "[_, ...]"
                else:
                    elements = ["_"] * length
                    for index, element in zip(tested, vector):
                        elements[index] = element
                    witness = f"[{', '.join(elements)}]"
                missing.append([witness, *vector[len(tested) :]])
                if len(missing) >= limit:
                    return missing
        return missing

    @staticmethod
    def _default_missing_vector(types: list[Type]) -> list[str]:
        return ["_" for _ in types]

    def _default_witness_for_type(self, t: Type) -> str:
        """Return a generic witness value for a type without recursive descent."""
        if isinstance(t, BoolType):
            return "true"
        if isinstance(t, IntType):
            return "<int>"
        if isinstance(t, FloatType):
            return "<float>"
        if isinstance(t, StringType):
            return "<string>"
        if isinstance(t, BytesType):
            return "<bytes>"
        if isinstance(t, ListType):
            return "[...]"
        if isinstance(t, TupleType):
            inner = ", ".join(
                self._default_witness_for_type(et) for et in t.element_types
            )
            return f"({inner})"
        if isinstance(t, OptionType):
            return "Some(_)"
        if isinstance(t, ResultType):
            return "Ok(_)"
        if isinstance(t, UserType):
            type_info = self._user_type_info(t)
            if type_info and type_info.variants:
                constructor, fields = next(iter(type_info.variants.items()))
                if not fields:
                    return cast(str, constructor)
                return self._render_constructor_witness(
                    constructor, ["_"] * len(fields)
                )
        return "_"

    def _find_missing_pattern_vectors(
        self,
        types: list[Type],
        rows: list[list[Pattern]],
        location: SourceLocation,
        limit: int = 3,
    ) -> list[list[str]]:
        """Return example missing pattern vectors for the given pattern matrix."""
        check_front_end_deadline()
        if not types:
            return [] if rows else [[]]
        if self._element_case_splits is not None:
            self._element_case_splits -= 1
            if self._element_case_splits < 0:
                return [[self._default_witness_for_type(t) for t in types]]

        # A row of catch-alls covers everything the other rows leave. Without this
        # exit, splitting each later column would take exponential time.
        if any(all(map(self._is_catchall_pattern, row)) for row in rows):
            return []

        first_type = types[0]
        rest_types = types[1:]

        if not rows:
            return [[self._default_witness_for_type(t) for t in types]]

        if rows and all(self._is_catchall_pattern(row[0]) for row in rows):
            if not rest_types:
                return []
            return [
                ["_"] + suffix
                for suffix in self._find_missing_pattern_vectors(
                    rest_types,
                    [list(row[1:]) for row in rows],
                    location,
                    limit=limit,
                )
            ]

        if isinstance(first_type, BoolType):
            missing: list[list[str]] = []
            for value in (True, False):
                specialized: list[list[Pattern]] = []
                for row in rows:
                    first, tail = row[0], row[1:]
                    if self._is_catchall_pattern(first) or (
                        isinstance(first, LiteralPattern) and first.value is value
                    ):
                        specialized.append(list(tail))
                for suffix in self._find_missing_pattern_vectors(
                    rest_types, specialized, location, limit=limit - len(missing)
                ):
                    missing.append([("true" if value else "false")] + suffix)
                    if len(missing) >= limit:
                        return missing
            return missing

        if isinstance(first_type, ListType):
            return self._find_missing_list_vectors(types, rows, location, limit)

        if isinstance(first_type, TupleType):
            arity = len(first_type.element_types)
            specialized_tuple: list[list[Pattern]] = []
            for row in rows:
                first, tail = row[0], row[1:]
                if self._is_catchall_pattern(first):
                    specialized_tuple.append(
                        [WildcardPattern(location=location) for _ in range(arity)]
                        + list(tail)
                    )
                elif isinstance(first, TuplePattern) and len(first.elements) == arity:
                    specialized_tuple.append(list(first.elements) + list(tail))
            missing_tuples: list[list[str]] = []
            for vector in self._find_missing_pattern_vectors(
                list(first_type.element_types) + rest_types,
                specialized_tuple,
                location,
                limit=limit,
            ):
                head = "(" + ", ".join(vector[:arity]) + ")"
                missing_tuples.append([head] + vector[arity:])
                if len(missing_tuples) >= limit:
                    break
            return missing_tuples

        cases = self._constructor_cases_for_type(first_type)
        if cases is not None:
            by_ctor: dict[str, list[int]] = {}
            wildcard_indices: list[int] = []
            for idx, row in enumerate(rows):
                first = row[0]
                if self._is_catchall_pattern(first):
                    wildcard_indices.append(idx)
                elif isinstance(first, ConstructorPattern):
                    ctor_name = first._resolved_constructor or first.constructor
                    by_ctor.setdefault(ctor_name, []).append(idx)
            wildcard_node: WildcardPattern | None = None
            missing_vectors: list[list[str]] = []
            for constructor, field_types in cases:
                field_count = len(field_types)
                ctor_indices = by_ctor.get(constructor)
                if not ctor_indices and not wildcard_indices:
                    specialized = []
                elif not wildcard_indices:
                    assert ctor_indices is not None
                    specialized = []
                    for idx in ctor_indices:
                        row = rows[idx]
                        first = row[0]
                        assert isinstance(first, ConstructorPattern)
                        fields = list(first.subpatterns[:field_count])
                        if len(fields) < field_count:
                            if wildcard_node is None:
                                wildcard_node = WildcardPattern(location=location)
                            fields.extend([wildcard_node] * (field_count - len(fields)))
                        specialized.append(fields + row[1:] if len(row) > 1 else fields)
                else:
                    merged_indices = (
                        sorted(ctor_indices + wildcard_indices)
                        if ctor_indices
                        else wildcard_indices
                    )
                    if wildcard_node is None and field_count:
                        wildcard_node = WildcardPattern(location=location)
                    specialized = []
                    for idx in merged_indices:
                        row = rows[idx]
                        first = row[0]
                        tail = row[1:] if len(row) > 1 else []
                        if self._is_catchall_pattern(first):
                            if field_count:
                                assert wildcard_node is not None
                                fields = [wildcard_node] * field_count
                            else:
                                fields = []
                        else:
                            assert isinstance(first, ConstructorPattern)
                            fields = list(first.subpatterns[:field_count])
                            if len(fields) < field_count:
                                assert wildcard_node is not None
                                fields.extend(
                                    [wildcard_node] * (field_count - len(fields))
                                )
                        specialized.append(fields + tail if tail else fields)
                sub_missing = self._find_missing_pattern_vectors(
                    list(field_types) + rest_types,
                    specialized,
                    location,
                    limit=limit - len(missing_vectors),
                )
                for vector in sub_missing:
                    field_witnesses = vector[:field_count]
                    rest_witnesses = vector[field_count:]
                    head = self._render_constructor_witness(
                        constructor, field_witnesses
                    )
                    missing_vectors.append([head] + rest_witnesses)
                    if len(missing_vectors) >= limit:
                        return missing_vectors
            return missing_vectors

        default_rows = [
            list(row[1:]) for row in rows if self._is_catchall_pattern(row[0])
        ]
        if not default_rows:
            witness = self._default_witness_for_type(first_type)
            rest = self._default_missing_vector(rest_types)
            return [[witness] + rest]

        return [
            ["_"] + suffix
            for suffix in self._find_missing_pattern_vectors(
                rest_types, default_rows, location, limit=limit
            )
        ]

    @staticmethod
    def _render_constructor_witness(
        constructor: str, field_witnesses: list[str]
    ) -> str:
        if not field_witnesses:
            return constructor
        return f"{constructor}({', '.join(field_witnesses)})"

    @staticmethod
    def _render_pattern_vector(vector: list[str]) -> str:
        if not vector:
            return "()"
        if len(vector) == 1:
            return vector[0]
        return f"({', '.join(vector)})"


def _as_pattern(case: str) -> str:
    """``Tri(_)`` for the missing case ``Tri(<Int>)``."""
    while (pattern := re.sub(r"<[^<>]*>", "_", case)) != case:
        case = pattern
    return case


def _arms_fix(
    match: MatchStatement | MatchExpr, patterns: list[str]
) -> tuple[Fix, ...]:
    """The fix that adds an arm to fill in for each of ``patterns``."""
    place = match._next_arm
    if place is None:
        return ()
    title = (
        f"Add '| {patterns[0]} -> ...'"
        if len(patterns) == 1
        else f"Add the {len(patterns)} missing arms"
    )
    text = "".join(
        f'{place.before}{pattern} -> panic("todo"){place.after}' for pattern in patterns
    )
    at = place.location
    edit = TextEdit(at.line, at.column, at.line, at.column, text)
    return (Fix(title, (edit,), placeholder=True),)
