"""
Tests for the Geno REPL
=======================

Tests REPL commands, expression evaluation, error recovery,
multi-line input, and environment state management.
"""

import io
import os
import sys
import tempfile
from contextlib import redirect_stdout
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

from geno.repl import BANNER, HELP_TEXT, REPL

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def make_repl() -> REPL:
    """Create a fresh REPL instance."""
    return REPL()


def repl_process(repl: REPL, line: str) -> str:
    """Run _process_input and capture stdout."""
    buf = io.StringIO()
    with patch("sys.stdout", buf):
        repl._process_input(line)
    return buf.getvalue()


def repl_execute(repl: REPL, source: str) -> str:
    """Run _execute and capture stdout."""
    buf = io.StringIO()
    with patch("sys.stdout", buf):
        repl._execute(source)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Initialisation
# ---------------------------------------------------------------------------


class TestReplInit:
    def test_initial_state(self):
        repl = make_repl()
        assert repl.running is True
        assert repl.history == []
        assert repl.accumulated_source == []
        assert repl.interpreter is not None
        assert repl.type_checker is not None

    def test_banner_contains_version(self):
        assert "GENO" in BANNER
        assert len({len(line) for line in BANNER.strip().splitlines()}) == 1

    def test_help_text_lists_commands(self):
        for cmd in (":help", ":load", ":type", ":ast", ":clear", ":quit"):
            assert cmd in HELP_TEXT


# ---------------------------------------------------------------------------
# :quit / :q
# ---------------------------------------------------------------------------


class TestQuitCommand:
    def test_quit_sets_running_false(self):
        repl = make_repl()
        repl_process(repl, ":quit")
        assert repl.running is False

    def test_q_alias_sets_running_false(self):
        repl = make_repl()
        repl_process(repl, ":q")
        assert repl.running is False

    def test_quit_prints_goodbye(self):
        repl = make_repl()
        output = repl_process(repl, ":quit")
        assert "Goodbye" in output

    def test_quit_case_insensitive(self):
        repl = make_repl()
        repl_process(repl, ":QUIT")
        assert repl.running is False


# ---------------------------------------------------------------------------
# :help
# ---------------------------------------------------------------------------


class TestHelpCommand:
    def test_help_prints_text(self):
        repl = make_repl()
        output = repl_process(repl, ":help")
        assert ":load" in output
        assert ":type" in output
        assert ":ast" in output
        assert ":clear" in output
        assert ":quit" in output

    def test_help_does_not_stop_repl(self):
        repl = make_repl()
        repl_process(repl, ":help")
        assert repl.running is True


# ---------------------------------------------------------------------------
# :clear
# ---------------------------------------------------------------------------


class TestClearCommand:
    def test_clear_resets_environment(self):
        repl = make_repl()
        # Define something
        repl_execute(
            repl,
            "func answer() -> Int\n    example () -> 42\n    return 42\nend func answer",
        )
        # Verify it's callable
        output_before = repl_execute(repl, "answer()")
        assert "42" in output_before

        # Clear and verify the definition is gone
        repl_process(repl, ":clear")
        output_after = repl_execute(repl, "answer()")
        # After clear the function should not be defined; expect an error, not "42"
        assert "42" not in output_after

    def test_clear_prints_confirmation(self):
        repl = make_repl()
        output = repl_process(repl, ":clear")
        assert "cleared" in output.lower()

    def test_clear_keeps_repl_running(self):
        repl = make_repl()
        repl_process(repl, ":clear")
        assert repl.running is True


# ---------------------------------------------------------------------------
# Unknown command
# ---------------------------------------------------------------------------


class TestUnknownCommand:
    def test_unknown_command_prints_error(self):
        repl = make_repl()
        output = repl_process(repl, ":notacommand")
        assert "unknown" in output.lower() or "Unknown" in output

    def test_unknown_command_suggests_help(self):
        repl = make_repl()
        output = repl_process(repl, ":notacommand")
        assert ":help" in output

    def test_unknown_command_keeps_repl_running(self):
        repl = make_repl()
        repl_process(repl, ":notacommand")
        assert repl.running is True


# ---------------------------------------------------------------------------
# Expression evaluation
# ---------------------------------------------------------------------------


class TestExpressionEvaluation:
    def test_integer_literal(self):
        repl = make_repl()
        output = repl_execute(repl, "42")
        assert "42" in output

    def test_arithmetic(self):
        repl = make_repl()
        output = repl_execute(repl, "1 + 2")
        assert "3" in output

    def test_string_literal(self):
        repl = make_repl()
        output = repl_execute(repl, '"hello"')
        assert "hello" in output

    def test_boolean_true(self):
        repl = make_repl()
        output = repl_execute(repl, "true")
        assert "true" in output.lower() or "True" in output

    def test_boolean_false(self):
        repl = make_repl()
        output = repl_execute(repl, "false")
        assert "false" in output.lower() or "False" in output

    def test_addition_result_displayed(self):
        repl = make_repl()
        output = repl_execute(repl, "10 + 5")
        assert "15" in output

    def test_history_records_successful_expressions(self):
        repl = make_repl()
        repl_execute(repl, "1 + 1")
        assert len(repl.history) == 1
        assert "1 + 1" in repl.history[0]

    def test_empty_line_is_ignored(self):
        repl = make_repl()
        output = repl_process(repl, "")
        assert output == ""
        assert repl.history == []

    def test_whitespace_only_line_is_ignored(self):
        repl = make_repl()
        output = repl_process(repl, "   ")
        assert output == ""


# ---------------------------------------------------------------------------
# Function definitions
# ---------------------------------------------------------------------------


class TestFunctionDefinitions:
    def test_define_and_call_function(self):
        repl = make_repl()
        repl_execute(
            repl,
            "func double(x: Int) -> Int\n    example (2) -> 4\n    return x * 2\nend func double",
        )
        output = repl_execute(repl, "double(5)")
        assert "10" in output

    def test_function_definition_prints_defined(self):
        repl = make_repl()
        output = repl_execute(
            repl,
            "func greet() -> Int\n    example () -> 1\n    return 1\nend func greet",
        )
        assert "Defined" in output or "defined" in output or "=>" in output

    def test_function_persists_across_calls(self):
        repl = make_repl()
        repl_execute(
            repl,
            "func triple(x: Int) -> Int\n    example (1) -> 3\n    return x * 3\nend func triple",
        )
        out1 = repl_execute(repl, "triple(2)")
        out2 = repl_execute(repl, "triple(4)")
        assert "6" in out1
        assert "12" in out2


