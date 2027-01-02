"""
Tests for the Geno Type Checker
===============================
"""

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

from geno.parser import parse
from geno.typechecker import TypeChecker, type_check
from geno.typechecker import TypeError as GenoTypeError


def check_program(source: str):
    """Helper to type check a Geno program."""
    program = parse(source)
    type_check(program)


def expect_type_error(source: str) -> GenoTypeError:
    """Helper to check that source produces a type error."""
    program = parse(source)
    with pytest.raises(GenoTypeError) as exc_info:
        type_check(program)
    return exc_info.value  # type: ignore[no-any-return]


class TestTypecheckerBasics:
    """Basic type checking tests."""

    def test_checker_init_cache_keeps_builtin_state_isolated(self):
        """Later TypeChecker instances should not inherit mutable builtin edits."""
        first = TypeChecker()
        length_type = first.global_env.lookup("length")
        assert length_type is not None
        first.global_env.bind("user_symbol", length_type)
        first.func_param_names["length"].append("extra")
        first.type_defs["Option"].variants["Oops"] = []

        second = TypeChecker()
        assert second.global_env.lookup("user_symbol") is None
        assert second.func_param_names["length"] == ["list"]
        assert "Oops" not in second.type_defs["Option"].variants

    def test_valid_integer_return(self):
        """Valid integer return type."""
        source = """
        func main() -> Int
            return 42
        end func
        """
        check_program(source)  # Should not raise

    def test_valid_float_return(self):
        """Valid float return type."""
        source = """
        func main() -> Float
            return 3.14
        end func
        """
        check_program(source)

    def test_int_return_is_compatible_with_float_return(self):
        """Int values remain assignable to Float return annotations."""
        source = """
        func main() -> Float
            return 2
        end func
        """
        check_program(source)

    def test_valid_string_return(self):
        """Valid string return type."""
        source = """
        func main() -> String
            return "hello"
        end func
        """
        check_program(source)

    def test_valid_bool_return(self):
        """Valid boolean return type."""
        source = """
        func main() -> Bool
            return true
        end func
        """
        check_program(source)

    def test_return_type_mismatch(self):
        """Return type mismatch produces error."""
        source = """
        func main() -> Int
            return "hello"
        end func
        """
        error = expect_type_error(source)
        assert "mismatch" in error.message.lower()


class TestTypecheckerVariables:
    """Variable type checking tests."""

    def test_valid_let_binding(self):
        """Valid let binding."""
        source = """
        func main() -> Int
            let x: Int = 5
            return x
        end func
        """
        check_program(source)

    def test_let_type_mismatch(self):
        """Let binding type mismatch."""
        source = """
        func main() -> Int
            let x: Int = "hello"
            return x
        end func
        """
        error = expect_type_error(source)
        assert "mismatch" in error.message.lower()

    def test_undefined_variable(self):
        """Undefined variable produces error."""
        source = """
        func main() -> Int
            return x
        end func
        """
        error = expect_type_error(source)
        assert "undefined" in error.message.lower()

    def test_var_binding(self):
        """Valid var binding with assignment."""
        source = """
        func main() -> Int
            var x: Int = 5
            x = 10
            return x
        end func
        """
        check_program(source)

    def test_immutable_assignment(self):
        """Assignment to immutable variable produces error."""
        source = """
        func main() -> Int
            let x: Int = 5
            x = 10
            return x
        end func
        """
        error = expect_type_error(source)
        assert "immutable" in error.message.lower()

    def test_immutable_shadow_rejects_assignment(self):
        """A `let` that shadows an outer `var` must itself be immutable (#656, F-0001)."""
        source = """
        func main() -> Int
            var x: Int = 1
            if true then
                let x: Int = 2
                x = 3
            end if
            return 0
        end func
        """
        error = expect_type_error(source)
        assert "immutable" in error.message.lower()

    def test_assignment_type_mismatch(self):
        """Assignment type mismatch."""
        source = """
        func main() -> Int
            var x: Int = 5
            x = "hello"
            return x
        end func
        """
        error = expect_type_error(source)
        assert "mismatch" in error.message.lower()

    def test_let_rejects_generic_builtin_bound_to_concrete_function_type(self):
        """let bindings should not treat generic builtin TypeVars as wildcards."""
        source = """
        func main() -> String
            let f: (Option[Int]) -> String = unwrap
            return f(Some(1))
        end func
        """
        error = expect_type_error(source)
        assert "mismatch" in error.message.lower()

    def test_assignment_rejects_generic_builtin_bound_to_concrete_function_type(self):
        """Assignments should reject generic builtins bound to narrower function types."""
        source = """
        func main() -> String
            var f: (Option[Int]) -> String = fn(opt: Option[Int]) -> "ok"
            f = unwrap
            return f(Some(1))
        end func
        """
        error = expect_type_error(source)
        assert "mismatch" in error.message.lower()

    def test_let_allows_monomorphic_instantiation_of_generic_function_value(self):
        """let bindings may instantiate a generic function to a concrete function type."""
        source = """
        func main() -> String
            let f: (Int) -> String = to_string
            return f(1)
        end func
        """
        check_program(source)


class TestTypecheckerTypeVarSoundness:
    """TypeVar wildcard checks should stay limited to call-site inference."""

    def test_default_value_rejects_generic_builtin_for_concrete_function_type(self):
        """Default values should not accept generic builtins for concrete function types."""
        source = """
        @untested("typevar")
        func call_with_default(f: (Option[Int]) -> String = unwrap) -> String
            return f(Some(1))
        end func

        func main() -> String
            return call_with_default()
        end func
        """
        error = expect_type_error(source)
        assert "mismatch" in error.message.lower()

    def test_return_rejects_generic_builtin_for_concrete_function_type(self):
        """Return statements should reject generic builtins for concrete function types."""
        source = """
        @untested("typevar")
        func make_unwrapper() -> (Option[Int]) -> String
            return unwrap
        end func

        func main() -> String
            let f: (Option[Int]) -> String = make_unwrapper()
            return f(Some(1))
        end func
        """
        error = expect_type_error(source)
        assert "mismatch" in error.message.lower()

    def test_higher_order_generic_builtin_callback_infers_concrete_result(self):
        """Higher-order generic callbacks should resolve to concrete return types."""
        source = """
        func main() -> List[Int]
            return map([Some(1)], unwrap)
        end func
        """
        check_program(source)


class TestTypecheckerArithmetic:
    """Arithmetic type checking tests."""

    def test_int_arithmetic(self):
        """Integer arithmetic."""
        source = """
        func main() -> Int
            return 1 + 2 * 3 - 4 / 2
        end func
        """
        check_program(source)

    def test_float_arithmetic(self):
        """Float arithmetic."""
        source = """
        func main() -> Float
            return 1.0 + 2.0 * 3.0
        end func
        """
        check_program(source)

    def test_mixed_arithmetic_returns_float(self):
        """Mixed int/float arithmetic returns float."""
        source = """
        func main() -> Float
            return 1 + 2.0
        end func
        """
        check_program(source)

    def test_invalid_arithmetic_types(self):
        """Arithmetic on non-numeric types produces error."""
        source = """
        func main() -> Int
            return "a" + 1
        end func
        """
        error = expect_type_error(source)
        assert "cannot apply" in error.message.lower()

    @pytest.mark.parametrize(
        "expr",
        [
            'math_abs("x")',
            'math_min("a", "b")',
            'math_max("a", "b")',
            'math_clamp(value: "b", lo: "a", hi: "c")',
            'clamp(value: "b", min: "a", max: "c")',
            'max("a", "b")',
            'abs("x")',
        ],
    )
    def test_numeric_typevar_builtins_reject_non_numeric_arguments(self, expr):
        source = f"""
        func main() -> String
            return {expr}
        end func
        """

        error = expect_type_error(source)
        assert "mismatch" in error.message.lower()


class TestTypecheckerComparison:
    """Comparison type checking tests."""

    def test_int_comparison(self):
        """Integer comparison."""
        source = """
        func main() -> Bool
            return 5 < 10
        end func
        """
        check_program(source)

    def test_float_and_mixed_numeric_ordering(self):
        """Numeric ordering permits Int/Float combinations."""
        source = """
        func main() -> Bool
            return 5 < 10.0 and 3.5 >= 3
        end func
        """
        check_program(source)

    def test_string_ordering(self):
        """String ordering remains valid."""
        source = """
        func main() -> Bool
            return "a" < "b"
        end func
        """
        check_program(source)

    def test_equality(self):
        """Equality comparison."""
        source = """
        func main() -> Bool
            return 5 == 5
        end func
        """
        check_program(source)

    def test_structural_equality_still_allowed(self):
        """Equality still accepts compatible structural values."""
        source = """
        type Box = Box(value: Int)

        func main() -> Bool
            return [1] == [1] and Box(1) == Box(1)
        end func
        """
        check_program(source)

    @pytest.mark.parametrize(
        "expr",
        [
            "true < false",
            "[1] < [2]",
            "(1, 2) < (1, 3)",
            "Box(1) < Box(2)",
        ],
    )
    def test_ordering_rejects_non_orderable_types(self, expr):
        """Ordering operators require numeric or string operands."""
        source = f"""
        type Box = Box(value: Int)

        func main() -> Bool
            return {expr}
        end func
        """
        error = expect_type_error(source)
        assert "operands must both be numeric" in error.message


class TestTypecheckerLogical:
    """Logical operation type checking tests."""

    def test_logical_and(self):
        """Logical and requires booleans."""
        source = """
        func main() -> Bool
            return true and false
        end func
        """
        check_program(source)

    def test_logical_or(self):
        """Logical or requires booleans."""
        source = """
        func main() -> Bool
            return true or false
        end func
        """
        check_program(source)

    def test_logical_not(self):
        """Logical not requires boolean."""
        source = """
        func main() -> Bool
            return not false
        end func
        """
        check_program(source)

    def test_invalid_and_operand(self):
        """Non-boolean operand in and produces error."""
        source = """
        func main() -> Bool
            return 5 and true
        end func
        """
        error = expect_type_error(source)
        assert "bool" in error.message.lower()


class TestTypecheckerControlFlow:
    """Control flow type checking tests."""

    def test_if_statement(self):
        """If statement with boolean condition."""
        source = """
        func main() -> Int
            if true then
                return 1
            else
                return 0
            end if
        end func
        """
        check_program(source)

    def test_if_non_boolean_condition(self):
        """If with non-boolean condition produces error."""
        source = """
        func main() -> Int
            if 5 then
                return 1
            else
                return 0
            end if
        end func
        """
        error = expect_type_error(source)
        assert "bool" in error.message.lower()

    def test_while_loop(self):
        """While loop with boolean condition."""
        source = """
        func main() -> Int
            var x: Int = 0
            while x < 10 do
                x = x + 1
            end while
            return x
        end func
        """
        check_program(source)

    def test_while_non_boolean_condition(self):
        """While with non-boolean condition produces error."""
        source = """
        func main() -> Int
            while 5 do
                return 1
            end while
            return 0
        end func
        """
        error = expect_type_error(source)
        assert "bool" in error.message.lower()

    def test_for_loop(self):
        """For loop with proper types."""
        source = """
        func main() -> Int
            var sum: Int = 0
            for x: Int in [1, 2, 3] do
                sum = sum + x
            end for
            return sum
        end func
        """
        check_program(source)

    def test_for_loop_type_mismatch(self):
        """For loop variable type mismatch."""
        source = """
        func main() -> Int
            var sum: Int = 0
            for x: String in [1, 2, 3] do
                sum = sum + 1
            end for
            return sum
        end func
        """
        error = expect_type_error(source)
        assert "match" in error.message.lower()  # "doesn't match"


class TestTypecheckerFunctions:
    """Function type checking tests."""

    def test_function_call(self):
        """Valid function call."""
        source = """
        func double(x: Int) -> Int
            example 5 -> 10
            return x * 2
        end func

        func main() -> Int
            return double(21)
        end func
        """
        check_program(source)

    def test_wrong_arg_count(self):
        """Wrong argument count produces error."""
        source = """
        func double(x: Int) -> Int
            example 5 -> 10
            return x * 2
        end func

        func main() -> Int
            return double(1, 2)
        end func
        """
        error = expect_type_error(source)
        assert "argument" in error.message.lower()

    def test_wrong_arg_type(self):
        """Wrong argument type produces error."""
        source = """
        func double(x: Int) -> Int
            example 5 -> 10
            return x * 2
        end func

        func main() -> Int
            return double("hello")
        end func
        """
        error = expect_type_error(source)
        assert "mismatch" in error.message.lower()

    def test_undefined_function(self):
        """Undefined function produces error."""
        source = """
        func main() -> Int
            return undefined_func(42)
        end func
        """
        error = expect_type_error(source)
        assert "undefined" in error.message.lower()