# ---------------------------------------------------------------------------
# Type completion (#228)
# ---------------------------------------------------------------------------


class TestTypeCompletion:
    def test_type_names_in_completions(self):
        repl = make_repl()
        repl_execute(repl, "type Color\n    = Red\n    | Green\n    | Blue")
        completions = repl._get_completions("Col")
        assert "Color" in completions

    def test_constructor_names_in_completions(self):
        repl = make_repl()
        repl_execute(repl, "type Color\n    = Red\n    | Green\n    | Blue")
        assert "Red" in repl._get_completions("Re")
        assert "Green" in repl._get_completions("Gr")

    def test_all_constructors_available(self):
        repl = make_repl()
        repl_execute(
            repl,
            "type Shape\n    = Circle(radius: Float)\n    | Rect(w: Float, h: Float)",
        )
        all_completions = repl._get_completions("")
        assert "Shape" in all_completions
        assert "Circle" in all_completions
        assert "Rect" in all_completions

    def test_clear_resets_type_completions(self):
        repl = make_repl()
        repl_execute(repl, "type Color\n    = Red\n    | Green\n    | Blue")
        assert "Color" in repl._get_completions("Col")
        repl_process(repl, ":clear")
        assert "Color" not in repl._get_completions("Col")

    def test_functions_still_complete(self):
        repl = make_repl()
        repl_execute(
            repl,
            "func double(x: Int) -> Int\n    example (2) -> 4\n    return x * 2\nend func double",
        )
        assert "double" in repl._get_completions("dou")


# ---------------------------------------------------------------------------
# Error recovery
# ---------------------------------------------------------------------------


class TestErrorRecovery:
    def test_syntax_error_does_not_crash(self):
        repl = make_repl()
        output = repl_execute(repl, "func ()")  # invalid syntax
        assert repl.running is True
        assert output != ""  # some error message printed

    def test_type_error_does_not_crash(self):
        repl = make_repl()
        # Define a function with wrong return type to trigger a type error
        output = repl_execute(
            repl,
            'func bad() -> Int\n    example () -> 0\n    return "not an int"\nend func bad',
        )
        assert repl.running is True
        assert "error" in output.lower()  # some error message printed

    def test_runtime_error_does_not_crash(self):
        repl = make_repl()
        # Accessing undefined variable triggers a runtime error
        output = repl_execute(repl, "undefined_variable_xyz")
        assert repl.running is True
        assert "error" in output.lower()

    def test_repl_usable_after_error(self):
        repl = make_repl()
        repl_execute(repl, "!!!invalid!!!")
        # REPL should still work
        output = repl_execute(repl, "1 + 1")
        assert "2" in output


# ---------------------------------------------------------------------------
# :type command
# ---------------------------------------------------------------------------


class TestTypeCommand:
    def test_type_of_integer(self):
        repl = make_repl()
        output = repl_process(repl, ":type 42")
        assert "Int" in output

    def test_type_of_string(self):
        repl = make_repl()
        output = repl_process(repl, ':type "hello"')
        assert "String" in output

    def test_type_of_boolean(self):
        repl = make_repl()
        output = repl_process(repl, ":type true")
        assert "Bool" in output

    def test_type_missing_arg_shows_usage(self):
        repl = make_repl()
        output = repl_process(repl, ":type")
        assert "Usage" in output or "usage" in output


# ---------------------------------------------------------------------------
# :ast command
# ---------------------------------------------------------------------------


class TestAstCommand:
    def test_ast_shows_tokens(self):
        repl = make_repl()
        output = repl_process(repl, ":ast 1 + 2")
        assert "Tokens" in output or "tokens" in output

    def test_ast_shows_ast(self):
        repl = make_repl()
        output = repl_process(repl, ":ast 1 + 2")
        assert "AST" in output

    def test_ast_missing_arg_shows_usage(self):
        repl = make_repl()
        output = repl_process(repl, ":ast")
        assert "Usage" in output or "usage" in output

    def test_ast_function_def(self):
        repl = make_repl()
        source = "func f() -> Int\n    example () -> 0\n    return 0\nend func f"
        output = repl_process(repl, f":ast {source}")
        assert "FunctionDef" in output or "AST" in output


# ---------------------------------------------------------------------------
# :load command
# ---------------------------------------------------------------------------


class TestLoadCommand:
    def test_load_missing_arg_shows_usage(self):
        repl = make_repl()
        output = repl_process(repl, ":load")
        assert "Usage" in output or "usage" in output

    def test_load_nonexistent_file(self):
        repl = make_repl()
        output = repl_process(repl, ":load /nonexistent/path/file.geno")
        assert "not found" in output.lower() or "error" in output.lower()

    def test_load_valid_file(self):
        repl = make_repl()
        source = (
            "func loaded_fn() -> Int\n"
            "    example () -> 99\n"
            "    return 99\n"
            "end func loaded_fn\n"
        )
        with tempfile.NamedTemporaryFile(mode="w", suffix=".geno", delete=False) as f:
            f.write(source)
            fname = f.name
        try:
            output = repl_process(repl, f":load {fname}")
            assert "loaded" in output.lower() or "Load" in output
        finally:
            os.unlink(fname)

    def test_load_defines_functions(self):
        repl = make_repl()
        source = (
            "func loaded_val() -> Int\n"
            "    example () -> 7\n"
            "    return 7\n"
            "end func loaded_val\n"
        )
        with tempfile.NamedTemporaryFile(mode="w", suffix=".geno", delete=False) as f:
            f.write(source)
            fname = f.name
        try:
            repl_process(repl, f":load {fname}")
            output = repl_execute(repl, "loaded_val()")
            assert "7" in output
        finally:
            os.unlink(fname)


# ---------------------------------------------------------------------------
# Multi-line input (_read_input)
# ---------------------------------------------------------------------------