class TestTypecheckerLists:
    """List type checking tests."""

    def test_list_literal(self):
        """Valid list literal."""
        source = """
        func main() -> List[Int]
            return [1, 2, 3]
        end func
        """
        check_program(source)

    def test_list_element_mismatch(self):
        """Mixed types in list produces error."""
        source = """
        func main() -> List[Int]
            return [1, "two", 3]
        end func
        """
        error = expect_type_error(source)
        assert "mismatch" in error.message.lower()

    def test_list_index(self):
        """Valid list indexing."""
        source = """
        func main() -> Int
            let arr: List[Int] = [1, 2, 3]
            return arr[0]
        end func
        """
        check_program(source)

    def test_list_index_non_int(self):
        """Non-integer list index produces error."""
        source = """
        func main() -> Int
            let arr: List[Int] = [1, 2, 3]
            return arr["zero"]
        end func
        """
        error = expect_type_error(source)
        assert "int" in error.message.lower()


class TestTypecheckerLambdas:
    """Lambda type checking tests."""

    def test_simple_lambda(self):
        """Valid lambda expression."""
        source = """
        func main() -> Int
            let f: (Int) -> Int = fn(x: Int) -> x * 2
            return f(21)
        end func
        """
        check_program(source)

    def test_lambda_param_mismatch(self):
        """Lambda parameter type mismatch."""
        source = """
        func main() -> Int
            let f: (String) -> Int = fn(x: Int) -> x * 2
            return f("hello")
        end func
        """
        # This should produce an error due to param type mismatch
        error = expect_type_error(source)
        # The error can be about type compatibility
        assert "mismatch" in error.message.lower() or "type" in error.message.lower()

    @pytest.mark.parametrize(
        "binding",
        [
            # A Unit body may return early, as a function's may.
            "let f = fn(x: Int) do\n if x > 0 then\n return\n end if\n"
            " let y = x\n end fn\n let u: Unit = f(1)",
            "let f: (Int) -> Unit = fn(x) do\n if x > 0 then\n"
            ' return panic("no")\n end if\n end fn',
            # A body that only panics fits any result the context names.
            'let f: (Int) -> Int = fn(x) do\n panic("no")\n end fn',
            "let f: (Int) -> Int = fn(x) do\n if x > 0 then\n"
            ' panic("a")\n else\n panic("b")\n end if\n end fn',
            'let h = Handler(fn(x) do\n panic("no")\n end fn)',
            # Without one its result stays Unit, so there is nothing to infer.
            'let xs = [1].map(fn(x) do\n panic("no")\n end fn)',
            'var f = fn() do\n panic("unset")\n end fn\n'
            " f = fn() do\n let y = 1\n end fn",
        ],
    )
    def test_block_lambda_that_ends_early_or_never(self, binding):
        check_program(
            "type Handler = Handler(run: (Int) -> String)\n"
            f"func main() -> Unit\n{binding}\nend func\n"
        )

    def test_block_lambda_that_propagates_and_then_panics(self):
        def source(result):
            return (
                f"func main() -> Unit\n let f: () -> {result} = fn() do\n"
                ' let x: Int = parse_int("1")?\n panic("no")\n end fn\nend func\n'
            )

        check_program(source("Option[Int]"))
        # The `?` returns None, which is no Int.
        error = expect_type_error(source("Int"))
        assert "requires enclosing lambda to return Option type" in error.message

    def test_block_lambda_with_a_value_must_return_on_all_paths(self):
        error = expect_type_error(
            "func main() -> Unit\n let f = fn(x: Int) do\n if x > 0 then\n"
            " return 1\n end if\n end fn\nend func\n"
        )
        assert "may not return a value on all paths" in error.message


class TestTypecheckerPatternMatching:
    """Pattern matching type checking tests."""

    def test_match_option(self):
        """Valid match on Option type."""
        source = """
        func unwrap(opt: Option[Int]) -> Int
            example Some(5) -> 5
            match opt with
                | Some(x) -> return x
                | None -> return 0
            end match
        end func

        func main() -> Int
            return unwrap(Some(42))
        end func
        """
        check_program(source)

    def test_match_literal(self):
        """Match with literal patterns."""
        source = """
        func classify(x: Int) -> String
            example 0 -> "zero"
            match x with
                | 0 -> return "zero"
                | _ -> return "other"
            end match
        end func

        func main() -> String
            return classify(5)
        end func
        """
        check_program(source)


class TestTypecheckerRecursivePatternExhaustiveness:
    """Pattern exhaustiveness checking tests."""

    def test_non_exhaustive_option_missing_none(self):
        """Missing None case in Option match produces error."""
        source = """
        func unwrap(opt: Option[Int]) -> Int
            example Some(5) -> 5
            match opt with
                | Some(x) -> return x
            end match
        end func
        """
        error = expect_type_error(source)
        assert "non-exhaustive" in error.message.lower()
        assert "None" in error.message

    def test_non_exhaustive_option_missing_some(self):
        """Missing Some case in Option match produces error."""
        source = """
        func check(opt: Option[Int]) -> Int
            example None -> 0
            match opt with
                | None -> return 0
            end match
        end func
        """
        error = expect_type_error(source)
        assert "non-exhaustive" in error.message.lower()
        assert "Some" in error.message

    def test_exhaustive_with_wildcard(self):
        """Wildcard pattern makes match exhaustive."""
        source = """
        func unwrap(opt: Option[Int]) -> Int
            example Some(5) -> 5
            match opt with
                | Some(x) -> return x
                | _ -> return 0
            end match
        end func
        """
        check_program(source)  # Should not raise

    def test_exhaustive_with_variable(self):
        """Variable pattern makes match exhaustive."""
        source = """
        func unwrap(opt: Option[Int]) -> Int
            example Some(5) -> 5
            match opt with
                | Some(x) -> return x
                | other -> return 0
            end match
        end func
        """
        check_program(source)  # Should not raise

    def test_non_exhaustive_user_type(self):
        """Missing variant in user-defined type produces error."""
        source = """
        type Color = Red | Green | Blue

        func to_int(c: Color) -> Int
            example Red -> 0
            match c with
                | Red -> return 0
                | Green -> return 1
            end match
        end func
        """
        error = expect_type_error(source)
        assert "non-exhaustive" in error.message.lower()
        assert "Blue" in error.message

    def test_exhaustive_user_type(self):
        """All variants covered is exhaustive."""
        source = """
        type Color = Red | Green | Blue

        func to_int(c: Color) -> Int
            example Red -> 0
            match c with
                | Red -> return 0
                | Green -> return 1
                | Blue -> return 2
            end match
        end func
        """
        check_program(source)  # Should not raise

    def test_constructor_from_other_type_rejected(self):
        """Constructor patterns must belong to the scrutinee type."""
        source = """
        type Foo = Foo(value: Int)
        type Bar = Bar(value: Int)

        func read(foo: Foo) -> Int
            example Foo(1) -> 0
            match foo with
                | Bar(value) -> return value
                | _ -> return 0
            end match
        end func
        """
        error = expect_type_error(source)
        assert "does not belong" in error.message
        assert "Bar" in error.message


class TestNonFiniteMatchExhaustiveness:
    """Non-finite types (Int, Float, String, List, Tuple) require a default arm."""

    def test_int_match_without_default_errors(self):
        source = """
        func check(x: Int) -> String
            example 0 -> "zero"
            match x with
                | 1 -> return "one"
                | 2 -> return "two"
            end match
        end func
        """
        error = expect_type_error(source)
        assert "non-exhaustive" in error.message.lower()
        assert "default arm" in error.message

    def test_int_match_with_wildcard_ok(self):
        source = """
        func check(x: Int) -> String
            example 0 -> "other"
            match x with
                | 1 -> return "one"
                | _ -> return "other"
            end match
        end func
        """
        check_program(source)

    def test_int_match_with_variable_ok(self):
        source = """
        func check(x: Int) -> String
            example 0 -> "other"
            match x with
                | 1 -> return "one"
                | n -> return "other"
            end match
        end func
        """
        check_program(source)

    def test_float_match_without_default_errors(self):
        source = """
        func check(x: Float) -> String
            example 0.0 -> "zero"
            match x with
                | 1.0 -> return "one"
            end match
        end func
        """
        error = expect_type_error(source)
        assert "non-exhaustive" in error.message.lower()
        assert "default arm" in error.message

    def test_match_expr_int_float_arms_are_order_independent(self):
        source = """
        func compute(x: Int) -> Float
            example 0 -> 2.0
            let y: Float = match x with
                | 0 -> 2
                | _ -> 1.5
            end match
            return y
        end func
        """
        check_program(source)

    def test_string_match_without_default_errors(self):
        source = """
        func check(s: String) -> Int
            example "x" -> 0
            match s with
                | "hello" -> return 1
            end match
        end func
        """
        error = expect_type_error(source)
        assert "non-exhaustive" in error.message.lower()
        assert "default arm" in error.message

    def test_string_match_with_wildcard_ok(self):
        source = """
        func check(s: String) -> Int
            example "x" -> 0
            match s with
                | "hello" -> return 1
                | _ -> return 0
            end match
        end func
        """
        check_program(source)

    def test_list_match_without_default_errors(self):
        source = """
        func check(xs: List[Int]) -> Int
            example [1] -> 1
            match xs with
                | [] -> return 0
            end match
        end func
        """
        error = expect_type_error(source)
        assert "non-exhaustive" in error.message.lower()
        assert "default arm" in error.message

    def test_list_match_with_wildcard_ok(self):
        source = """
        func check(xs: List[Int]) -> Int
            example [1] -> 0
            match xs with
                | [] -> return 0
                | _ -> return 1
            end match
        end func
        """
        check_program(source)

    def test_list_match_empty_plus_rest_is_exhaustive(self):
        source = """
        func check(xs: List[Int]) -> Int
            example [1] -> 1
            match xs with
                | [] -> return 0
                | [x, ...rest] -> return x
            end match
        end func
        """
        check_program(source)

    def test_list_match_rest_only_is_exhaustive(self):
        source = """
        func check(xs: List[Int]) -> Int
            example [1] -> 1
            match xs with
                | [...rest] -> return length(rest)
            end match
        end func
        """
        check_program(source)

    def test_list_match_can_still_be_non_exhaustive_without_default(self):
        source = """
        func check(xs: List[Int]) -> Int
            example [1] -> 1
            match xs with
                | [] -> return 0
                | [x, y, ...rest] -> return x + y
            end match
        end func
        """
        error = expect_type_error(source)
        assert "non-exhaustive" in error.message.lower()
        assert "default arm" in error.message

    def test_list_match_constrained_head_element_requires_default(self):
        # [] covers the empty list and [true, ...rest] covers non-empty lists
        # whose head is true, but [false] stays unmatched.  A constrained
        # element must not be treated as covering its whole length class.
        source = """
        func check(xs: List[Bool]) -> Int
            example [] -> 0
            match xs with
                | [] -> return 0
                | [true, ...rest] -> return 1
            end match
        end func
        """
        error = expect_type_error(source)
        assert "non-exhaustive" in error.message.lower()
        assert "default arm" in error.message

    @pytest.mark.parametrize(
        ("element", "arms"),
        [
            ("(String, Int)", ["[]", "[(name, n), ...rest]"]),
            ("(String, Int)", ["[]", "[...rest, (name, n)]"]),
            ("Point", ["[]", "[Point(x, y), ...rest]"]),
            ("Point", ["[]", "[Point(x: a, ..)]", "[_, Point(_, _), ...]"]),
            ("Bool", ["[]", "[true, ...rest]", "[false, ...rest]"]),
            ("Option[Bool]", ["[]", "[None, ...]", "[Some(true), ...]"]),
            # The last element of a list of one is also its first.
            (
                "Bool",
                ["[]", "[_]", "[true, ...]", "[..., true]", "[false, ..., false]"],
            ),
        ],
    )
    def test_list_match_covered_by_element_patterns(self, element, arms):
        def source(patterns):
            lines = "".join(f"        | {pattern} -> 1\n" for pattern in patterns)
            return (
                "type Point = Point(x: Int, y: Int)\n"
                '@untested("exhaustiveness")\n'
                f"func check(xs: List[{element}]) -> Int\n"
                f"    return match xs with\n{lines}    end match\n"
                "end func\n"
            )

        if element == "Option[Bool]":
            expect_type_error(source(arms))
            arms = [*arms, "[Some(false), ...]"]
        check_program(source(arms))
        for index in range(len(arms)):
            error = expect_type_error(source(arms[:index] + arms[index + 1 :]))
            assert "default arm" in error.message

    def test_list_match_covers_only_the_lengths_its_patterns_reach(self):
        # A list of four can start with (true, true) and end with neither, which
        # no list of three can: prefix and suffix overlap there.
        source = """
        @untested("exhaustiveness")
        func check(xs: List[Bool]) -> Int
            return match xs with
                | [] -> 0
                | [_] -> 1
                | [_, _] -> 2
                | [_, _, _] -> 3
                | [true, _, ...] -> 4
                | [..., _, false] -> 5
                | [false, _, ..., true, true] -> 6
            end match
        end func
        """
        error = expect_type_error(source)
        assert "default arm" in error.message
        check_program(source.replace("true, true] -> 6", "_, true] -> 6"))

    def test_nested_list_match_names_the_missing_element(self):
        source = """
        @untested("exhaustiveness")
        func check(xs: Option[List[Bool]]) -> Int
            return match xs with
                | None -> 0
                | Some([]) -> 1
                | Some([true, ...]) -> 2
            end match
        end func
        """
        error = expect_type_error(source)
        assert "missing Some([false])" in error.message

    def test_list_match_catchall_head_with_rest_is_exhaustive(self):
        # The companion to the test above: a catch-all head with a rest does
        # cover its whole length class, so this stays exhaustive.
        source = """
        func check(xs: List[Bool]) -> Int
            example [] -> 0
            match xs with
                | [] -> return 0
                | [b, ...rest] -> return 1
            end match
        end func
        """
        check_program(source)

    @pytest.mark.parametrize(
        "scrutinee",
        [
            "Map[String, Int]",
            "MutableMap[String, Int]",
            "Vec[Int]",
            "Array[Int]",
            "Set[Int]",
            "Unit",
            "(Int) -> Int",
            "T",
        ],
    )
    def test_guarded_arms_do_not_cover_a_type_without_cases(self, scrutinee):
        params = "[T]" if scrutinee == "T" else ""

        def source(last_arm):
            return (
                '@untested("test")\n'
                f"func f{params}(x: {scrutinee}, flag: Bool) -> Int\n"
                "    match x with\n"
                f"        | y when flag -> return 1\n{last_arm}"
                "    end match\n"
                "end func\n"
            )

        error = expect_type_error(source(""))
        assert f"match on {scrutinee} requires a default arm" in error.message
        check_program(source("        | _ -> return 2\n"))


class TestTypecheckerPipelines:
    """Pipeline type checking tests."""

    def test_simple_pipeline(self):
        """Valid simple pipeline."""
        source = """
        func main() -> Int
            return [1, 2, 3] |> length
        end func
        """
        check_program(source)

    def test_pipeline_with_filter(self):
        """Valid pipeline with filter."""
        source = """
        func main() -> List[Int]
            return [1, 2, 3, 4] |> filter(_, fn(x: Int) -> x > 2)
        end func
        """
        check_program(source)

    def test_chained_pipeline(self):
        """Valid chained pipeline."""
        source = """
        func main() -> Int
            return [1, 2, 3]
                |> filter(_, fn(x: Int) -> x > 1)
                |> length
        end func
        """
        check_program(source)

    def test_qualified_pipeline_stage(self):
        """Qualified module functions can be used as pipeline stages."""
        source = """
        import Math

        func main() -> Int
            return -3 |> Math.abs
        end func
        """
        math_source = """
        func abs(x: Int) -> Int
            example -3 -> 3
            if x < 0 then
                return 0 - x
            end if
            return x
        end func
        """
        checker = TypeChecker()
        checker.check_program(parse(source), modules={"Math": parse(math_source)})

    def test_multiple_placeholders_must_match_each_parameter(self):
        """Each placeholder must satisfy the type of its parameter slot."""
        source = """
        func consume(x: Int, y: String) -> Int
            example 1, "a,b" -> 2
            return length(split(y, ","))
        end func

        func main() -> Int
            return 1 |> consume(_, _)
        end func
        """
        error = expect_type_error(source)
        assert "pipeline type mismatch" in error.message.lower()


class TestTypecheckerConstructors:
    """Constructor type checking tests."""

    def test_some_constructor(self):
        """Valid Some constructor."""
        source = """
        func main() -> Option[Int]
            return Some(42)
        end func
        """
        check_program(source)

    def test_none_constructor(self):
        """Valid None constructor."""
        source = """
        func main() -> Option[Int]
            return None
        end func
        """
        check_program(source)

    def test_unknown_constructor(self):
        """Unknown constructor produces error."""
        source = """
        func main() -> Int
            return Unknown(42)
        end func
        """
        error = expect_type_error(source)
        assert "unknown" in error.message.lower()

    def test_constructor_argument_type_mismatch_rejected(self):
        """Constructor arguments must match declared field types."""
        source = """
        type Point = Point(x: Int)

        func main() -> Point
            return Point("x")
        end func
        """
        error = expect_type_error(source)
        assert "expected Int" in error.message
        assert "String" in error.message

    def test_nested_generic_constructor_mismatch_rejected(self):
        """Nested generic constructor fields should validate their element types."""
        source = """
        type Box[T] = Box(items: List[T])

        func main() -> Box[Int]
            let box: Box[Int] = Box(["x"])
            return box
        end func
        """
        error = expect_type_error(source)
        assert "Box[Int]" in error.message
        assert "Box[String]" in error.message

    def test_nested_generic_constructor_return_mismatch_rejected(self):
        """Return annotations should reject ill-typed generic constructors."""
        source = """
        type Box[T] = Box(items: List[T])

        func main() -> Box[Int]
            return Box(["x"])
        end func
        """
        error = expect_type_error(source)
        assert "Box[Int]" in error.message
        assert "Box[String]" in error.message

    def test_nested_generic_constructor_infers_success_case(self):
        """Well-typed nested generic constructors should still infer correctly."""
        source = """
        type Box[T] = Box(items: List[T])

        func main() -> Box[Int]
            let box: Box[Int] = Box([1, 2, 3])
            return box
        end func
        """
        check_program(source)

    def test_constructor_rejects_incompatible_generic_function_value(self):
        """Concrete function fields must reject incompatible generic functions."""
        source = """
        type Handler = Handler(run: (Option[Int]) -> String)

        func main() -> Handler
            return Handler(unwrap)
        end func
        """
        error = expect_type_error(source)
        assert "mismatch" in error.message.lower()

    def test_constructor_allows_monomorphic_instantiation_of_generic_function_value(
        self,
    ):
        """Concrete function fields may instantiate compatible generic functions."""
        source = """
        type Renderer = Renderer(run: (Int) -> String)

        func main() -> Renderer
            return Renderer(to_string)
        end func
        """
        check_program(source)


class TestTypecheckerUserTypes:
    """User-defined type checking tests."""

    def test_custom_type(self):
        """Valid custom type definition."""
        source = """
        type Point = MkPoint(x: Int, y: Int)

        func main() -> Int
            let p: Point = MkPoint(1, 2)
            return 0
        end func
        """
        check_program(source)

    def test_duplicate_constructors_across_types_are_rejected(self):
        """Constructor names should stay unique across type definitions."""
        source = """
        type A = Same | OnlyA
        type B = Same | OnlyB

        func main() -> Int
            return 0
        end func
        """
        error = expect_type_error(source)
        assert "Constructor 'Same'" in str(error)
        assert "already defined" in str(error)

    def test_unknown_user_type_in_function_signature_rejected(self):
        """Unknown types in function signatures should fail during resolution."""
        source = """
        @untested("test")
        func id(x: Missing) -> Missing
            return x
        end func
        """
        error = expect_type_error(source)
        assert "Unknown type: 'Missing'" in str(error)

    def test_unknown_user_type_in_field_declaration_rejected(self):
        """Unknown field annotation types should be rejected."""
        source = """
        type Wrapper = Wrapper(value: Missing)

        func main() -> Int
            return 0
        end func
        """
        error = expect_type_error(source)
        assert "Unknown type: 'Missing'" in str(error)

    def test_wrong_user_type_arity_in_alias_rejected(self):
        """User-defined types must be used with the declared number of type args."""
        source = """
        type Box[T] = Box(value: T)
        type Alias = Box[Int, String]

        func main() -> Int
            return 0
        end func
        """
        error = expect_type_error(source)
        assert "Type 'Box' expects 1 type parameter(s) but got 2" in str(error)

    def test_mutually_recursive_user_types_still_typecheck(self):
        """Rejecting unknown types must not break recursive type declarations."""
        source = """
        type Left = Left(right: Right)
        type Right = Right(left: Left)

        func main() -> Int
            return 0
        end func
        """
        check_program(source)

    def test_unknown_user_type_in_trait_signature_rejected(self):
        """Trait signatures should reject unknown annotation types too."""
        source = """
        trait Bad
            func f(x: Missing) -> Int
        end trait
        """
        error = expect_type_error(source)
        assert "Unknown type: 'Missing'" in str(error)

    def test_wrong_user_type_arity_in_trait_signature_rejected(self):
        """Trait signatures should enforce declared generic arity."""
        source = """
        type Box[T] = Box(value: T)

        trait Bad
            func f(x: Box[Int, String]) -> Int
        end trait
        """
        error = expect_type_error(source)
        assert "Type 'Box' expects 1 type parameter(s) but got 2" in str(error)

    def test_self_outside_trait_signature_rejected(self):
        """`Self` should only be valid in trait method signatures."""
        source = """
        @untested("test")
        func id(x: Self) -> Self
            return x
        end func
        """
        error = expect_type_error(source)
        assert "Type 'Self' is only valid in trait method signatures" in str(error)

    @pytest.mark.parametrize(
        "field, accepted",
        [
            ("Map[Grows[Int], Int]", False),
            ("Set[Grows[Int]]", False),
            ("Map[Swaps[Int, List[Int]], Int]", False),
            ("Map[Nests[List[Int]], Int]", False),
            ("Map[Wraps[Int], Int]", True),
            ("Map[Swaps[Int, String], Int]", True),
            ("Map[Nests[Int], Int]", True),
            ("Map[Tagged[List[Int]], Int]", True),
        ],
    )
    def test_hash_key_that_recurs_at_other_arguments(self, field, accepted):
        """``Grows[Int]`` holds a ``Grows[List[Int]]``, so a list."""
        source = f"""
        type Grows[A] = G0 | G(x: A, rest: Grows[List[A]])
        type Wraps[A] = W0 | W(x: A, rest: Wraps[Option[A]])
        type Swaps[A, B] = S0 | S(x: A, rest: Swaps[B, A])
        type Nests[A] = N0 | N(x: A, rest: Nests[Nests[A]])
        type Tagged[A] = T0 | T(n: Int, rest: Tagged[List[A]])
        type Holder = Holder(value: {field})
        """
        if accepted:
            check_program(source)
        else:
            assert "must be hashable" in expect_type_error(source).message

    def test_with_rejects_a_field_named_twice(self):
        error = expect_type_error("""
        type P = P(x: Int, n: Int)
        func main() -> Unit
            let p = P(1, 2) with (x: 1, x: 2)
        end func
        """)
        assert "Field 'x' appears twice" in error.message


class TestTypeAliasArguments:
    """An alias's arguments belong to its use, not to its definition."""

    ALIASES = """
    type Two[A, B] = (A, B)
    type Same[T] = (T, T)
    type Index[K, V] = Map[K, V]
    type Holder[A, B] = Holder(p: Two[B, A])

    @untested("test")
    func swap[A, B](p: Two[A, B]) -> Two[B, A]
        return (p.1, p.0)
    end func

    @untested("test")
    func held[A, B](h: Holder[A, B]) -> A
        return h.p.1
    end func
    """

    @pytest.mark.parametrize(
        "binding",
        [
            'let q: (String, Int) = swap((1, "a"))',
            'let q: Two[String, Int] = swap((1, "a"))',
            'let h: Holder[Int, String] = Holder(("a", 1))\n let n: Int = held(h)',
            "let p: Same[Same[Int]] = ((1, 2), (3, 4))",
            'let m: Index[String, Index[String, Int]] = {"a": {"b": 1}}',
        ],
    )
    def test_accepted(self, binding):
        check_program(f"{self.ALIASES}\nfunc main() -> Unit\n{binding}\nend func\n")

    @pytest.mark.parametrize(
        "binding, declared",
        [
            ('let q: (Int, String) = swap((1, "a"))', "(Int, String)"),
            ('let h: Holder[Int, String] = Holder((1, "a"))', "Holder[Int, String]"),
            ("let p: Same[Same[Int]] = (1, 2)", "((Int, Int), (Int, Int))"),
        ],
    )
    def test_rejected(self, binding, declared):
        error = expect_type_error(
            f"{self.ALIASES}\nfunc main() -> Unit\n{binding}\nend func\n"
        )
        assert f"declared type {declared}, but the value has" in error.message

    @pytest.mark.parametrize(
        "aliases",
        [
            "type A[T] = (T, A[T])",
            "type A[T] = List[B[T]]\ntype B[T] = List[A[T]]",
            "type A[T] = (T, T)\ntype B = A[B]",
        ],
    )
    def test_a_recursive_definition_is_still_rejected(self, aliases):
        assert "Recursive type alias" in expect_type_error(aliases).message


class TestTraitSelfSubstitution:
    """Trait impl signatures should substitute `Self` structurally."""

    def test_impl_accepts_nested_self_in_params_and_returns(self):
        source = """
        trait Collectable
            func collect(self: Self, items: List[Self]) -> List[Self]
        end trait

        type Point = Point(x: Int)

        impl Collectable for Point
            func collect(self: Point, items: List[Point]) -> List[Point]
                example (Point(1), [Point(2)]) -> [Point(2)]
                return items
            end func
        end impl

        func main() -> Int
            example () -> 2
            let p: Point = Point(1)
            let ps: List[Point] = collect(p, [Point(2)])
            return ps[0].x
        end func
        """
        check_program(source)

    def test_impl_rejects_wrong_nested_self_return_type(self):
        source = """
        trait CloneList
            func clones(self: Self) -> List[Self]
        end trait

        type Point = Point(x: Int)

        impl CloneList for Point
            func clones(self: Point) -> List[Int]
                example Point(1) -> [1]
                return [self.x]
            end func
        end impl
        """
        error = expect_type_error(source)
        assert "return type mismatch" in str(error)
        assert "expected List[Point], got List[Int]" in str(error)