class TestMultiLineInput:
    def test_line_continuation_accumulates(self):
        repl = make_repl()
        # Simulate a line ending with backslash
        with patch("builtins.input", return_value="let x: Int = \\"):
            result = repl._read_input()
        # Should return None and accumulate
        assert result is None
        assert len(repl.accumulated_source) == 1

    def test_continuation_prompt_switches(self):
        repl = make_repl()
        repl.accumulated_source = ["something"]
        # When accumulated_source is non-empty, completing the input returns full text
        with patch("builtins.input", return_value="end"):
            result = repl._read_input()
        assert result is not None
        assert "something" in result
        assert "end" in result
        assert repl.accumulated_source == []

    def test_normal_line_returned_directly(self):
        repl = make_repl()
        with patch("builtins.input", return_value="42"):
            result = repl._read_input()
        assert result == "42"

    def test_eof_raises(self):
        repl = make_repl()
        with patch("builtins.input", side_effect=EOFError):
            with pytest.raises(EOFError):
                repl._read_input()


# ---------------------------------------------------------------------------
# _print_ast helper
# ---------------------------------------------------------------------------


class TestPrintAst:
    def test_prints_dataclass_node(self):
        from geno.ast_nodes import IntegerLiteral
        from geno.tokens import SourceLocation

        repl = make_repl()
        loc = SourceLocation("<test>", 1, 1)
        node = IntegerLiteral(location=loc, value=99)

        buf = io.StringIO()
        with patch("sys.stdout", buf):
            repl._print_ast(node, indent=0)
        output = buf.getvalue()
        assert "IntegerLiteral" in output
        assert "99" in output

    def test_prints_non_dataclass_as_repr(self):
        repl = make_repl()
        buf = io.StringIO()
        with patch("sys.stdout", buf):
            repl._print_ast("plain string", indent=0)
        output = buf.getvalue()
        assert "plain string" in output


class TestReplBlockCompletion:
    """Regression tests for #663 / F-0024: ``type`` declarations are
    single-expression aliases / variant lists in Geno — they never use
    ``end``.  The REPL previously treated ``type`` as a block opener,
    so pasting ``type Foo = Bar`` hung waiting for an ``end`` that
    would never come."""

    def test_type_alias_is_not_an_open_block(self):
        assert REPL._has_unclosed_block("type MyInt = Int\n") is False

    def test_type_variant_list_is_not_an_open_block(self):
        source = "type Color = Red | Green | Blue\n"
        assert REPL._has_unclosed_block(source) is False

    def test_regular_block_openers_still_detected(self):
        """Sanity — removing ``type`` from the set must not break the
        other openers."""
        assert REPL._has_unclosed_block("func foo() -> Int\n") is True
        assert REPL._has_unclosed_block("async func foo() -> Int\n") is True
        assert REPL._has_unclosed_block("export func foo() -> Int\n") is True
        assert REPL._has_unclosed_block("export async func foo() -> Int\n") is True
        assert REPL._has_unclosed_block("if x then\n") is True
        assert REPL._has_unclosed_block("while x do\n") is True
        # And complete blocks still close out:
        assert (
            REPL._has_unclosed_block("func foo() -> Int\n    return 0\nend func\n")
            is False
        )

    @pytest.mark.parametrize(
        "source",
        [
            'test "works"\nassert true\n',
            "func f() -> Int\nlet x = match 1 with\n| _ -> 1\nend match\n",
            "/* unclosed block comment\n",
        ],
    )
    def test_incomplete_nested_blocks_keep_reading(self, source):
        assert REPL._has_unclosed_block(source)

    @pytest.mark.parametrize(
        "source",
        [
            "trait Show\nfunc show(x: Int) -> String\nend trait\n",
            "func f() -> Int\nexample () -> 1\nif true then return 1 end if\nreturn 0\nend func\n",
            "/* func fake() -> Int */\n1 + 2",
            '"""\n// literal comment """',
            'test "works"\nassert true\nend test',
            'impl Show for Int\nfunc show(x: Int) -> String\nreturn "ok"\nend func\nend impl',
            "let xs = [x for x: Int in [1, 2] if x > 0]",
            # A syntax error that no later line can mend.
            "[if x > 1 then x else 0 for x in [1, 2]]",
        ],
    )
    def test_complete_blocks_and_literals_return_input(self, source):
        assert not REPL._has_unclosed_block(source)


class TestDefinitionPrefixes:
    def test_annotation_accumulates_with_following_function(self):
        repl = make_repl()
        lines = [
            '@untested("repl")',
            "func identity(x: Int) -> Int",
            "return x",
            "end func",
        ]
        with patch("builtins.input", side_effect=lines):
            for _ in lines[:-1]:
                assert repl._read_input() is None
            source = repl._read_input()
        assert source == "\n".join(lines)
        assert "Defined." in repl_execute(repl, source)
        assert "=> 3" in repl_execute(repl, "identity(3)")

    @pytest.mark.parametrize(
        "source",
        [
            "export func identity(x: Int) -> Int\nexample 1 -> 1\nreturn x\nend func",
            "async func compute() -> Int\nreturn 1\nend func",
            '@untested("repl")\nfunc identity(x: Int) -> Int\nreturn x\nend func',
            "export type Count = Int",
            "trait Show\nfunc show(self) -> String\nend trait",
        ],
    )
    def test_definition_prefixes_use_program_parser(self, source):
        repl = make_repl()
        output = repl_execute(repl, source)
        assert "Defined." in output
        assert "Error" not in output
        assert source in repl.history

    def test_ast_accepts_exported_definition(self):
        source = (
            "export func identity(x: Int) -> Int\nexample 1 -> 1\nreturn x\nend func"
        )
        output = repl_process(make_repl(), ":ast " + source)
        assert "FunctionDef" in output
        assert "Error" not in output