class TestImplSignatures:
    """An impl must take what its trait promises, and a call must reach it."""

    @staticmethod
    def _impl(trait_param, impl_param, argument):
        return f"""
        trait Sc
            func scale(self, k: {trait_param}) -> Float
        end trait
        type C = C(x: Int)
        impl Sc for C
            func scale(self, k: {impl_param}) -> Float
                example C(1), {argument} -> 1.0
                return 1.0
            end func
        end impl
        """

    @pytest.mark.parametrize(
        "trait_param, impl_param, argument",
        [
            ("Float", "Int", "1"),
            ("List[Float]", "List[Int]", "[1]"),
            ("(Int) -> Float", "(Int) -> Int", "fn(n: Int) -> n"),
            ("() -> Unit with io", "() -> Unit", "fn() -> ()"),
            # Sound, but a dispatched call would pass the Int on unconverted.
            ("Int", "Float", "1"),
        ],
    )
    def test_parameter_type_must_match(self, trait_param, impl_param, argument):
        error = expect_type_error(self._impl(trait_param, impl_param, argument))
        assert "parameter 2 type mismatch" in error.message
        check_program(self._impl(trait_param, trait_param, argument))

    @pytest.mark.parametrize("params", ["", "n: Int", "xs: List[Self], me: Self"])
    def test_trait_method_needs_a_receiver(self, params):
        error = expect_type_error(f"trait A\n    func mk({params}) -> Int\nend trait\n")
        assert "Trait method 'mk' has no receiver" in error.message

    def test_receiver_of_another_type_cannot_be_reached(self):
        def source(target):
            return f"""
            trait Area
                func area(shape: Circle) -> Int
            end trait
            type Circle = Circle(r: Int)
            type Square = Square(s: Int)
            impl Area for {target}
                func area(shape: Circle) -> Int
                    example Circle(1) -> 1
                    return shape.r
                end func
            end impl
            """

        check_program(source("Circle"))
        error = expect_type_error(source("Square"))
        assert "'area' takes Circle first" in error.message

    def test_receiver_can_be_an_instance_of_the_generic_target(self):
        # A generic type has no other way to implement a trait: `self` would
        # be a `Box` without its type argument.
        def source(argument):
            return f"""
            trait Size
                func size_of(box: Box[Int]) -> Int
            end trait
            type Box[T] = Box(v: T)
            impl Size for Box
                func size_of(box: Box[Int]) -> Int
                    example Box(1) -> 1
                    return box.v
                end func
            end impl
            func main() -> Unit
                print(size_of(Box({argument})))
                print(Box({argument}).size_of())
            end func
            """

        check_program(source("1"))
        error = expect_type_error(source('"a"'))
        assert "expected Box[Int], got Box[String]" in error.message


class TestUserTypeVariance:
    """Variance soundness for user-defined generic types (#616)."""

    def test_mutable_array_field_rejects_covariant_assign(self):
        source = """
        type Box[T] = Box(items: Array[T])

        func main() -> Int
            let ib: Box[Int] = Box(array_new(2, 0))
            let fb: Box[Float] = ib
            return 0
        end func
        """
        error = expect_type_error(source)
        assert "Box" in str(error)

    def test_immutable_list_field_allows_covariant_assign(self):
        source = """
        type Wrapper[T] = Wrapper(items: List[T])

        func main() -> Int
            let iw: Wrapper[Int] = Wrapper([1, 2])
            let fw: Wrapper[Float] = iw
            return 0
        end func
        """
        check_program(source)

    def test_vec_field_makes_param_invariant(self):
        source = """
        type Container[T] = Container(data: Vec[T])

        func main() -> Int
            let ints: Vec[Int] = vec_new()
            let ic: Container[Int] = Container(ints)
            let fc: Container[Float] = ic
            return 0
        end func
        """
        error = expect_type_error(source)
        assert "Container" in str(error)

    def test_set_field_makes_param_invariant(self):
        source = """
        type Holder[T] = Holder(vals: Set[T])

        func main() -> Int
            let ints: Set[Int] = set_new()
            let ih: Holder[Int] = Holder(ints)
            let fh: Holder[Float] = ih
            return 0
        end func
        """
        error = expect_type_error(source)
        assert "Holder" in str(error)

    def test_nested_mutable_in_list_makes_param_invariant(self):
        source = """
        type Nested[T] = Nested(rows: List[Array[T]])

        func main() -> Int
            let ni: Nested[Int] = Nested([])
            let nf: Nested[Float] = ni
            return 0
        end func
        """
        error = expect_type_error(source)
        assert "Nested" in str(error)

    def test_nested_covariant_usertype_stays_covariant(self):
        source = """
        type Box[T] = Box(items: List[T])
        type Wrap[T] = Wrap(box: Box[T])

        func main() -> Int
            let wi: Wrap[Int] = Wrap(Box([1, 2]))
            let wf: Wrap[Float] = wi
            return 0
        end func
        """
        check_program(source)

    def test_recursive_usertype_with_direct_typevar_field_is_invariant(self):
        source = """
        type Node[T] = Node(next: Option[Node[T]], value: T)

        func main() -> Int
            let ni: Node[Int] = Node(None, 1)
            let nf: Node[Float] = ni
            return 0
        end func
        """
        error = expect_type_error(source)
        assert "Node" in str(error)

    def test_async_field_infers_constructor_type_vars(self):
        source = """
        type TaskBox[T] = TaskBox(job: Async[Array[T]])

        async func build() -> Array[Int]
            return array_new(1, 0)
        end func

        @untested("review")
        func main() -> Int
            let ti: TaskBox[Int] = TaskBox(build())
            return 0
        end func
        """
        check_program(source)

    def test_async_wrapper_propagates_nested_invariance(self):
        source = """
        type TaskBox[T] = TaskBox(job: Async[Array[T]])

        async func build() -> Array[Int]
            return array_new(1, 0)
        end func

        func main() -> Int
            let ti: TaskBox[Int] = TaskBox(build())
            let tf: TaskBox[Float] = ti
            return 0
        end func
        """
        error = expect_type_error(source)
        assert "declared type TaskBox[Float]" in str(error)
        assert "value has type TaskBox[Int]" in str(error)

    def test_no_type_params_no_issue(self):
        source = """
        type Point = Point(x: Int, y: Int)

        func main() -> Int
            let p: Point = Point(1, 2)
            return 0
        end func
        """
        check_program(source)

    def test_imported_type_keeps_its_own_variance_beside_a_local_namesake(self):
        library = parse("""
        export type Cell[T] = MkA(a: Array[T])
        export @untested("test") func mk(a: Array[Int]) -> Cell[Int]
            return MkA(a)
        end func
        """)
        local = "type Cell[T] = LC(xs: List[T])\n"
        main = """
        type Wrap[T] = W(c: ACell[T])
        func main() -> Unit
            let ints: Wrap[Int] = W(mk(array_from_list([1])))
            let floats: Wrap[Float] = ints
        end func
        """
        for namesake in ("", local):
            program = parse(f"import A (Cell as ACell, mk)\n{namesake}{main}")
            with pytest.raises(GenoTypeError, match=r"Wrap\[Float\]"):
                TypeChecker().check_program(program, modules={"A": library})


class TestTypecheckerNamedArgs:
    """Named argument type checking tests."""

    def test_valid_named_args(self):
        """Valid named arguments."""
        source = """
        func greet(name: String, greeting: String) -> String
            example "Alice", "Hi" -> "Hi"
            return greeting
        end func

        func main() -> String
            return greet(greeting: "Hello", name: "World")
        end func
        """
        check_program(source)

    def test_unknown_param_name(self):
        """Unknown parameter name produces error."""
        source = """
        func add(a: Int, b: Int) -> Int
            example 1, 2 -> 3
            return a + b
        end func

        func main() -> Int
            return add(x: 1, y: 2)
        end func
        """
        error = expect_type_error(source)
        assert (
            "unknown" in error.message.lower() or "parameter" in error.message.lower()
        )


class TestTypecheckerNamedArgsRequired:
    """Tests for requiring named arguments with 3+ parameters."""

    def test_three_params_positional_fails(self):
        """Positional args with 3+ params produces error."""
        source = """
        func make_point(x: Int, y: Int, z: Int) -> Int
            example 1, 2, 3 -> 6
            return x + y + z
        end func

        func main() -> Int
            return make_point(1, 2, 3)
        end func
        """
        error = expect_type_error(source)
        assert "named arguments" in error.message.lower()

    def test_three_params_named_passes(self):
        """Named args with 3+ params passes."""
        source = """
        func make_point(x: Int, y: Int, z: Int) -> Int
            example 1, 2, 3 -> 6
            return x + y + z
        end func

        func main() -> Int
            return make_point(x: 1, y: 2, z: 3)
        end func
        """
        check_program(source)  # Should not raise

    def test_two_params_positional_passes(self):
        """Positional args with 2 params is allowed."""
        source = """
        func add(a: Int, b: Int) -> Int
            example 1, 2 -> 3
            return a + b
        end func

        func main() -> Int
            return add(1, 2)
        end func
        """
        check_program(source)  # Should not raise

    def test_builtin_three_params_named(self):
        """Built-in with 3+ params requires named args."""
        source = """
        func main() -> Int
            return fold(list: [1, 2, 3], initial: 0, reducer: fn(acc: Int, x: Int) -> acc + x)
        end func
        """
        check_program(source)  # Should not raise

    def test_builtin_three_params_positional_fails(self):
        """Built-in with 3+ params without named args fails."""
        source = """
        func main() -> Int
            return fold([1, 2, 3], 0, fn(acc: Int, x: Int) -> acc + x)
        end func
        """
        error = expect_type_error(source)
        assert "named arguments" in error.message.lower()


class TestTypecheckerBuiltins:
    """Built-in function type checking tests."""

    def test_length(self):
        """Type check length function."""
        source = """
        func main() -> Int
            return length([1, 2, 3])
        end func
        """
        check_program(source)

    def test_length_accepts_builtin_named_arg(self):
        """length accepts its registered builtin parameter name."""
        source = """
        func main() -> Int
            return length(list: [1, 2, 3])
        end func
        """
        check_program(source)

    def test_length_rejects_unknown_named_arg(self):
        """length should reject unknown named arguments before runtime."""
        source = """
        func main() -> Int
            return length(foo: [1, 2, 3])
        end func
        """
        error = expect_type_error(source)
        assert "Unknown parameter name: foo" in error.message

    def test_range_accepts_builtin_named_args(self):
        """range accepts its registered builtin parameter names."""
        source = """
        func main() -> Int
            let xs: List[Int] = range(start: 1, 4)
            return length(xs)
        end func
        """
        check_program(source)

    def test_range_accepts_third_positional_arg(self):
        """range still accepts positional step as its third argument."""
        source = """
        func main() -> Int
            let xs: List[Int] = range(1, 10, 2)
            return length(xs)
        end func
        """
        check_program(source)

    def test_range_rejects_unknown_named_args(self):
        """range should reject unknown named arguments before runtime."""
        source = """
        func main() -> Int
            let xs: List[Int] = range(foo: 1, bar: 3)
            return length(xs)
        end func
        """
        error = expect_type_error(source)
        assert "Unknown parameter name: foo" in error.message

    def test_range_rejects_mixed_unknown_named_arg(self):
        """range should reject unknown names even with positional args."""
        source = """
        func main() -> Int
            let xs: List[Int] = range(1, nope: 5)
            return length(xs)
        end func
        """
        error = expect_type_error(source)
        assert "Unknown parameter name: nope" in error.message

    def test_range_rejects_named_step_arg(self):
        """range step remains positional-only in the source builtin table."""
        source = """
        func main() -> Int
            let xs: List[Int] = range(start: 1, 10, step: 2)
            return length(xs)
        end func
        """
        error = expect_type_error(source)
        assert "Unknown parameter name: step" in error.message

    def test_head(self):
        """Type check head function."""
        source = """
        func main() -> Int
            return head([1, 2, 3])
        end func
        """
        check_program(source)

    def test_map_function(self):
        """Type check map function."""
        source = """
        func main() -> List[Int]
            return map([1, 2, 3], fn(x: Int) -> x * 2)
        end func
        """
        check_program(source)

    def test_filter(self):
        """Type check filter function."""
        source = """
        func main() -> List[Int]
            return filter([1, 2, 3], fn(x: Int) -> x > 1)
        end func
        """
        check_program(source)

    def test_fold(self):
        """Type check fold function with named args (3+ params require named args)."""
        source = """
        func main() -> Int
            return fold(list: [1, 2, 3], initial: 0, reducer: fn(acc: Int, x: Int) -> acc + x)
        end func
        """
        check_program(source)

    def test_list_group_by_return_type(self):
        """list_group_by returns List[(K, List[T])], not List[List[T]]."""
        source = """
        func classify(x: Int) -> Int
            example 1 -> 0
            return x
        end func

        func main() -> List[(Int, List[Int])]
            return list_group_by([1, 2, 3], classify)
        end func
        """
        check_program(source)

    def test_list_group_by_wrong_return_type_rejected(self):
        """list_group_by with old List[List[T]] return type should fail."""
        source = """
        func classify(x: Int) -> Int
            example 1 -> 0
            return x
        end func

        func main() -> List[List[Int]]
            return list_group_by([1, 2, 3], classify)
        end func
        """
        expect_type_error(source)