class TestReplExecutionBudget:
    """Each REPL input must get a fresh execution budget; the step and output
    counters must not accumulate across a long-lived session (F: MED-14)."""

    def test_step_budget_resets_between_inputs(self):
        repl = make_repl()
        # Tiny per-input budget: `1 + 1` costs only a few steps, but across many
        # inputs the cumulative count would exceed this without a per-input reset.
        repl.interpreter.max_steps = 40
        repl.interpreter._step_limit = 40

        for _ in range(100):
            out = repl_execute(repl, "1 + 1")
            assert "Step limit" not in out
            assert "=> 2" in out
        # The counter is reset each input, so it never climbs toward the budget.
        assert repl.interpreter.steps < 40

    def test_output_budget_resets_between_inputs(self):
        repl = make_repl()
        # A small cumulative output cap that a single print stays under but that
        # would be exceeded across many inputs without a per-input reset.
        repl.interpreter.sandbox_config.max_output_length = 60

        for _ in range(100):
            out = repl_execute(repl, 'print("hello from this repl input")')
            assert "Output limit" not in out
        assert repl.interpreter._output_length < 60


class TestNestedBlockCompletion:
    @pytest.mark.parametrize(
        "body",
        [
            "let f = fn() do return 1 end fn",
            "let f = fn() do\nreturn 1\nend fn",
            "let f = fn() -> 1",
            "let f = fn(g: (Int) -> Int) do return g(1) end fn",
            "if true then\nreturn ()\nelse if false then\nreturn ()\nend if",
        ],
    )
    def test_nested_construct_does_not_close_outer_function(self, body):
        source = "func main() -> Unit\n" + body
        assert REPL._has_unclosed_block(source)
        source += "\nreturn ()\nend func"
        assert not REPL._has_unclosed_block(source)
        output = repl_execute(make_repl(), source)
        assert "Error" not in output

    def test_block_lambda_keeps_reading_until_end_fn(self):
        source = "let f = fn() do\nreturn 1"
        assert REPL._has_unclosed_block(source)
        assert not REPL._has_unclosed_block(source + "\nend fn")

    def test_else_if_function_is_returned_and_executed(self):
        repl = make_repl()
        lines = [
            "func choose(x: Int) -> Int",
            "example 1 -> 1",
            "if x == 1 then",
            "return 1",
            "else if x == 2 then",
            "return 2",
            "else",
            "return 3",
            "end if",
            "end func",
        ]
        with patch("builtins.input", side_effect=lines):
            for _ in lines[:-1]:
                assert repl._read_input() is None
            source = repl._read_input()
        assert source == "\n".join(lines)
        assert "Defined." in repl_execute(repl, source)
        assert "=> 2" in repl_execute(repl, "choose(2)")


class TestReplTestBlocks:
    def test_test_block_runs_in_existing_environment(self):
        repl = make_repl()
        repl_execute(
            repl,
            "func identity(x: Int) -> Int\nexample 1 -> 1\nreturn x\nend func",
        )
        output = repl_execute(
            repl, 'test "identity"\nassert identity(2) == 2\nend test'
        )
        assert "Passed: identity" in output
        assert "Error" not in output

    def test_failed_assertion_is_reported(self):
        output = repl_execute(make_repl(), 'test "fails"\nassert false\nend test')
        assert "Error" in output
        assert "Passed:" not in output

    def test_ast_accepts_test_block(self):
        output = repl_process(make_repl(), ':ast test "works"\nassert true\nend test')
        assert "TestBlock" in output
        assert "Error" not in output


# ---------------------------------------------------------------------------
# Output, positions and type errors (#143)
# ---------------------------------------------------------------------------


class TestReplShowsProgramBehaviour:
    def test_print_output_is_shown(self):
        out = repl_execute(make_repl(), 'print("hi")')
        assert out == "hi\n"

    def test_output_before_an_error_is_shown_first(self):
        repl = make_repl()
        repl_execute(
            repl,
            'func noisy(n: Int) -> Int\n    example 0 -> 0\n    print("before")\n'
            "    return 10 / n\nend func\n",
        )
        out = repl_execute(repl, "noisy(0)")
        assert out.index("before") < out.index("Runtime Error")

    def test_loaded_main_prints(self, tmp_path):
        program = tmp_path / "hello.geno"
        program.write_text(
            'func main() -> Unit\n    print("from main")\nend func\n',
            encoding="utf-8",
        )
        repl = make_repl()
        repl_process(repl, f":load {program}")
        assert repl_execute(repl, "main()") == "from main\n"

    def test_failed_load_shows_its_output_and_does_not_leak_it(self, tmp_path):
        failing = tmp_path / "failing.geno"
        failing.write_text(
            'func main() -> Unit\n    print("partial")\n    let z = 1 / 0\n'
            "    print(z)\nend func\n",
            encoding="utf-8",
        )
        clean = tmp_path / "clean.geno"
        clean.write_text(
            "func one() -> Int\n    example () -> 1\n    return 1\nend func\n",
            encoding="utf-8",
        )
        repl = make_repl()
        out = repl_process(repl, f":load {failing}")
        assert "Error loading file" in out
        assert out.index("partial") < out.index("Error loading file")
        assert "partial" not in repl_process(repl, f":load {clean}")

    def test_test_block_output_precedes_its_pass_line(self):
        out = repl_execute(
            make_repl(),
            'test "prints"\n    print("during")\n    assert true\nend test\n',
        )
        assert out.index("during") < out.index("Passed: prints")

    def test_runtime_error_points_at_the_typed_input(self):
        out = repl_execute(make_repl(), "1 + (2 / 0)")
        assert "Division by zero" in out
        # The shared runtime report (proposal 0018): the input is the
        # ``<repl>`` frame, and the message line comes last.
        assert out.splitlines() == [
            "Stack trace (most recent call last):",
            "  <repl>:1:6 in <repl>",
            "Runtime Error: Division by zero: cannot compute 2 / 0",
        ]

    def test_runtime_error_shows_the_geno_stack(self):
        repl = make_repl()
        repl_execute(
            repl,
            "func inner(n: Int) -> Int\n    example 1 -> 1\n    if n > 5 then\n"
            '        panic("too big")\n    end if\n    return n\nend func\n',
        )
        repl_execute(
            repl,
            "func outer(n: Int) -> Int\n    example 1 -> 1\n"
            "    return inner(n)\nend func\n",
        )

        out = repl_execute(repl, "outer(9)")

        assert out.splitlines() == [
            "Stack trace (most recent call last):",
            "  <repl>:1:1 in <repl>",
            "  <repl>:3:12 in outer",
            "  <repl>:4:9 in inner",
            "Runtime Error: too big",
        ]

    def test_expression_type_errors_use_geno_diagnostics(self):
        out = repl_execute(make_repl(), '"a" + 1')
        assert out.startswith("Type Error: Cannot apply '+' to String and Int")
        assert "can only concatenate" not in out
        assert "at <repl>:1:" in out