class TestTypecheckerTuples:
    """Tuple type checking tests."""

    def test_unit_type(self):
        """Unit type (empty tuple)."""
        source = """
        func main() -> Unit
            return ()
        end func
        """
        check_program(source)


class TestTypecheckerPatternExhaustiveness:
    """Recursive exhaustiveness checks for match patterns."""

    def test_nested_option_result_match_is_non_exhaustive(self):
        source = """
        func unwrap(opt: Option[Result[Int, String]]) -> Int
            example Some(Ok(5)) -> 5
            example Some(Err("oops")) -> -1
            example None -> 0
            match opt with
                | Some(Ok(x)) -> return x
                | None -> return 0
            end match
        end func
        """
        error = expect_type_error(source)
        assert "non-exhaustive patterns" in error.message.lower()
        assert "Some(Err(<string>))" in error.message

    def test_nested_option_result_match_is_exhaustive(self):
        source = """
        func unwrap(opt: Option[Result[Int, String]]) -> Int
            example Some(Ok(5)) -> 5
            example Some(Err("oops")) -> -1
            example None -> 0
            match opt with
                | Some(Ok(x)) -> return x
                | Some(Err(_)) -> return -1
                | None -> return 0
            end match
        end func
        """
        check_program(source)

    def test_multi_field_constructor_coverage_is_checked(self):
        source = """
        type Pair = Pair(left: Option[Int], right: Option[Int])

        func classify(pair: Pair) -> Int
            example Pair(Some(1), Some(2)) -> 1
            match pair with
                | Pair(Some(_), _) -> return 1
                | Pair(_, Some(_)) -> return 2
            end match
        end func
        """
        error = expect_type_error(source)
        assert "non-exhaustive patterns" in error.message.lower()
        assert "Pair(None, None)" in error.message

    def test_guarded_arm_does_not_count_as_exhaustive(self):
        source = """
        func guarded(opt: Option[Int]) -> Int
            example Some(1) -> 1
            example None -> 0
            match opt with
                | Some(x) when x > 0 -> return x
                | None -> return 0
            end match
        end func
        """
        error = expect_type_error(source)
        assert "non-exhaustive patterns" in error.message.lower()

    def test_wide_tuple_match_does_not_split_every_column(self, monkeypatch):
        width = 26
        arms = [
            ", ".join("true" if i == k else "_" for i in range(width))
            for k in range(width)
        ]

        def source(last):
            rows = "".join(f"        | ({arm}) -> return 0\n" for arm in [*arms, last])
            return (
                f'@untested("test")\nfunc f(x: ({", ".join(["Bool"] * width)}))'
                f" -> Int\n    match x with\n{rows}    end match\nend func\n"
            )

        calls = 0
        search = TypeChecker._find_missing_pattern_vectors

        def bounded(*args, **kwargs):
            nonlocal calls
            calls += 1
            assert calls < 10 * width, "the search splits exponentially"
            return search(*args, **kwargs)

        monkeypatch.setattr(TypeChecker, "_find_missing_pattern_vectors", bounded)
        check_program(source(", ".join(["false"] * width)))
        calls = 0
        error = expect_type_error(source(", ".join(["false"] * (width - 1) + ["true"])))
        assert f"missing ({', '.join(['false'] * width)})" in error.message


class TestNestedListExhaustivenessWitness:
    """Nested list-in-ADT witnesses should cite the list structure, not '_'."""

    def test_option_list_empty_only_cites_nonempty(self):
        source = """
        func check(opt: Option[List[Int]]) -> Int
            example None -> 0
            match opt with
                | Some([]) -> return 0
                | None -> return -1
            end match
        end func
        """
        error = expect_type_error(source)
        assert "Some([_, ...])" in error.message

    def test_option_list_nonempty_only_cites_empty(self):
        source = """
        func check(opt: Option[List[Int]]) -> Int
            example None -> 0
            match opt with
                | Some([x, ...rest]) -> return x
                | None -> return -1
            end match
        end func
        """
        error = expect_type_error(source)
        assert "Some([])" in error.message

    def test_option_list_both_covered_passes(self):
        source = """
        func check(opt: Option[List[Int]]) -> Int
            example None -> 0
            match opt with
                | Some([]) -> return 0
                | Some([x, ...rest]) -> return x
                | None -> return -1
            end match
        end func
        """
        check_program(source)

    def test_option_list_singleton_only_is_still_non_exhaustive(self):
        source = """
        func check(opt: Option[List[Int]]) -> Int
            example None -> 0
            match opt with
                | Some([]) -> return 0
                | Some([x]) -> return x
                | None -> return -1
            end match
        end func
        """
        error = expect_type_error(source)
        assert "non-exhaustive" in error.message.lower()
        assert "Some(" in error.message

    def test_nested_list_coverage_still_checks_later_constructor_fields(self):
        source = """
        type Pair = Pair(xs: List[Int], flag: Bool)

        func check(p: Pair) -> Int
            example Pair([], true) -> 0
            match p with
                | Pair([], true) -> return 0
                | Pair([x, ...rest], false) -> return x
            end match
        end func
        """
        error = expect_type_error(source)
        assert "non-exhaustive" in error.message.lower()
        assert "Pair(" in error.message


class TestTypedExhaustivenessWitness:
    """Witness messages should include typed placeholders for open fields."""

    def test_nested_int_in_adt_shows_typed_witness(self):
        source = """
        type Wrap = Wrap(val: Int) | Empty

        func get(w: Wrap) -> Int
            example Wrap(1) -> 1
            example Empty -> 0
            match w with
                | Empty -> return 0
            end match
        end func
        """
        error = expect_type_error(source)
        assert "non-exhaustive" in error.message.lower()
        assert "Wrap(<int>)" in error.message

    def test_tuple_field_in_adt_shows_typed_tuple_witness(self):
        source = """
        type Wrap = Wrap(pair: (Int, String)) | Empty

        func get(w: Wrap) -> Int
            example Wrap((1, "ok")) -> 1
            example Empty -> 0
            match w with
                | Empty -> return 0
            end match
        end func
        """
        error = expect_type_error(source)
        assert "non-exhaustive" in error.message.lower()
        assert "Wrap((<int>, <string>))" in error.message


class TestTypecheckerMapBuiltins:
    """Map builtin typing tests."""

    def test_map_pair_builtins_use_tuple_pairs(self):
        source = """
        func main() -> String
            let m: Map[Int, String] = map_from_list([(1, "one"), (2, "two")])
            let entries: List[(Int, String)] = map_entries(m)
            let rebuilt: Map[Int, String] = map_from_entries(entries)
            match map_get(rebuilt, 2) with
                | Some(text) -> return text
                | None -> return "missing"
            end match
        end func
        """
        check_program(source)

    def test_map_from_list_rejects_wrong_value_type(self):
        source = """
        func main() -> Int
            let m: Map[Int, String] = map_from_list([(1, 2)])
            return 0
        end func
        """
        error = expect_type_error(source)
        assert "mismatch" in error.message.lower()

    def test_map_rejects_unhashable_list_key_type(self):
        source = """
        func main() -> Int
            let m0: Map[List[Int], Int] = map_from_entries([])
            let k: List[Int] = [1]
            let m: Map[List[Int], Int] = map_insert(map: m0, key: k, value: 2)
            match map_get(m, k) with
                | Some(v) -> return v
                | None -> return 0
            end match
        end func
        """
        error = expect_type_error(source)
        assert "Map key type must be hashable, got List[Int]" in error.message

    def test_map_from_entries_rejects_inferred_unhashable_key_type(self):
        source = """
        func main() -> Int
            let m = map_from_entries([([1], 2)])
            return length(map_entries(m))
        end func
        """
        error = expect_type_error(source)
        assert "Map key type must be hashable, got List[Int]" in error.message

    def test_mutable_map_rejects_unhashable_list_key_type(self):
        source = """
        func main() -> Int
            var m: MutableMap[List[Int], Int] = mutable_map_new()
            let k: List[Int] = [1]
            mutable_map_set(map: m, key: k, value: 2)
            match mutable_map_get(m, k) with
                | Some(v) -> return v
                | None -> return 0
            end match
        end func
        """
        error = expect_type_error(source)
        assert "MutableMap key type must be hashable, got List[Int]" in error.message

    def test_set_rejects_unhashable_list_element_type(self):
        source = """
        func main() -> Int
            var s: Set[List[Int]] = set_new()
            set_add(s, [1])
            return set_size(s)
        end func
        """
        error = expect_type_error(source)
        assert "Set element type must be hashable, got List[Int]" in error.message

    def test_set_from_list_rejects_inferred_unhashable_element_type(self):
        source = """
        func main() -> Int
            let s = set_from_list([[1], [2]])
            return set_size(s)
        end func
        """
        error = expect_type_error(source)
        assert "Set element type must be hashable, got List[Int]" in error.message

    @pytest.mark.parametrize(
        "expression, message",
        [
            ("set_contains(set_from_list([]), [1])", "Set element type"),
            ("set_contains(set: set_from_list([]), item: [1])", "Set element type"),
            ("[1] in set_from_list([])", "Set element type"),
            ("[1] in {}", "Map key type"),
            ("map_contains_key({}, [1])", "Map key type"),
            ("{}[[1]]", "Map key type"),
        ],
    )
    def test_empty_collection_takes_no_unhashable_key(self, expression, message):
        """The other operand settles an empty collection's key type."""
        source = f"""
        func main() -> Unit with io
            print({expression})
        end func
        """
        error = expect_type_error(source)
        assert f"{message} must be hashable, got List[Int]" in error.message

    def test_empty_collection_accepts_a_hashable_key(self):
        check_program("""
        func main() -> Unit with io
            print(set_contains(set_from_list([]), (1, Some("a"))))
            print("a" in set_from_list([]))
            print(1 in {})
            print(map_get({}, 1).is_none())
            print(contains(list: [], element: [1]))
            print([1] in [])
        end func
        """)

    def test_set_allows_hashable_option_element_type(self):
        source = """
        func main() -> Int
            var s: Set[Option[Int]] = set_new()
            set_add(s, Some(1))
            set_add(s, None)
            return set_size(s)
        end func
        """
        check_program(source)

    def test_list_pair_builtins_use_tuple_pairs(self):
        source = """
        func main() -> Int
            let zipped: List[(Int, Int)] = list_zip([1, 2], [3, 4])
            let numbered: List[(Int, String)] = list_enumerate(["go"])
            let (left, right): (Int, Int) = zipped[0]
            let (idx, text): (Int, String) = numbered[0]
            return left + right + idx + length(text)
        end func
        """
        check_program(source)

    def test_stdlib_list_module_typechecks(self):
        source = Path("geno/std/List.geno").read_text(encoding="utf-8")
        program = parse(source, filename="geno/std/List.geno")
        type_check(program)


class TestTypecheckerReturnPathAnalysis:
    """Return path analysis tests."""

    def test_missing_return_simple(self):
        """Function with no return statement produces error."""
        source = """
        func bad() -> Int
            example () -> 5
            let x: Int = 5
        end func
        """
        error = expect_type_error(source)
        assert "may not return" in error.message.lower()

    def test_missing_return_in_if_branch(self):
        """Function missing return in one if branch produces error."""
        source = """
        func bad(x: Int) -> Int
            example 1 -> 1
            if x > 0 then
                return 1
            else
                let y: Int = 0
            end if
        end func
        """
        error = expect_type_error(source)
        assert "may not return" in error.message.lower()

    def test_return_in_both_branches(self):
        """Function with return in both branches passes."""
        source = """
        func good(x: Int) -> Int
            example 1 -> 1
            if x > 0 then
                return 1
            else
                return 0
            end if
        end func
        """
        check_program(source)  # Should not raise

    def test_panic_in_else_branch_counts_as_return(self):
        """Throwing in one branch satisfies return-path analysis."""
        source = """
        func good(x: Int) -> Int
            example 1 -> 1
            if x > 0 then
                return x
            else
                panic("negative")
            end if
        end func
        """
        check_program(source)  # Should not raise

    def test_return_in_match(self):
        """Function with return in all match arms passes."""
        source = """
        func unwrap(opt: Option[Int]) -> Int
            example Some(5) -> 5
            match opt with
                | Some(x) -> return x
                | None -> return 0
            end match
        end func
        """
        check_program(source)  # Should not raise

    def test_missing_return_in_match_arm(self):
        """Function missing return in match arm produces error."""
        source = """
        func bad(opt: Option[Int]) -> Int
            example Some(5) -> 5
            match opt with
                | Some(x) -> return x
                | None -> let y: Int = 0
            end match
        end func
        """
        error = expect_type_error(source)
        assert "may not return" in error.message.lower()

    def test_unit_function_no_return_ok(self):
        """Unit function without explicit return is ok."""
        source = """
        func do_nothing() -> Unit
            example () -> ()
            let x: Int = 5
        end func
        """
        check_program(source)  # Should not raise


class TestTypecheckerSpecTypechecking:
    """Specification clause type checking tests."""

    def test_requires_must_be_bool(self):
        """Requires clause must be Bool."""
        source = """
        func bad(x: Int) -> Int
            requires x
            example 5 -> 5
            return x
        end func
        """
        error = expect_type_error(source)
        assert "requires" in error.message.lower()
        assert "bool" in error.message.lower()

    def test_ensures_must_be_bool(self):
        """Ensures clause must be Bool."""
        source = """
        func bad(x: Int) -> Int
            ensures result
            example 5 -> 5
            return x
        end func
        """
        error = expect_type_error(source)
        assert "ensures" in error.message.lower()
        assert "bool" in error.message.lower()

    def test_valid_requires(self):
        """Valid requires clause passes."""
        source = """
        func good(x: Int) -> Int
            requires x > 0
            example 5 -> 5
            return x
        end func
        """
        check_program(source)  # Should not raise

    def test_valid_ensures_with_result(self):
        """Valid ensures clause with result passes."""
        source = """
        func good(x: Int) -> Int
            ensures result > 0
            example 5 -> 6
            return x + 1
        end func
        """
        check_program(source)  # Should not raise

    @pytest.mark.parametrize(
        ("source", "binding_kind"),
        [
            (
                """
        func bad(result: Int) -> Int
            ensures result > 0
            example 5 -> 6
            return result + 1
        end func
        """,
                "parameter",
            ),
            (
                """
        func bad(x: Int) -> Int
            ensures result > 0
            example 5 -> 6
            let result: Int = x + 1
            return result
        end func
        """,
                "binding",
            ),
            (
                """
        func bad(values: List[Int]) -> Int
            ensures result > 0
            example [1] -> 1
            match values with
                | [result, ...rest] -> return result
                | [] -> return 0
            end match
        end func
        """,
                "pattern binding",
            ),
        ],
    )
    def test_ensures_reserves_result_for_return_value(
        self, source: str, binding_kind: str
    ):
        error = expect_type_error(source)
        assert "`result` is reserved" in error.message
        assert binding_kind in error.message

    def test_print_builtin_typechecks(self):
        """Print builtin is properly typechecked."""
        source = """
        func main() -> Unit
            print(42)
        end func
        """
        check_program(source)  # Should not raise


class TestReviewFixes:
    """Tests for codebase review fixes."""

    def test_for_loop_over_array_accepted(self):
        """For loop over Array[T] should type check successfully."""
        source = """
        func main() -> Int
            let arr: Array[Int] = array_from_list([1, 2, 3])
            var total: Int = 0
            for x: Int in arr do
                total = total + x
            end for
            return total
        end func
        """
        check_program(source)  # Should not raise

    def test_duplicate_param_names_rejected(self):
        """Duplicate parameter names should be rejected."""
        source = """
        func bad(x: Int, x: Int) -> Int
            example 1, 2 -> 3
            return x + x
        end func
        """
        err = expect_type_error(source)
        assert "Duplicate parameter name" in str(err)

    def test_length_user_defined_not_special_cased(self):
        """User-defined 'length' function should not get builtin special-casing."""
        source = """
        func length(x: Int) -> Int
            example 5 -> 5
            return x
        end func

        func main() -> Int
            return length(42)
        end func
        """
        check_program(source)  # Should not raise


class TestFieldAccessSoundness:
    """Regression tests for field access on multi-variant sum types."""

    def test_single_variant_field_access_allowed(self):
        """Field access on a single-variant type should work."""
        source = """
        type Point = Point(x: Int, y: Int)

        func get_x(p: Point) -> Int
            example Point(3, 4) -> 3
            return p.x
        end func
        """
        check_program(source)  # Should not raise

    def test_multi_variant_shared_field_allowed(self):
        """Field access is OK if the field exists on ALL variants."""
        source = """
        type Shape = Circle(name: String, radius: Int) | Square(name: String, side: Int)

        func get_name(s: Shape) -> String
            example Circle("c", 1) -> "c"
            return s.name
        end func
        """
        check_program(source)  # Should not raise

    def test_multi_variant_missing_field_rejected(self):
        """Field access must be rejected if the field is missing from any variant."""
        source = """
        type Shape = Circle(radius: Int) | Square(side: Int)

        func get_radius(s: Shape) -> Int
            example Circle(5) -> 5
            return s.radius
        end func
        """
        err = expect_type_error(source)
        assert "does not exist on all variants" in str(err)
        assert "Square" in str(err)

    def test_multi_variant_no_fields_variant_rejected(self):
        """Field access rejected when one variant has no fields at all."""
        source = """
        type MaybeInt = HasValue(value: Int) | Empty

        func get_val(m: MaybeInt) -> Int
            example HasValue(5) -> 5
            return m.value
        end func
        """
        err = expect_type_error(source)
        assert "does not exist on all variants" in str(err)
        assert "Empty" in str(err)

    def test_multi_variant_shared_field_type_mismatch_rejected(self):
        """Shared fields must resolve to the same type on every variant."""
        source = """
        type Shape = Circle(name: String) | Square(name: Int)

        func get_name(s: Shape) -> String
            example Circle("c") -> "c"
            return s.name
        end func
        """
        err = expect_type_error(source)
        assert "inconsistent types" in str(err)
        assert "Circle: String" in str(err)
        assert "Square: Int" in str(err)

    def test_single_variant_generic_field_access_uses_concrete_type_args(self):
        """Generic field access should substitute concrete type arguments."""
        source = """
        type Box[T] = Box(value: T)

        func wrong(box: Box[Int]) -> String
            example Box(1) -> "1"
            return box.value
        end func
        """
        err = expect_type_error(source)
        assert "String" in str(err)
        assert "Int" in str(err)

    def test_single_variant_missing_field_reports_direct_error(self):
        """Single-variant types should not suggest pattern matching."""
        source = """
        type Point = Point(x: Int)

        func get_y(p: Point) -> Int
            example Point(1) -> 1
            return p.y
        end func
        """
        err = expect_type_error(source)
        assert "Unknown field 'y' on type Point" in str(err)
        assert "pattern matching" not in str(err)

    def test_field_assignment_on_non_record_target_rejected(self):
        """Field assignment should fail on non-user-defined targets."""
        source = """
        func main() -> Int
            example () -> 0
            var x: Int = 0
            x.y = 1
            return x
        end func
        """
        err = expect_type_error(source)
        assert "Cannot assign field 'y' on type Int" in str(err)


# ---------------------------------------------------------------------------
# Index assignment type errors (lines 1911-1943)
# ---------------------------------------------------------------------------


class TestIndexAssignmentErrors:
    def test_index_assignment_requires_mutable_binding(self):
        source = """
        func main() -> Int
            let arr: Array[Int] = array_new(1, 0)
            arr[0] = 1
            return array_get(arr, 0)
        end func
        """
        err = expect_type_error(source)
        assert "immutable variable: arr" in str(err)

    def test_nested_index_assignment_requires_mutable_root(self):
        source = """
        type Box = Box(items: Array[Int])

        func main() -> Int
            let box: Box = Box(array_new(1, 0))
            box.items[0] = 1
            return array_get(box.items, 0)
        end func
        """
        err = expect_type_error(source)
        assert "immutable variable: box" in str(err)

    def test_index_assignment_allows_mutable_binding(self):
        source = """
        func main() -> Int
            var arr: Array[Int] = array_new(1, 0)
            arr[0] = 1
            return array_get(arr, 0)
        end func
        """
        check_program(source)

    def test_vec_non_int_index(self):
        source = """
        func main() -> Int
            example () -> 0
            var v: Vec[Int] = vec_new()
            v["bad"] = 1
            return 0
        end func
        """
        err = expect_type_error(source)
        assert "Int" in str(err) or "index" in str(err).lower()

    def test_vec_wrong_value_type(self):
        source = """
        func main() -> Int
            example () -> 0
            var v: Vec[Int] = vec_new()
            vec_push(v, 1)
            v[0] = "string"
            return 0
        end func
        """
        err = expect_type_error(source)
        assert "mismatch" in str(err).lower()

    def test_index_assign_on_non_indexable(self):
        source = """
        func main() -> Int
            example () -> 0
            var x: Int = 5
            x[0] = 1
            return 0
        end func
        """
        err = expect_type_error(source)
        assert "Cannot use index assignment" in str(err) or "index" in str(err).lower()


# ---------------------------------------------------------------------------
# Field assignment type errors (lines 1952-1975)
# ---------------------------------------------------------------------------


class TestFieldAssignmentErrors:
    def test_field_assignment_requires_mutable_binding(self):
        source = """
        type Box = Box(value: Int)
        func main() -> Int
            let b = Box(1)
            b.value = 2
            return b.value
        end func
        """
        err = expect_type_error(source)
        assert "immutable variable: b" in str(err)

    def test_field_assignment_allows_mutable_binding(self):
        source = """
        type Box = Box(value: Int)
        func main() -> Int
            var b = Box(1)
            b.value = 2
            return b.value
        end func
        """
        check_program(source)

    def test_field_type_mismatch(self):
        source = """
        type Point = Point(x: Int, y: Int)
        func main() -> Int
            example () -> 0
            var p: Point = Point(1, 2)
            p.x = "wrong"
            return 0
        end func
        """
        err = expect_type_error(source)
        assert "mismatch" in str(err).lower()

    def test_no_such_field(self):
        source = """
        type Point = Point(x: Int, y: Int)
        func main() -> Int
            example () -> 0
            var p: Point = Point(1, 2)
            p.z = 5
            return 0
        end func
        """
        err = expect_type_error(source)
        assert "No field 'z' on type Point" in str(err)
        assert "pattern matching" not in str(err)


# ---------------------------------------------------------------------------
# List pattern errors (lines 3180-3202)
# ---------------------------------------------------------------------------


class TestListPatternErrors:
    def test_list_pattern_on_non_list(self):
        source = """
        func main() -> Int
            example () -> 0
            let x: Int = 5
            match x with
                | [a, b] -> return a
                | _ -> return 0
            end match
        end func
        """
        err = expect_type_error(source)
        assert "list" in str(err).lower() or "pattern" in str(err).lower()


# ---------------------------------------------------------------------------
# Result exhaustiveness (lines 3063-3068)
# ---------------------------------------------------------------------------


class TestResultExhaustiveness:
    def test_missing_err_arm(self):
        source = """
        func check(r: Result[Int, String]) -> Int
            example Ok(1) -> 1
            match r with
                | Ok(v) -> return v
            end match
        end func
        """
        err = expect_type_error(source)
        assert "Err" in str(err) or "exhaustive" in str(err).lower()

    def test_missing_ok_arm(self):
        source = """
        func check(r: Result[Int, String]) -> Int
            example Ok(1) -> 1
            match r with
                | Err(e) -> return 0
            end match
        end func
        """
        err = expect_type_error(source)
        assert "Ok" in str(err) or "exhaustive" in str(err).lower()


# ---------------------------------------------------------------------------
# Duplicate named argument (lines 2550-2553)
# ---------------------------------------------------------------------------


class TestDuplicateNamedArg:
    def test_duplicate_named_argument(self):
        source = """
        func add(a: Int, b: Int, c: Int) -> Int
            example (1, 2, 3) -> 6
            return a + b + c
        end func
        func main() -> Int
            example () -> 0
            return add(a: 1, b: 2, a: 3)
        end func
        """
        err = expect_type_error(source)
        assert "Duplicate" in str(err) or "duplicate" in str(err)