def repl_session(repl: REPL, text: str) -> list[str]:
    """Type the lines of *text*; return what each complete input printed."""
    outputs = []
    with patch("builtins.input", side_effect=text.strip("\n").split("\n")):
        while True:
            try:
                source = repl._read_input()
            except StopIteration:
                assert repl.accumulated_source == []
                return outputs
            if source is not None:
                outputs.append(repl_process(repl, source).strip())


class TestReplReadsWholeInputs:
    @pytest.mark.parametrize(
        "body",
        [
            "    if x > 5 then\n        return 5\n    else\n"
            "        if x > 3 then\n            return 3\n        end if\n    end if",
            "    let a = [if x > 0 then 1 else 2 end if]",
            "    let a = [y for y in [x] if (if y > 0 then true else false end if)]",
            "    let a = [if [y for y in [x] if y > 0][0] > 0 then 1 else 2 end if]",
            "    let a = [fn() do\n        for i in [1, 2] do\n"
            "            if i > 1 then\n                return i\n            end if\n"
            "        end for\n        return 0\n    end fn]",
            # A chain, although its second `if` is indented.
            "    let a = if x > 5 then 1 else\n        if x > 3 then 2 else 3 end if",
        ],
    )
    def test_a_definition_is_read_to_its_last_line(self, body):
        lines = (
            f"func f(x: Int) -> Int\n    example 1 -> 1\n{body}\n    return x\nend func"
        )
        repl = make_repl()

        assert repl_session(repl, lines + "\nf(1)") == ["Defined.", "=> 1"]

    @pytest.mark.parametrize(
        "source",
        [
            '@json(unknown: "ignore")\ntype U = U(a: Int)',
            '@json(unknown: "ignore") type U = U(a: Int)',
            '@json(\n    unknown: "ignore"\n)\ntype U = U(a: Int)',
        ],
    )
    def test_an_annotation_waits_for_a_type(self, source):
        assert repl_session(make_repl(), source + "\nU(2)\n1 + 1") == [
            "Defined.",
            "=> U(a: 2)",
            "=> 2",
        ]

    def test_an_annotation_does_not_swallow_an_expression(self):
        error, value = repl_session(make_repl(), '@untested("x")\n1 + 1\n2 + 2')
        assert error.startswith("Syntax Error") and "at <repl>:2:1" in error
        assert value == "=> 4"

    def test_extern_functions_are_definitions(self):
        source = (
            "extern func sq(x: Float) -> Float with ffi\n"
            '    python "math:sqrt"\nend func'
        )
        defined, denied = repl_session(make_repl(), source + "\nsq(4.0)")
        assert defined == "Defined."
        assert "'sq' requires the 'ffi' capability" in denied

    @pytest.mark.parametrize("source", ["1 + )", "end", "import", "foo = = 3"])
    def test_syntax_errors_are_located_in_the_input(self, source):
        (output,) = repl_session(make_repl(), source)
        assert output.startswith("Syntax Error: ")
        assert "at <repl>:1:" in output and "wrapper" not in output


class TestReplRejectedDefinitions:
    """A definition the checker rejects leaves the earlier ones in force."""

    INC = "func f(x: Int) -> Int\n    example 1 -> 2\n    return x + 1\nend func"
    BAD = 'func f(s: String) -> Int\n    example "a" -> 1\n    return s\nend func'

    def test_function(self):
        outputs = repl_session(
            make_repl(), "\n".join([self.INC, self.BAD, "f(1)", 'f("a")'])
        )
        assert outputs[2] == "=> 2"
        assert "Type Error: Argument 1 type mismatch" in outputs[3]

    def test_first_definition(self):
        assert (
            "Type Error: Undefined function: f"
            in (repl_session(make_repl(), self.BAD + '\nf("a")')[1])
        )

    def test_type(self):
        outputs = repl_session(
            make_repl(),
            "type A = MkA(v: String)\n"
            'type A = MkA(v: Int, w: Int = "x")\n'
            'MkA("s")\nMkA("s", 1)',
        )
        assert outputs[2] == '=> MkA(v: "s")'
        assert "Type Error: Constructor MkA expects 1 arguments" in outputs[3]

    def test_trait(self):
        trait = "trait Shown\n    func shown(self: {}) -> String\nend trait"
        outputs = repl_session(
            make_repl(),
            trait.format("Nope") + "\n" + trait.format("Self"),
        )
        assert outputs[0].startswith("Type Error") and outputs[1] == "Defined."

    def test_loaded_file(self, tmp_path):
        path = tmp_path / "Bad.geno"
        path.write_text(self.BAD, encoding="utf-8")
        outputs = repl_session(make_repl(), f"{self.INC}\n:load {path}\nf(1)")
        assert "Error loading file" in outputs[1]
        assert outputs[2] == "=> 2"

    def test_accepted_redefinition_replaces_the_defaults(self):
        source = (
            "func g(x: Int{}) -> Int\n    example 1 -> 1\n    return x\nend func\ng()"
        )
        outputs = repl_session(
            make_repl(), source.format(" = 3") + "\n" + source.format("")
        )
        assert outputs[1] == "=> 3"
        assert outputs[3].startswith("Type Error")