class TestUserTypeInvariance:
    """Invariant user-type parameters must stay exact in compatibility checks."""

    def test_recursive_variance_propagates_only_affected_parameters(self):
        source = """
        type Top[A, B] = MakeTop(nested: List[Left[A, B]])
        type Left[A, B] = Stop | LeftStep(next: Right[B, A])
        type Right[A, B] = RightStep(back: Left[B, A], value: A)
        type Circle[T] = Empty | Around(other: Circle[T])
        type SelfRef[A, B] = First(value: A) | Next(other: SelfRef[B, A])
        """
        checker = TypeChecker()
        checker.check_program(parse(source))
        types = checker.type_defs
        assert types["Top"].invariant_params == {1}
        assert types["Left"].invariant_params == {1}
        assert types["Right"].invariant_params == {0}
        assert types["Circle"].invariant_params == set()
        assert types["SelfRef"].invariant_params == {0, 1}

    def test_forward_variance_chain_avoids_full_rescans(self, monkeypatch):
        size = 60
        source = (
            "".join(
                f"type Box{i}[T] = Wrap{i}(v: Box{i + 1}[T])\n" for i in range(size - 1)
            )
            + f"type Box{size - 1}[T] = Wrap{size - 1}(v: T)\n"
        )
        checker = TypeChecker()
        calls = 0
        compute = checker._compute_invariant_params

        def count(*args):
            nonlocal calls
            calls += 1
            return compute(*args)

        monkeypatch.setattr(checker, "_compute_invariant_params", count)
        checker.check_program(parse(source))
        assert checker.type_defs["Box0"].invariant_params == {0}
        assert calls <= 2 * size

    def test_seeded_variance_cycle_keeps_declaration_order(self, monkeypatch):
        # A summary can contain previously computed invariants. Here C and E
        # lose theirs, but B sees C before that happens, and D sees B. A FIFO
        # revisit of B before A would oscillate instead of settling the cycle.
        checker = TypeChecker()
        checker.check_program(
            parse("""
        type A[T] = MakeA(d: D[T])
        type B[T] = MakeB(c: C[T], a: A[T])
        type C[T] = MakeC(values: List[T])
        type D[T] = MakeD(b: B[T], e: E[T])
        type E[T] = MakeE(values: List[T])
        """)
        )
        types = {name: checker.type_defs[name] for name in "ABCDE"}
        types["C"].invariant_params = types["E"].invariant_params = frozenset({0})
        compute = checker._compute_invariant_params
        calls = 0

        def bounded(*args):
            nonlocal calls
            calls += 1
            assert calls < 20, "variance did not converge"
            return compute(*args)

        monkeypatch.setattr(checker, "_compute_invariant_params", bounded)
        checker._refresh_type_def_variance(types)
        assert {k for k, v in types.items() if v.invariant_params} == {"A", "B", "D"}

    def test_usertype_invariant_rejects_covariant_promotion(self):
        """Box[Int] must not be assignable to Box[Float]."""
        source = """
        type Box[T] = Box(items: Array[T])

        func take_box(b: Box[Float]) -> Float
            example (Box(array_new(1, 1.0))) -> 1.0
            match b with
                | Box(items) -> return items[0]
            end match
        end func

        func main() -> Float
            let b: Box[Int] = Box(array_new(1, 42))
            return take_box(b)
        end func
        """
        error = expect_type_error(source)
        err_str = str(error).lower()
        assert "box" in err_str
        assert "mismatch" in err_str

    def test_usertype_same_param_still_works(self):
        """Box[Int] assignable to Box[Int] — invariance allows exact match."""
        source = """
        type Box[T] = Box(items: Array[T])

        func take_box(b: Box[Int]) -> Int
            example (Box(array_new(1, 1))) -> 1
            match b with
                | Box(items) -> return items[0]
            end match
        end func

        func main() -> Int
            let b: Box[Int] = Box(array_new(1, 42))
            return take_box(b)
        end func
        """
        check_program(source)

    def test_usertype_invariant_rejects_generic_builtin_inference(self):
        """Generic builtin inference must not reintroduce UserType covariance."""
        source = """
        type Box[T] = Box(items: Array[T])

        func main() -> List[Box[Float]]
            let ints = Box(array_new(1, 2))
            let xs: List[Box[Float]] = concat([Box(array_new(1, 1.0))], [ints])
            return xs
        end func
        """
        error = expect_type_error(source)
        err_str = str(error).lower()
        assert "box" in err_str
        assert "mismatch" in err_str

    def test_set_invariant_rejects_generic_builtin_inference(self):
        """Substitution-based checks must preserve Set[T] invariance too."""
        source = """
        func main() -> Set[Float]
            let a: Set[Float] = set_from_list([1.0])
            let b: Set[Int] = set_from_list([2])
            let c: Set[Float] = set_union(a, b)
            return c
        end func
        """
        error = expect_type_error(source)
        err_str = str(error).lower()
        assert "set" in err_str
        assert "mismatch" in err_str


class TestNestedNullaryGenericConstructors:
    """A nullary constructor of a generic ADT as another constructor's argument.

    ``Tree[T]`` stores ``T`` in a field, so it is invariant. ``Leaf`` is a
    ``Tree`` of an inference placeholder, which used to be renamed into a
    rigid variable and then compared with itself, so ``Node(Leaf, 1, Leaf)``
    failed in every position (proposal 0017, prerequisite for pasteable
    property-check counterexamples).
    """

    TREE = (
        "type Tree[T] = Leaf | Node(left: Tree[T], value: T, right: Tree[T])\n"
        "\n"
        "func size(t: Tree[Int]) -> Int\n"
        "{examples}"
        "    match t with\n"
        "        | Leaf -> return 0\n"
        "        | Node(l, _, r) -> return 1 + size(l) + size(r)\n"
        "    end match\n"
        "end func\n"
    )

    def _tree(self, examples: str = "    example Leaf -> 0\n", tail: str = "") -> str:
        return self.TREE.format(examples=examples) + tail

    def test_example_input(self):
        check_program(self._tree("    example Node(Leaf, 1, Leaf) -> 1\n"))

    def test_nested_example_input(self):
        check_program(
            self._tree("    example Node(Node(Leaf, 2, Leaf), 1, Leaf) -> 2\n")
        )

    def test_annotated_let(self):
        check_program(
            self._tree(
                tail=(
                    "func build() -> Int\n"
                    "    example () -> 2\n"
                    "    let t: Tree[Int] = Node(Leaf, 1, Node(Leaf, 2, Leaf))\n"
                    "    return size(t)\n"
                    "end func\n"
                )
            )
        )

    def test_call_argument(self):
        check_program(
            self._tree(
                tail=(
                    "func build() -> Int\n"
                    "    example () -> 1\n"
                    "    return size(Node(Leaf, 1, Leaf))\n"
                    "end func\n"
                )
            )
        )

    def test_generic_function_body(self):
        check_program(
            "type Tree[T] = Leaf | Node(left: Tree[T], value: T, right: Tree[T])\n"
            "\n"
            "func single[T](x: T) -> Tree[T]\n"
            "    example 1 -> Node(Leaf, 1, Leaf)\n"
            "    return Node(Leaf, x, Leaf)\n"
            "end func\n"
        )

    def test_mistyped_value_is_still_rejected(self):
        error = expect_type_error(
            self._tree('    example Node(Leaf, "x", Node(Leaf, 1, Leaf)) -> 2\n')
        )
        message = str(error)
        assert "Constructor argument 3 type mismatch" in message
        assert "expected Tree[String], got Tree[Int]" in message

    def test_wrong_element_type_for_annotation_is_rejected(self):
        error = expect_type_error(
            self._tree(
                tail=(
                    "func build() -> Int\n"
                    "    example () -> 1\n"
                    '    let t: Tree[Int] = Node(Leaf, "x", Leaf)\n'
                    "    return size(t)\n"
                    "end func\n"
                )
            )
        )
        assert "declared type Tree[Int]" in str(error)

    def test_placeholders_do_not_leak_into_the_constructed_type(self):
        """``T`` bound to ``Leaf``'s placeholder and then to Int reports Int."""
        error = expect_type_error(
            self._tree(
                tail=(
                    "func build() -> Int\n"
                    "    example () -> 1\n"
                    "    let t: Tree[Bool] = Node(Leaf, 1, Leaf)\n"
                    "    return 1\n"
                    "end func\n"
                )
            )
        )
        message = str(error)
        assert "Tree[Int]" in message
        assert "__fresh" not in message
        assert "__ctor_arg" not in message


class TestLiteralElementsFillInferencePlaceholders:
    """A literal's element type takes its placeholders from the other elements.

    ``Leaf``, ``None``, ``Empty`` and ``Err("x")`` have a type with an
    inference placeholder, which is compatible with anything; a literal that
    started with one used to keep it, so ``[Leaf, Node(Leaf, "s", Leaf)]``
    was a ``List[Tree[_]]`` that a ``List[Tree[Int]]`` annotation accepted
    and that crashed at run time (``"s" + 1``).
    """

    TYPES = (
        "type Tree[T] = Leaf | Node(left: Tree[T], value: T, right: Tree[T])\n"
        "type Box[T] =\n    | Empty\n    | Full(value: T)\n\n"
    )

    def _main(self, *statements: str) -> str:
        body = "".join(f"    {statement}\n" for statement in statements)
        return self.TYPES + f"func main() -> Unit\n{body}    return ()\nend func\n"

    @pytest.mark.parametrize(
        ("statement", "declared", "inferred"),
        [
            (
                'let d: List[Tree[Int]] = [Leaf, Node(Leaf, "s", Leaf)]',
                "List[Tree[Int]]",
                "List[Tree[String]]",
            ),
            (
                'let d: List[Option[Int]] = [None, Some("s")]',
                "List[Option[Int]]",
                "List[Option[String]]",
            ),
            (
                'let d: List[Box[Int]] = [Empty, Full("s")]',
                "List[Box[Int]]",
                "List[Box[String]]",
            ),
            (
                'let d: List[Result[Int, Int]] = [Ok(1), Err("x")]',
                "List[Result[Int, Int]]",
                "List[Result[Int, String]]",
            ),
            (
                'let d: List[List[Int]] = [[], ["s"]]',
                "List[List[Int]]",
                "List[List[String]]",
            ),
            (
                'let d: Map[Int, Option[Int]] = {1: None, 2: Some("s")}',
                "Map[Int, Option[Int]]",
                "Map[Int, Option[String]]",
            ),
        ],
        ids=["tree", "option", "box", "result", "list", "map"],
    )
    def test_a_later_element_fixes_the_type(self, statement, declared, inferred):
        error = expect_type_error(self._main(statement))

        message = str(error)
        assert f"declared type {declared}" in message
        assert f"value has type {inferred}" in message

    def test_a_concrete_mismatch_after_a_placeholder_is_reported(self):
        error = expect_type_error(self._main('let d = [None, Some("s"), Some(1)]'))

        assert "List element type mismatch: expected Option[String]" in str(error)

    @pytest.mark.parametrize(
        "statements",
        [
            ("let d: List[Tree[Int]] = [Leaf, Node(Leaf, 1, Leaf)]",),
            ("let d: List[Tree[Int]] = [Leaf, Leaf]",),
            ("let d: List[Option[Float]] = [None, Some(1), Some(2.5)]",),
            (
                "let d = [Some(2.5), None, Some(1)]",
                "let e: List[Option[Float]] = d",
            ),
            (
                'let d = [Ok(1), Err("x")]',
                "let e: List[Result[Int, String]] = d",
            ),
            ("let d: List[List[Int]] = [[], [1]]",),
            ('let d: Map[String, Option[Int]] = {"a": None, "b": Some(1)}',),
            ("let d: List[(Option[Int], Int)] = [(None, 1), (Some(2), 2)]",),
        ],
        ids=[
            "tree",
            "leaves",
            "widen",
            "widen-inferred",
            "result-inferred",
            "nested-empty",
            "map",
            "tuple",
        ],
    )
    def test_well_typed_literals_are_accepted(self, statements):
        check_program(self._main(*statements))

    def test_a_generic_body_keeps_its_type_variable(self):
        check_program(
            "func options[T](x: T, y: T) -> List[Option[T]]\n"
            "    example 1, 2 -> [None, Some(1), Some(2)]\n"
            "    return [None, Some(x), Some(y)]\n"
            "end func\n"
        )


class TestBareNullaryGenericConstructorsForGenericParameters:
    """A bare ``Leaf`` passed where a generic function takes ``Tree[T]``.

    The example input and the call argument used to rename ``Leaf``'s
    inference placeholder into a rigid variable, so a property-check
    counterexample ``Leaf`` for ``size[T](t: Tree[T])`` could not be pasted
    back as ``example Leaf -> 0`` (proposal 0017).
    """

    TREE = "type Tree[T] = Leaf | Node(left: Tree[T], value: T, right: Tree[T])\n\n"
    BOX = "type Box[T] =\n    | Empty\n    | Full(value: T)\n\n"

    def test_example_input_for_a_generic_parameter(self):
        check_program(
            self.TREE + "func size[T](t: Tree[T]) -> Int\n"
            "    example Leaf -> 0\n"
            "    return 0\n"
            "end func\n"
        )

    def test_example_input_for_a_generic_enum_parameter(self):
        check_program(
            self.BOX + "func m[T](b: Box[T]) -> Int\n"
            "    example Empty -> 0\n"
            "    example Full(1) -> 1\n"
            "    match b with\n"
            "        | Empty -> return 0\n"
            "        | Full(_) -> return 1\n"
            "    end match\n"
            "end func\n"
        )

    def test_two_bare_constructors_bind_separate_parameters(self):
        check_program(
            self.TREE + "func two[A, B](x: Tree[A], y: Tree[B], a: A, b: B) -> Int\n"
            '    example Leaf, Leaf, 1, "s" -> 0\n'
            "    return 0\n"
            "end func\n"
        )

    def test_call_argument_binds_the_parameter_from_a_later_argument(self):
        check_program(
            self.TREE + "func g[T](t: Tree[T], x: T) -> T\n"
            "    example Node(Leaf, 1, Leaf), 2 -> 2\n"
            "    return x\n"
            "end func\n"
            "\n"
            "func main() -> Unit\n"
            '    let ok: String = g(Leaf, "s")\n'
            "    print(ok)\n"
            "end func\n"
        )

    def test_named_call_argument(self):
        check_program(
            self.TREE + "func g3[T](t: Tree[T], x: T, y: T) -> T\n"
            "    example Node(Leaf, 1, Leaf), 2, 3 -> 2\n"
            "    return x\n"
            "end func\n"
            "\n"
            "func main() -> Unit\n"
            '    let ok: String = g3(t: Leaf, x: "s", y: "t")\n'
            "    print(ok)\n"
            "end func\n"
        )

    def test_result_type_is_still_checked(self):
        error = expect_type_error(
            self.TREE + "func g[T](t: Tree[T], x: T) -> T\n"
            "    example Node(Leaf, 1, Leaf), 2 -> 2\n"
            "    return x\n"
            "end func\n"
            "\n"
            "func main() -> Unit\n"
            '    let bad: Int = g(Leaf, "s")\n'
            "    print(bad)\n"
            "end func\n"
        )
        message = str(error)
        assert "declared type Int" in message
        assert "__fresh" not in message

    def test_mistyped_argument_is_still_rejected(self):
        error = expect_type_error(
            self.TREE + "func g[T](t: Tree[T], x: T) -> T\n"
            '    example Node(Leaf, 1, Leaf), "s" -> "s"\n'
            "    return x\n"
            "end func\n"
        )
        assert "Example input 2 type mismatch: expected Int, got String" in str(error)