class TestReplImports:
    SHAPES = (
        "type Shape = Circle(r: Int) | Square(s: Int)\n\n"
        "func area(s: Shape) -> Int\n"
        "    example Circle(1) -> 3\n    example Square(2) -> 4\n"
        "    match s with\n        | Circle(r) -> return 3 * r * r\n"
        "        | Square(x) -> return x * x\n    end match\nend func\n"
    )

    def test_imports_stay_in_force_at_the_prompt(self, tmp_path, monkeypatch):
        (tmp_path / "Shapes.geno").write_text(self.SHAPES, encoding="utf-8")
        monkeypatch.chdir(tmp_path)
        uses_alias = (
            "func one() -> Int\n    example () -> 3\n    return size(Disc(1))\nend func"
        )
        assert repl_session(
            make_repl(),
            "import Math\nMath.sqrt(4.0)\n"
            "import Shapes (Circle as Disc, area as size)\n"
            f"let n: Int = 2\nsize(Disc(2))\n{uses_alias}\none()\nMath.sqrt(9.0)",
        ) == [
            "Imported.",
            "=> 2.0",
            "Imported.",
            "Defined.",
            "=> 12",
            "Defined.",
            "=> 3",
            "=> 3.0",
        ]

    def test_imported_trait_bounds_stay_known_at_the_prompt(
        self, tmp_path, monkeypatch
    ):
        """The prompt's own trait of the same name is another trait."""
        (tmp_path / "Lib.geno").write_text(
            "type C = C(a: Int)\ntrait Tr\n    func go(self) -> Int\nend trait\n"
            "impl Tr for C\n    func go(self) -> Int\n        example C(1) -> 1\n"
            "        return self.a\n    end func\nend impl\n"
            "func run_it[T: Tr](c: T) -> Int\n    example C(1) -> 1\n"
            "    return c.go()\nend func\n",
            encoding="utf-8",
        )
        monkeypatch.chdir(tmp_path)
        trait = "trait Tr\n    func go(self) -> Int\nend trait"
        assert repl_session(make_repl(), f"import Lib\n{trait}\nrun_it(C(7))") == [
            "Imported.",
            "Defined.",
            "=> 7",
        ]

    COLORS = (
        "type Color = Red | Green\ntype Hue = Int\n\n"
        "func hue(c: Color) -> Hue\n    example Green -> 2\n"
        "    match c with\n        | Red -> return 1\n"
        "        | Green -> return 2\n    end match\nend func\n"
    )
    USE_COLOR = (
        "func twice(c: Color) -> Hue\n    example Red -> 2\n"
        "    return hue(c) * 2\nend func\ntwice(Green)"
    )

    @pytest.mark.parametrize(
        ("statement", "redefinition", "uses"),
        [
            ("import Colors", "type Color = Blue | Red", USE_COLOR + "\nRed\nBlue"),
            ("import Colors", "type Color = Red(x: Int)", USE_COLOR + "\nRed"),
            ("import Colors", "type Color = Int", USE_COLOR),
            ("import Colors", "type Hue = Hue(x: Int)", USE_COLOR + "\nHue(1)"),
            ("import Colors (Color, hue)", "type Color = Red | Blue", "hue(Green)"),
            ("import Colors (Red)", "type Color = Red | Blue", "Red"),
            ("import Colors (Red as R)", "type Other = R(x: Int)", "R"),
        ],
    )
    def test_importing_again_undoes_a_redefinition(
        self, tmp_path, monkeypatch, statement, redefinition, uses
    ):
        (tmp_path / "Colors.geno").write_text(self.COLORS, encoding="utf-8")
        monkeypatch.chdir(tmp_path)
        fresh = repl_session(make_repl(), f"{statement}\n{uses}")
        again = repl_session(
            make_repl(), f"{statement}\n{redefinition}\n{statement}\n{uses}"
        )
        assert set(again[: -len(fresh)]) <= {"Imported.", "Defined."}
        assert again[-len(fresh) :] == fresh

    def test_importing_again_drops_the_impls_of_a_redefinition(
        self, tmp_path, monkeypatch
    ):
        (tmp_path / "Colors.geno").write_text(self.COLORS, encoding="utf-8")
        monkeypatch.chdir(tmp_path)
        impl = (
            "impl Tr for Color\n    func go(self) -> Int\n"
            "        example Red -> {0}\n        return {0}\n    end func\nend impl\n"
        )
        outputs = repl_session(
            make_repl(),
            "import Colors\ntrait Tr\n    func go(self) -> Int\nend trait\n"
            "type Color = Red | Blue\n" + impl.format(5) + "go(Red)\n"
            "import Colors\ngo(Red)\n" + impl.format(6) + "go(Green)",
        )
        assert outputs[4:6] == ["=> 5", "Imported."]
        assert outputs[6].startswith("Type Error")
        assert outputs[7:] == ["Defined.", "=> 6"]

    @pytest.mark.parametrize(
        ("statement", "before", "after", "uses"),
        [
            ("import M", "type P = A | B", "type Q = A | C", "A\nB\nC"),
            ("import M", "type P = A(x: Int)", 'type P = A(y: String = "")', "A().y"),
            ("import M", "type P = A(x: Int)", "type P = Int", "A(1)"),
            (
                "import M",
                "type P = Int",
                "type P = A(x: Int)",
                "func f(p: P) -> Int\n    example A(1) -> 1\n    return p.x\n"
                "end func\nf(A(2))",
            ),
            ("import M (A as K)", "type P = A | B", "type Q = A(x: Int)", "K(1)"),
        ],
    )
    def test_importing_an_edited_module_again(
        self, tmp_path, monkeypatch, statement, before, after, uses
    ):
        module = tmp_path / "M.geno"
        monkeypatch.chdir(tmp_path)
        repl = make_repl()
        module.write_text(before + "\n", encoding="utf-8")
        assert repl_session(repl, statement) == ["Imported."]
        module.write_text(after + "\n", encoding="utf-8")
        fresh = repl_session(make_repl(), f"{statement}\n{uses}")
        again = repl_session(repl, f"{statement}\n{uses}")
        assert again == fresh

    def test_a_file_that_redefines_an_imported_type_loads_twice(self, tmp_path):
        (tmp_path / "Colors.geno").write_text(self.COLORS, encoding="utf-8")
        path = tmp_path / "Main.geno"
        path.write_text("import Colors\n\ntype Color = Red(x: Int)\n", "utf-8")
        loaded, again, value = repl_session(
            make_repl(), f":load {path}\n:load {path}\nRed(2)"
        )
        assert loaded == again
        assert value == "=> Red(x: 2)"

    def test_load_resolves_imports_next_to_the_file(self, tmp_path):
        (tmp_path / "Shapes.geno").write_text(self.SHAPES, encoding="utf-8")
        path = tmp_path / "Main.geno"
        path.write_text(
            "import Math\nimport Shapes\n\nfunc main() -> Float\n"
            "    return Math.sqrt(16.0) + int_to_float(area(Square(2)))\nend func\n",
            encoding="utf-8",
        )
        loaded, value = repl_session(make_repl(), f":load {path}\narea(Circle(1))")
        assert loaded.endswith("Loaded 3 definitions.\n=> 8.0")
        assert value == "=> 3"

    @pytest.mark.parametrize(
        ("file", "value"),
        [("Main.geno", "4.0"), ("geno_modules/MyLib/MyLib.geno", "2.0")],
    )
    def test_load_resolves_imports_as_run_does(self, tmp_path, file, value):
        sources = {
            "geno.toml": 'name = "app"\nversion = "0.1.0"\n\n[dependencies.MyLib]\n'
            'git = "https://example.test/mylib.git"\n',
            # The package was imported as Mylib until Geno 0.7.
            "Main.geno": "import Mylib\n\nfunc main() -> Float\n"
            "    return Mylib.root(16.0)\nend func\n",
            # A package imports the standard library, not the application's Math.
            "Math.geno": "export func cube(x: Int) -> Int\n    example 2 -> 8\n"
            "    return x * x * x\nend func\n",
            "geno_modules/MyLib/MyLib.geno": "import Math\n\n"
            "export func root(x: Float) -> Float\n    example 9.0 -> 3.0\n"
            "    return Math.sqrt(x)\nend func\n\n"
            "func main() -> Float\n    return root(4.0)\nend func\n",
        }
        for name, source in sources.items():
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(source, encoding="utf-8")

        [loaded] = repl_session(make_repl(), f":load {tmp_path / file}")
        assert loaded.endswith(f" definitions.\n=> {value}")

    def test_failed_imports_are_reported(self, tmp_path, monkeypatch):
        (tmp_path / "Bad.geno").write_text(
            TestReplRejectedDefinitions.BAD, encoding="utf-8"
        )
        monkeypatch.chdir(tmp_path)
        missing, bad, unknown, value = repl_session(
            make_repl(), "import Nope\nimport Bad\nimport Math (nope)\n1 + 1"
        )
        assert missing.startswith("Error: Module 'Nope' not found.")
        assert bad.startswith("Type Error: Return type mismatch") and "Bad" in bad
        assert "'Math' does not export 'nope'" in unknown
        assert value == "=> 2"


class TestReplExpressionTypes:
    @pytest.mark.parametrize(
        "source, message",
        [
            ("nope", "Undefined variable: nope"),
            ('1 + "a"', "Cannot apply '+' to Int and String"),
        ],
    )
    def test_type_reports_the_error_of_the_expression(self, source, message):
        shown, evaluated = repl_session(make_repl(), f":type {source}\n{source}")
        assert shown.startswith(f"Type Error: {message}")
        assert evaluated.startswith(shown)

    def test_typed_json_works_at_the_prompt(self):
        assert repl_session(
            make_repl(),
            'type U = U(a: Int)\njson_encode([1, 2])\njson_decode[U]("{\\"a\\": 1}")',
        ) == ["Defined.", "=> [1,2]", "=> Ok(value: U(a: 1))"]

    def test_generic_function_value_needs_its_type(self):
        output = repl_session(
            make_repl(),
            "func id[T](x: T) -> T\n    example 1 -> 1\n    return x\nend func\nid\n1",
        )
        assert "Cannot infer the type argument T" in output[1]
        assert output[2] == "=> 1"


class TestReplStatements:
    """An input stands at the prompt as a statement stands in ``main``."""

    def test_let_and_var_bind_any_expression(self):
        assert repl_session(
            make_repl(),
            """
let y = 1 + 2
let xs = [y, y * 2].map(fn(n: Int) -> n + 1)
xs
var total: Float = 1
total
let (a, b) = (y, "b")
b + to_string(a)
""",
        ) == ["Defined.", "Defined.", "=> [4, 7]", "Defined.", "=> 1.0", "Defined."] + [
            "=> b3"
        ]

    def test_every_statement_after_an_expression_runs(self):
        assert repl_session(
            make_repl(),
            r"""
var n = 1
print("before") \
n = 7
n
print("a") \
print("b")
print("c") \
let z = n + 1 \
z
1 + 2 \
missing
10 \
- 2
:type 1 \
2
""",
        ) == [
            *("Defined.", "before", "=> 7", "a\nb", "c\n=> 8"),
            "Type Error: Undefined variable: missing\n  at <repl>:2:1",
            *("=> 8", "Syntax Error: Expected one expression"),
        ]

    def test_assignments_and_loops_run(self):
        assert repl_session(
            make_repl(),
            """
var n = 1
n = n + 1
n += 3
for i in [1, 2, 3] do
    let twice = i * 2
    n = n + twice
end for
while n > 10 do
    n = n - 4
end while
if n == 9 then
    print("nine")
end if
n
twice
type P = P(x: Int)
var p = P(1)
p.x = n
p
""",
        ) == ["Defined.", "", "", "", "", "nine", "=> 9"] + [
            "Type Error: Undefined variable: twice. Did you mean 'slice'?\n"
            "  at <repl>:1:1",
            "Defined.",
            "Defined.",
            "",
            "=> P(x: 9)",
        ]

    def test_an_if_or_match_with_a_value_still_shows_it(self):
        assert repl_session(
            make_repl(),
            """
let n = 2
if n > 1 then "many" else "one" end if
match n with
    | 2 -> "two"
    | _ -> "other"
end match
""",
        ) == ["Defined.", "=> many", "=> two"]

    def test_functions_and_lambdas_share_the_names(self):
        assert repl_session(
            make_repl(),
            """
var n = 1
func bump(by: Int) -> Int
    example 0 -> n
    n = n + by
    return n
end func
bump(4)
n
let add = fn(x: Int) -> x + n
n = 10
add(1)
""",
        ) == ["Defined.", "Defined.", "=> 5", "=> 5", "Defined.", "", "=> 11"]

    def test_a_name_can_get_another_type_or_kind(self):
        assert repl_session(
            make_repl(),
            """
let y = 1
let y = "a"
let y = y + "!"
y
func y() -> Int
    example () -> 1
    return 1
end func
y()
let length = 3
length
import Args (ArgSpec, parse_args)
parse_args(ArgSpec(program: "a"), [to_string(length)]).is_ok()
""",
        ) == ["Defined."] * 3 + ["=> a!", "Defined.", "=> 1", "Defined.", "=> 3"] + [
            "Imported.",
            "=> true",
        ]

    def test_an_input_that_fails_binds_nothing(self):
        repl = make_repl()
        assert repl_execute(repl, "let z = 1 / 0").splitlines() == [
            "Stack trace (most recent call last):",
            "  <repl>:1:9 in <repl>",
            "Runtime Error: Division by zero: cannot compute 1 / 0",
        ]
        assert "Undefined variable: z" in repl_execute(repl, "z")
        repl_execute(repl, "let y = 1")
        assert "Type mismatch in 'let y'" in repl_execute(repl, 'let y: Int = "a"')
        assert "=> 1" in repl_execute(repl, "y")
        assert "Cannot assign to immutable variable: y" in repl_execute(repl, "y = 2")

    def test_a_value_cannot_hide_a_trait_method(self):
        repl = make_repl()
        repl_execute(
            repl, "trait Named\n    func name(self: Self) -> String\nend trait"
        )
        assert "conflicts with a trait dispatcher" in repl_execute(repl, "let name = 1")

    def test_await_runs_an_async_function(self):
        assert repl_session(
            make_repl(),
            """
async func later(n: Int) -> Int
    return n + 1
end func
await later(4)
let w = await later(5)
w
""",
        ) == ["Defined.", "=> 5", "Defined.", "=> 6"]

    def test_effects_reach_a_statement(self):
        repl = make_repl()
        assert "'fs_read_text' requires the 'fs'" in repl_execute(
            repl, 'let text = fs_read_text("a")'
        )
        loud = 'func loud(s: String) -> Unit with io\n    example "" -> ()\n'
        repl_execute(repl, loud + "    print(s)\nend func")
        assert repl_execute(repl, 'for s in ["a", "b"] do loud(s) end for') == "a\nb\n"
        refused = loud.replace("loud", "quiet").replace(" with io", " with random")
        assert "undeclared effects: io" in repl_execute(
            repl, refused + "    loud(s)\nend func"
        )

    def test_a_deep_call_works_in_a_binding_and_alone(self):
        outputs = repl_session(
            make_repl(),
            """
func down(n: Int) -> Int
    example 0 -> 0
    if n == 0 then
        return 0
    end if
    return 1 + down(n - 1)
end func
down(5000)
let deep = down(5000)
""",
        )
        assert outputs == ["Defined.", "=> 5000", "Defined."]

    @pytest.mark.parametrize(
        ("source", "message"),
        [("return 1", "Return outside of function"), ("break", "outside of loop")],
    )
    def test_what_needs_a_function_or_loop(self, source, message):
        assert message in repl_execute(make_repl(), source)

    def test_ast_shows_statements_without_a_wrapper(self):
        out = repl_process(make_repl(), ":ast n = 1")
        assert "AssignStatement:" in out and "__repl_eval__" not in out