class TestNeverType:
    """panic(...) has type Never (bottom), assignable to any type."""

    def test_panic_in_if_branch_compatible_with_return_type(self):
        """panic can appear in an if-branch where a value is expected."""
        source = """
        func safe_div(a: Int, b: Int) -> Int
            example (10, 2) -> 5
            if b == 0 then
                panic("division by zero")
            end if
            return a / b
        end func

        func main() -> Int
            return safe_div(10, 2)
        end func
        """
        check_program(source)

    def test_panic_in_match_arm(self):
        """panic can appear in a match arm alongside typed return values."""
        source = """
        func unwrap_or_panic(opt: Option[Int]) -> Int
            example Some(5) -> 5
            match opt with
                | Some(x) -> return x
                | None -> panic("was None")
            end match
        end func

        func main() -> Int
            return unwrap_or_panic(Some(42))
        end func
        """
        check_program(source)

    def test_panic_in_first_match_expression_arm(self):
        """Bottom should not make match-expression result typing order-sensitive."""
        source = """
        func main() -> Int
            return match Some(1) with
                | None -> panic("none")
                | Some(x) -> x
            end match
        end func
        """
        check_program(source)

    def test_panic_argument_does_not_bind_generic_builtin_typevar(self):
        """Bottom arguments should not poison generic call inference."""
        source = """
        func main() -> Int
            return add(panic("boom"), 1)
        end func
        """
        check_program(source)

    def test_panic_argument_keeps_generic_builder_compatible_with_context(self):
        """Divergent generic arguments should still fit concrete return contexts."""
        source = """
        func main() -> Array[Int]
            return array_new(size: 2, default: panic("boom"))
        end func
        """
        check_program(source)

    def test_panic_first_list_element_keeps_literal_compatible(self):
        """List literal typing should not depend on panic element position."""
        source = """
        func main() -> List[Int]
            return [panic("boom"), 1]
        end func
        """
        check_program(source)

    def test_block_lambda_return_join_ignores_never(self):
        """Block lambda return inference should ignore divergent paths."""
        source = """
        func main() -> Int
            let f: (Bool) -> Int = fn(flag: Bool) do
                if flag then
                    return panic("boom")
                end if
                return 1
            end fn
            return f(false)
        end func
        """
        check_program(source)

    @pytest.mark.parametrize(
        "expression, type_",
        [
            ('n > 0 or panic("x")', "Bool"),
            ('panic("x") and n > 0', "Bool"),
            ('not panic("x")', "Bool"),
            ('n + panic("x")', "Int"),
            ('panic("x") * 2.5', "Float"),
            ('"a" + panic("x")', "String"),
            ('[n] + panic("x")', "List[Int]"),
            ('n & panic("x")', "Int"),
            ('n < panic("x")', "Bool"),
            ('n == panic("x")', "Bool"),
            ('n in panic("x")', "Bool"),
            ('-panic("x")', "Int"),
            ('~panic("x")', "Int"),
            ('panic("x") + panic("y")', "Int"),
            ('[n][panic("x")]', "Int"),
            ('range(panic("x"))', "List[Int]"),
            ('length(panic("x"))', "Int"),
            ('sort(panic("x"))', "List[Int]"),
            ('if panic("x") then n else 0 end if', "Int"),
        ],
    )
    def test_never_is_an_operand_of_any_type(self, expression, type_):
        check_program(
            f'@untested("test")\nfunc f(n: Int) -> {type_}\n'
            f"    return {expression}\nend func\n"
        )

    def test_never_can_be_asserted(self):
        check_program('test "t"\n    assert panic("x")\nend test\n')
        error = expect_type_error('test "t"\n    assert 1\nend test\n')
        assert "Assert expression must be Bool, got Int" in error.message

    @pytest.mark.parametrize(
        "expression", ['"a" - panic("x")', 'n and panic("x")', '~"a" + panic("x")']
    )
    def test_never_does_not_excuse_the_other_operand(self, expression):
        expect_type_error(
            f'@untested("test")\nfunc f(n: Int) -> Unit\n'
            f"    let y = {expression}\nend func\n"
        )


if __name__ == "__main__":
    pytest.main([__file__, "-v"])


# =============================================================================
# Missing stdlib import hints (#63)
# =============================================================================


class TestMissingImportHints:
    """'Undefined function' should point at the import when a standard
    module defines the name — the most common first failure."""

    def test_undefined_string_helper_suggests_import_string(self):
        error = expect_type_error(
            "func initial(s: String) -> String\n"
            '    example "hi" -> "h"\n'
            "    return char_at(s, 0)\n"
            "end func\n"
        )
        assert "Undefined function: char_at" in str(error)
        assert "import String" in str(error)

    def test_undefined_list_helper_suggests_import_list(self):
        error = expect_type_error(
            "func pieces(xs: List[Int]) -> List[List[Int]]\n"
            "    example [1, 2, 3] -> [[1, 2], [3]]\n"
            "    return chunk(list: xs, size: 2)\n"
            "end func\n"
        )
        assert "import List" in str(error)

    def test_already_imported_module_does_not_suggest_importing_it_again(self):
        """A typo in an imported module must not suggest importing it again."""
        error = expect_type_error(
            "import String\n\n"
            "func initial(s: String) -> String\n"
            '    example "hi" -> "h"\n'
            "    return char_att(s, 0)\n"
            "end func\n"
        )
        assert "Undefined function: char_att" in str(error)
        assert "import String" not in str(error)

    def test_hint_index_is_derived_from_shipped_std_sources(self):
        from geno.typechecker import _stdlib_function_modules

        index = _stdlib_function_modules()
        assert set(index["char_at"]) == {"String"}
        assert "chunk" in index
        # Names defined by several modules are all recorded.
        assert set(index["flatten"]) == {"List", "Option"}

    def test_ambiguous_name_lists_every_defining_module(self):
        from geno.typechecker import _suggest_import

        hint = _suggest_import("flatten", {})
        assert "import List" in hint
        assert "import Option" in hint

    def test_no_hint_when_every_defining_module_is_imported(self):
        from geno.typechecker import _suggest_import

        assert _suggest_import("flatten", {"List": None, "Option": None}) == ""

    def test_no_hint_for_a_name_no_std_module_defines(self):
        from geno.typechecker import _suggest_import

        assert _suggest_import("definitely_not_a_std_function", {}) == ""


class TestImportHintsWithAliases:
    """An aliased import exposes only the qualified name, so the hint must
    point at that rather than going silent."""

    def test_aliased_import_suggests_the_qualified_form(self):
        error = expect_type_error(
            "import String as S\n\n"
            "func initial(s: String) -> String\n"
            '    example "hi" -> "h"\n'
            "    return char_at(s, 0)\n"
            "end func\n"
        )
        assert "Did you mean 'S.char_at'?" in str(error)

    def test_plain_import_still_suppresses_the_hint(self):
        from geno.typechecker import _suggest_import

        assert _suggest_import("char_at", {"String": None}) == ""

    def test_alias_hint_prefers_qualifying_over_importing_again(self):
        from geno.typechecker import _suggest_import

        hint = _suggest_import("char_at", {"String": "S"})
        assert "S.char_at" in hint
        assert "import String" not in hint

    def test_unimported_module_is_unaffected_by_an_unrelated_alias(self):
        from geno.typechecker import _suggest_import

        hint = _suggest_import("chunk", {"String": "S"})
        assert "import List" in hint


# =============================================================================
# Named-argument diagnostics (#64)
# =============================================================================


class TestNamedArgumentDiagnostic:
    """The 3+-parameter rule should name the labels, not just the rule.

    Agents emit positional calls first; 'use named arguments (e.g.,
    param_name: value)' states the rule but leaves the caller to go look the
    parameter names up.
    """

    def test_diagnostic_spells_out_the_parameter_labels(self):
        error = expect_type_error(
            "func heron(a: Float, b: Float, c: Float) -> Float\n"
            "    example (3.0, 4.0, 5.0) -> 6.0\n"
            "    return a + b + c\n"
            "end func\n"
            "func go() -> Float\n"
            "    example () -> 6.0\n"
            "    return heron(3.0, 4.0, 5.0)\n"
            "end func\n"
        )
        assert "heron(a: ..., b: ..., c: ...)" in str(error)

    def test_named_call_is_accepted(self):
        program = parse(
            "func heron(a: Float, b: Float, c: Float) -> Float\n"
            "    example (3.0, 4.0, 5.0) -> 12.0\n"
            "    return a + b + c\n"
            "end func\n"
            "func go() -> Float\n"
            "    example () -> 12.0\n"
            "    return heron(a: 3.0, b: 4.0, c: 5.0)\n"
            "end func\n"
        )
        type_check(program)

    def test_placeholder_is_kept_when_parameter_names_are_unavailable(self):
        """A call through a function value has no labels to offer."""
        from geno.typechecker import _named_argument_example

        assert _named_argument_example("f", []) == " (e.g., param_name: value)"
        assert _named_argument_example("f", ["a", ""]) == " (e.g., param_name: value)"

    def test_placeholder_is_kept_when_the_callee_cannot_be_named(self):
        """Without a callee to render there is nothing to rewrite into, so the
        rule is stated rather than illustrated with an uncallable expression."""
        from geno.typechecker import _named_argument_example

        assert (
            _named_argument_example(None, ["a", "b", "c"])
            == " (e.g., param_name: value)"
        )


class TestUndefinedFunctionPunctuation:
    """Each hint is its own sentence, so it needs a stop after the name."""

    def test_import_hint_is_separated_from_the_name(self):
        error = expect_type_error(
            "func initial(s: String) -> String\n"
            '    example "hi" -> "h"\n'
            "    return char_at(s, 0)\n"
            "end func\n"
        )
        assert "char_at. Did you forget" in str(error)

    def test_spelling_hint_is_separated_too(self):
        """A near-miss on a local name takes the spelling hint, not import."""
        error = expect_type_error(
            "func double(n: Int) -> Int\n"
            "    example 2 -> 4\n"
            "    return n * 2\n"
            "end func\n"
            "func go() -> Int\n"
            "    example () -> 4\n"
            "    return doubel(2)\n"
            "end func\n"
        )
        assert "doubel. Did you mean" in str(error)

    def test_bare_message_gains_no_trailing_stop(self):
        error = expect_type_error(
            "func go() -> Int\n"
            "    example () -> 1\n"
            "    return zzz_nothing_like_this()\n"
            "end func\n"
        )
        assert "Undefined function: zzz_nothing_like_this" in str(error)
        assert "zzz_nothing_like_this." not in str(error)


class TestLargeADTExhaustiveness:
    """Verify linear-time exhaustiveness fast paths and bucketed witnesses."""

    def test_large_adt_exhaustive_and_missing_variant(self):
        n = 120
        variants = "\n".join(f"    | V{i}(x: Int)" for i in range(n))
        full_arms = "\n".join(f"        | V{i}(x) -> x + {i}" for i in range(n))
        ok_src = (
            f"type Big =\n{variants}\n"
            '@untested("bench")\n'
            "func handle(b: Big) -> Int\n"
            f"    return match b with\n{full_arms}\n    end match\n"
            "end func\n"
        )
        check_program(ok_src)

        missing_arms = "\n".join(f"        | V{i}(x) -> x" for i in range(n - 1))
        bad_src = (
            f"type Big =\n{variants}\n"
            '@untested("bench")\n'
            "func handle(b: Big) -> Int\n"
            f"    return match b with\n{missing_arms}\n    end match\n"
            "end func\n"
        )
        err = expect_type_error(bad_src)
        assert f"V{n - 1}(_)" in str(err)

    def test_nested_constructor_missing_witness_with_catchall_tail(self):
        src = (
            "type Flag = On | Off\n"
            "type Wrap = Wrap(a: Flag, b: Flag)\n"
            '@untested("test")\n'
            "func f(w: Wrap) -> Int\n"
            "    return match w with\n"
            "        | Wrap(On, _) -> 1\n"
            "        | Wrap(Off, On) -> 2\n"
            "    end match\n"
            "end func\n"
        )
        err = expect_type_error(src)
        assert "Wrap(Off, Off)" in str(err)