class TestReplReadsToTheEnd:
    @pytest.mark.parametrize(
        ("source", "result"),
        [
            ("[\n1,\n2\n]", "=> [1, 2]"),
            ("max(\n  1,\n  2\n)", "=> 2"),
            ("1 +\n2", "=> 3"),
            ("true and\nnot\nfalse", "=> true"),
            ("[1, 2] |>\nlength", "=> 2"),
            ("(fn(x: Int) ->\nx + 1)(2)", "=> 3"),
            ("let y =\n1 + 2", "Defined."),
            ("[x for x in [1, 2, 3]\nif x > 1]", "=> [2, 3]"),
        ],
    )
    def test_an_open_bracket_or_operator_goes_on(self, source, result):
        assert repl_session(make_repl(), source) == [result]

    @pytest.mark.parametrize(
        "source", ["(1, 2]", "1)", "[1}", "f(if x then (1 end if)"]
    )
    def test_a_bracket_that_cannot_close_is_reported_at_once(self, source):
        (output,) = repl_session(make_repl(), source)
        assert output.startswith("Syntax Error: ")

    def test_a_type_goes_on_over_its_variants(self):
        outputs = repl_session(
            make_repl(),
            """
type Color = Red
    | Green
    // the last one
    | Blue

[Red, Green, Blue]
type Shape = Circle(r: Float) |
    Dot
Dot
type Id = Int
let id: Id = 1
""",
        )
        assert outputs == ["Defined.", "=> [Red, Green, Blue]", "Defined."] + [
            "=> Dot",
            "Defined.",
            "Defined.",
        ]

    @pytest.mark.parametrize(
        ("lines", "shown"),
        [
            (["type Id = Int"], "Defined."),
            (["1 +"], "Syntax Error: Unexpected end of input"),
            (["func f() -> Int"], "Syntax Error: Expected"),
        ],
    )
    def test_the_end_of_the_input_ends_it(self, lines, shown):
        out = io.StringIO()
        with (
            patch("builtins.input", side_effect=[*lines, EOFError]) as read,
            patch.object(REPL, "_save_history"),
            redirect_stdout(out),
        ):
            make_repl().run()
        assert shown in out.getvalue()
        assert out.getvalue().endswith("Goodbye!\n")
        assert read.call_count == len(lines) + 1

    def test_an_interrupt_drops_a_held_type(self):
        out = io.StringIO()
        typed = ["type Id = Int", KeyboardInterrupt, "1 + 1", EOFError]
        with (
            patch("builtins.input", side_effect=typed),
            patch.object(REPL, "_save_history"),
            redirect_stdout(out),
        ):
            make_repl().run()
        assert "Defined." not in out.getvalue()
        assert "=> 2" in out.getvalue()

    def test_a_command_is_one_line(self):
        assert not REPL._has_unclosed_block(":load a (1")
        assert not REPL._has_unclosed_block(":load a,")
        assert REPL._has_unclosed_block(":type (1")
