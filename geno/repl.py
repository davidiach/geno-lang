"""
Geno REPL
=========

Interactive read-eval-print loop for Geno.

Features:
- Multi-line input (detects unclosed blocks and brackets)
- Tab completion (functions, types, builtins)
- Persistent history (~/.geno_history)
- :type, :load, :ast, :clear commands
"""

import sys
import traceback
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import Any, cast

from . import __version__
from .ast_nodes import (
    Expression,
    ExpressionStatement,
    FunctionDef,
    ImportStatement,
    Program,
    ReturnStatement,
    Statement,
    TestBlock,
)
from .builtin_registry import all_builtin_names
from .host_grant import HostGrant
from .interpreter import Interpreter
from .interpreter import RuntimeError as GenoRuntimeError
from .lexer import Lexer, LexerError
from .parser import ParseError, ParseErrors, Parser
from .parser_base import skip_annotations
from .runtime_report import CapturedStack
from .sandbox import SandboxConfig, SandboxError
from .tokens import Token, TokenType, token_type_to_str
from .typechecker import TypeChecker, TypeError
from .types import TypeEnv


def _is_unit_result(value: Any) -> bool:
    """Return whether *value* represents absence of a printable value or Unit."""
    return value is None or (type(value) is tuple and not value)


_DEFINITION_STARTERS = {
    "FUNC",
    "TYPE",
    "ASYNC",
    "EXPORT",
    "AT",
    "TRAIT",
    "IMPL",
    "TEST",
    "IMPORT",
}

# What starts a statement that is not also an expression.
_STATEMENT_STARTERS = {
    TokenType.LET,
    TokenType.VAR,
    TokenType.FOR,
    TokenType.WHILE,
    TokenType.RETURN,
    TokenType.BREAK,
    TokenType.CONTINUE,
}

_BRACKET_PAIRS = {
    TokenType.LPAREN: TokenType.RPAREN,
    TokenType.LBRACKET: TokenType.RBRACKET,
    TokenType.LBRACE: TokenType.RBRACE,
}

# A line that ends in one of these goes on in the next line.
_CONTINUING_TOKENS = {
    TokenType.PLUS,
    TokenType.MINUS,
    TokenType.STAR,
    TokenType.SLASH,
    TokenType.PERCENT,
    TokenType.DOUBLESTAR,
    TokenType.AMPERSAND,
    TokenType.CARET,
    TokenType.TILDE,
    TokenType.LSHIFT,
    TokenType.RSHIFT,
    TokenType.EQ,
    TokenType.NEQ,
    TokenType.LT,
    TokenType.GT,
    TokenType.LTE,
    TokenType.GTE,
    TokenType.AND,
    TokenType.OR,
    TokenType.NOT,
    TokenType.ASSIGN,
    TokenType.ARROW,
    TokenType.PIPE,
    TokenType.BAR,
    TokenType.COMMA,
}


def _is_type_definition(source: str) -> bool:
    try:
        return _first_word(Lexer(source, "<repl>").tokenize()) is TokenType.TYPE
    except LexerError:
        return False


def _is_definition(tokens: Sequence[Token]) -> bool:
    """Whether an input holds definitions, as opposed to an expression."""
    return tokens[0].type.name in _DEFINITION_STARTERS or (
        # `extern` is a keyword only here (see Parser._at_extern_def).
        tokens[0].value == "extern" and tokens[1].type is TokenType.FUNC
    )


def _first_word(tokens: Sequence[Token]) -> TokenType:
    """The token that an input starts with, after `export` and annotations."""
    start = 1 if tokens[0].type is TokenType.EXPORT else 0
    return tokens[skip_annotations(tokens, start)].type


def _parse_expression(tokens: list[Token]) -> Expression:
    """Parse an expression as the value that a function returns.

    Its tokens are lexed on their own and spliced in, so diagnostics point at
    the line and column the user typed.
    """
    wrapper = "<repl-wrapper>"
    header = Lexer(
        "func __repl_eval__() -> Int\n    example () -> 0\n    return ", wrapper
    ).tokenize()[:-1]
    footer = Lexer("\nend func __repl_eval__\n", wrapper).tokenize()
    try:
        program = Parser(header + tokens[:-1] + footer).parse_program()
    except (ParseError, ParseErrors) as exc:
        errors = exc.errors if isinstance(exc, ParseErrors) else [exc]
        for error in errors:
            if error.location.filename != wrapper:
                raise error from None
        raise ParseError("Unexpected end of input", tokens[-1].location) from None
    statement, *more = cast(FunctionDef, program.definitions[0]).body
    if more:
        raise ParseError("Expected one expression", more[0].location)
    return cast(ReturnStatement, statement).value


def _parse_statements(tokens: list[Token], source: str) -> list[Statement]:
    """Parse statements as they stand in the body of a function."""
    parser = Parser(tokens, source)
    statements = parser._parse_statement_list()
    if not parser._check(TokenType.EOF):
        raise parser._error(f"Unexpected {token_type_to_str(tokens[parser.pos].type)}")
    if parser.errors:
        raise ParseErrors(parser.errors)
    return statements


def _parse_input(
    tokens: list[Token], source: str
) -> Program | Expression | list[Statement]:
    """Parse one input: definitions, an expression or statements."""
    if _is_definition(tokens):
        return Parser(tokens, source).parse_program()
    if tokens[0].type in _STATEMENT_STARTERS:
        try:
            return _parse_statements(tokens, source)
        except (ParseError, ParseErrors):
            try:  # A constant with definitions after it, as in a file.
                return Parser(tokens, source).parse_program()
            except (ParseError, ParseErrors):
                pass
            raise
    try:
        return _parse_expression(tokens)
    except ParseError as error:
        try:
            return _parse_statements(tokens, source)
        except (ParseError, ParseErrors) as exc:
            other = exc.errors[0] if isinstance(exc, ParseErrors) else exc
        # The reading that got further is the one that was meant.
        raise max(error, other, key=_error_position) from None


def _error_position(error: ParseError | LexerError) -> tuple[int, int]:
    return error.location.line, error.location.column


def _is_comprehension_filter(tokens: Sequence[Token], index: int) -> bool:
    """Whether the ``if`` at *index*, inside brackets, has no ``then``."""
    unmatched = 0  # each `if` seen in these brackets, less each `then`
    enclosing: list[int] = []
    for token in tokens[index:]:
        if token.type is TokenType.IF:
            unmatched += 1
        elif token.type is TokenType.THEN:
            unmatched -= 1
            if unmatched == 0:
                return False
        elif token.type is TokenType.LBRACKET:
            enclosing.append(unmatched)
        elif token.type is TokenType.RBRACKET:
            if not enclosing:
                return True
            unmatched = enclosing.pop()
    return False


def _copied(value: Any, depth: int = 2) -> Any:
    """A copy of a container and the containers in it; anything else as it is."""
    if depth and type(value) is dict:
        return {key: _copied(item, depth - 1) for key, item in value.items()}
    return type(value)(value) if type(value) in (list, set) else value


@contextmanager
def _undone_on_error(checker: TypeChecker) -> Iterator[None]:
    """Put the checker's definitions back when the program checked is rejected.

    It records every signature before it checks the first body.
    """
    saved = [
        (holder, {name: _copied(value) for name, value in vars(holder).items()})
        for holder in (checker, checker.global_env)
    ]
    try:
        yield
    except BaseException:
        for holder, attributes in saved:
            vars(holder).update(attributes)
        raise


BANNER = f"""
╔═══════════════════════════════════════════════════════════════════╗
║                GENO - LLM-Native Programming Language             ║
║                        Version {__version__:<34s} ║
╠═══════════════════════════════════════════════════════════════════╣
║  Commands:                                                        ║
║    :help     - Show this help message                             ║
║    :load     - Load a file                                        ║
║    :type     - Show type of expression                            ║
║    :ast      - Show AST of expression                             ║
║    :clear    - Clear environment                                  ║
║    :quit     - Exit REPL                                          ║
╚═══════════════════════════════════════════════════════════════════╝
"""

HELP_TEXT = """
Geno REPL Commands:
  :help          Show this help message
  :load <file>   Load and execute a Geno source file
  :type <expr>   Show the type of an expression
  :ast <code>    Show the parsed AST
  :clear         Clear the environment (reset all definitions)
  :quit, :q      Exit the REPL

You can enter:
  - Function definitions: func foo(x: Int) -> Int ... end func
  - Type definitions: type Option[T] = Some(value: T) | None
  - Expressions: 1 + 2, quicksort([3, 1, 2]), await fetch(url)
  - Statements: let x = f(5), var n = 0, n = n + 1, for i in xs do ... end for
  - Imports: import Math (a standard module, or one in the current directory)

Multi-line input:
  An open block, bracket or triple-quoted string continues on the next line, and
  so does a line that ends with an operator, `=`, `|` or `,`.
  A type continues while lines start with `|`. An empty line ends it.
  End any other line with \\ to continue on the next line.
"""


class REPL:
    """Interactive REPL for Geno.

    The REPL runs in local/trusted mode.  A 30-second sandbox timeout is
    applied as UX protection against accidental infinite loops, not as a
    security boundary.
    """

    _HISTORY_FILE = Path.home() / ".geno_history"
    _HISTORY_SIZE = 1000

    # Block-opening keywords that require a matching "end".  ``type`` is
    # *not* included — Geno type declarations are single-expression
    # ``type Foo = ...`` with optional ``|`` variant continuation lines
    # and never use ``end type``.  Including it made the REPL swallow
    # one-line aliases by waiting forever for an ``end`` that would
    # never come (F-0024 in #663).
    _BLOCK_OPENERS = {
        "func",
        "if",
        "while",
        "for",
        "match",
        "trait",
        "impl",
        "test",
    }

    def __init__(self, grant: HostGrant | None = None) -> None:
        self._grant = grant or HostGrant.default()
        self.interpreter = self._new_interpreter()
        self.type_checker = TypeChecker()
        self.running = True
        self.history: list[str] = []
        self.accumulated_source: list[str] = []
        # A complete type is held until a line that does not continue it. That
        # line is then the next one to read, or the end of the input is.
        self._holds_type = False
        self._next_line: str | None = None
        self._at_end = False
        self._setup_readline()

    def _new_interpreter(self) -> Interpreter:
        # Timeout protects against accidental infinite loops in interactive use.
        # The REPL is a local/trusted surface -- it is NOT a production sandbox.
        interpreter = self._grant.interpreter(
            SandboxConfig(timeout=30.0), self._grant.host_table(Path.cwd() / "<repl>")
        )
        # Imported modules keep the builtins that a `let` hides at the prompt.
        interpreter._note_builtins()
        return interpreter

    def _setup_readline(self) -> None:
        """Configure readline for tab completion and persistent history."""
        try:
            import readline as readline_module
        except ImportError:
            return
        readline = cast(Any, readline_module)

        # Tab completion
        readline.set_completer(self._complete)
        readline.parse_and_bind("tab: complete")
        readline.set_completer_delims(" \t\n(,)=:")

        # Load history
        try:
            if self._HISTORY_FILE.exists():
                readline.read_history_file(str(self._HISTORY_FILE))
        except OSError:
            pass
        readline.set_history_length(self._HISTORY_SIZE)

    def _save_history(self) -> None:
        """Save readline history to disk."""
        try:
            import readline as readline_module

            readline = cast(Any, readline_module)
            readline.write_history_file(str(self._HISTORY_FILE))
        except (ImportError, OSError):
            pass

    def _complete(self, text: str, state: int) -> str | None:
        """Tab completion callback for readline."""
        if state == 0:
            self._completions = self._get_completions(text)
        if state < len(self._completions):
            return self._completions[state]
        return None

    _completions: list[str] = []

    def _get_completions(self, prefix: str) -> list[str]:
        """Generate completions matching prefix."""
        candidates: set[str] = set(all_builtin_names())

        # Keywords
        candidates.update(REPL._BLOCK_OPENERS)
        for kw in (
            "let",
            "var",
            "return",
            "end",
            "example",
            "import",
            "true",
            "false",
            "and",
            "or",
            "not",
            "do",
            "then",
            "else",
            "in",
            "with",
            "async",
            "await",
            "break",
            "continue",
        ):
            candidates.add(kw)

        # User-defined names from interpreter
        candidates.update(self.interpreter.functions.keys())

        # User-defined types and variant constructors
        for type_name, type_def in self.interpreter.type_defs.items():
            candidates.add(type_name)
            for variant in type_def.variants:
                candidates.add(variant.name)

        # REPL commands
        for cmd in (":help", ":load", ":type", ":ast", ":clear", ":quit", ":q"):
            candidates.add(cmd)

        return sorted(c for c in candidates if c.startswith(prefix))

    def run(self) -> None:
        """Run the REPL loop."""
        print(BANNER)

        try:
            while self.running:
                try:
                    line = self._read_input()
                    if line is None:
                        continue

                    self._process_input(line)

                except KeyboardInterrupt:
                    self._take_input()
                    print("\nInterrupted. Type :quit to exit.")
                except EOFError:
                    print("\nGoodbye!")
                    break
        finally:
            self._save_history()

    def _read_input(self) -> str | None:
        """Read a line, and return the input that it completes, if any.

        An input goes on while a block or bracket is open or its last line ends
        in an operator. A complete type is returned at the line after it.
        """
        line, self._next_line = self._next_line, None
        if line is None:
            if self._at_end:
                raise EOFError
            try:
                line = input("... " if self.accumulated_source else ">>> ")
            except EOFError:
                if not self.accumulated_source:
                    raise
                self._at_end = True  # an unfinished input is reported first
                return self._take_input()

        if self._holds_type:
            # The comments between two variants belong to the type as well.
            if not line.lstrip().startswith(("|", "//")):
                self._next_line = line if line.strip() else None
                return self._take_input()
            self._holds_type = False

        # Handle explicit line continuation
        if line.endswith("\\"):
            self.accumulated_source.append(line[:-1])
            return None

        self.accumulated_source.append(line)
        full = "\n".join(self.accumulated_source)
        if self._has_unclosed_block(full):
            return None
        self._holds_type = _is_type_definition(full)
        return None if self._holds_type else self._take_input()

    def _take_input(self) -> str:
        """The lines read so far, which the next input does not include."""
        lines, self.accumulated_source = self.accumulated_source, []
        self._holds_type = False
        return "\n".join(lines)

    @staticmethod
    def _strip_comment(line: str) -> str:
        """Remove the // line-comment portion that is not inside a string."""
        in_str = False
        quote_char = ""
        i = 0
        while i < len(line):
            ch = line[i]
            if in_str:
                if ch == "\\" and i + 1 < len(line):
                    i += 2  # skip escaped character
                    continue
                if ch == quote_char:
                    in_str = False
            else:
                if ch == '"' or ch == "'":
                    in_str = True
                    quote_char = ch
                elif ch == "/" and i + 1 < len(line) and line[i + 1] == "/":
                    return line[:i]
            i += 1
        return line

    @staticmethod
    def _strip_triple_quotes(line: str, in_triple: bool) -> tuple:
        """Strip triple-quoted content from *line*.

        Returns ``(code_outside_strings, still_in_triple)`` where
        *code_outside_strings* contains only the portions of the line
        that are outside triple-quoted regions.
        """
        result: list[str] = []
        i = 0
        while i < len(line):
            pos = line.find('"""', i)
            if in_triple:
                if pos == -1:
                    break  # rest of line is inside triple-quote
                in_triple = False
                i = pos + 3
            else:
                if pos == -1:
                    result.append(line[i:])
                    break
                result.append(line[i:pos])
                in_triple = True
                i = pos + 3
        return "".join(result), in_triple

    @staticmethod
    def _has_unclosed_block(source: str) -> bool:
        """Whether *source* ends in an open block or bracket, or an operator."""
        command, _, argument = source.lstrip().partition(" ")
        if command.startswith(":"):
            if command.lower() not in (":type", ":ast"):
                return False
            source = argument
        try:
            tokens = Lexer(source, "<repl>").tokenize()
        except LexerError as exc:
            return exc.message in {
                "Unterminated multi-line string",
                "Unterminated block comment",
            }
        # Each open block's keyword, and how many brackets were open around it.
        blocks: list[tuple[str, int]] = []
        # The token that closes each open bracket.
        brackets: list[TokenType] = []
        closing_keyword = False
        impl_header = False
        for index, token in enumerate(tokens):
            word = token.type.name.lower()
            outside = blocks[-1][1] if blocks else 0
            if token.type in _BRACKET_PAIRS:
                brackets.append(_BRACKET_PAIRS[token.type])
            elif token.type in _BRACKET_PAIRS.values():
                if len(brackets) <= outside or brackets.pop() is not token.type:
                    return False  # No later line can make this valid.
            if closing_keyword:
                closing_keyword = False
                continue
            if word == "end":
                if len(brackets) > outside:
                    return False  # Nor this: a bracket is open in the block.
                if blocks:
                    blocks.pop()
                closing_keyword = True
            elif word == "fn":
                # Only block lambdas need an end fn; expression lambdas use ->.
                # Skip the balanced parameter list, including function types.
                parentheses = 0
                for following in tokens[index + 1 :]:
                    kind = following.type.name
                    if kind == "LPAREN":
                        parentheses += 1
                    elif kind == "RPAREN":
                        parentheses -= 1
                    elif parentheses == 0:
                        if kind == "DO":
                            blocks.append(("fn", len(brackets)))
                        break
            elif word in REPL._BLOCK_OPENERS:
                if word == "if" and index and tokens[index - 1].type.name == "ELSE":
                    # An else-if chain shares its final end if. An `if` indented
                    # on the line below is nested, as in _parse_if_statement.
                    here, before = token.location, tokens[index - 1].location
                    if here.line == before.line or here.column <= before.column:
                        continue
                if word == "impl":
                    impl_header = True
                elif word == "for" and impl_header:
                    impl_header = False
                    continue  # The type in an impl header follows `for`.
                if word == "func" and blocks and blocks[-1][0] == "trait":
                    continue  # Trait methods are signatures, with no end func.
                # List comprehension clauses do not open blocks.
                if len(brackets) > outside and (
                    word == "for"
                    or (word == "if" and _is_comprehension_filter(tokens, index))
                ):
                    continue
                blocks.append((word, len(brackets)))
        if brackets or (len(tokens) > 1 and tokens[-2].type in _CONTINUING_TOKENS):
            return True
        if not blocks:
            # An annotation belongs to the definition that follows it.
            return len(tokens) > 1 and _first_word(tokens) is TokenType.EOF
        # In an `if` expression, an `else` and an `if` on the next line are a
        # chain however they are indented. Ask the parser at a closing line.
        last_line = tokens[-2].location.line
        if any(
            token.type is TokenType.END and token.location.line == last_line
            for token in tokens
        ):
            try:
                _parse_input(tokens, source)
                return False
            except (LexerError, ParseError, ParseErrors):
                pass
        return True

    def _process_input(self, line: str) -> None:
        """Process a line of input."""
        line = line.strip()

        if not line:
            return

        # Handle commands
        if line.startswith(":"):
            self._handle_command(line)
            return

        # Try to parse and execute
        self._execute(line)

    def _handle_command(self, line: str) -> None:
        """Handle a REPL command."""
        parts = line.split(None, 1)
        command = parts[0].lower()
        arg = parts[1] if len(parts) > 1 else ""

        if command in (":quit", ":q"):
            print("Goodbye!")
            self.running = False

        elif command == ":help":
            print(HELP_TEXT)

        elif command == ":clear":
            self.interpreter = self._new_interpreter()
            self.type_checker = TypeChecker()
            print("Environment cleared.")

        elif command == ":load":
            self._load_file(arg)

        elif command == ":type":
            self._show_type(arg)

        elif command == ":ast":
            self._show_ast(arg)

        else:
            print(f"Unknown command: {command}")
            print("Type :help for available commands.")

    def _execute(self, source: str) -> None:
        """Execute source code."""
        # Each REPL input runs with a fresh execution budget. The interpreter's
        # step counter and cumulative output length persist for the lifetime of
        # the interpreter, and nothing resets them between inputs, so a
        # long-lived session would eventually fail every input with
        # StepLimitExceeded (or an output-limit error) — recoverable only via
        # :clear, which discards all definitions. Reset them per input so each
        # entry is bounded independently. (The wall-clock deadline is already
        # applied per run by Interpreter.run.)
        self.interpreter.steps = 0
        self.interpreter._output_length = 0
        self.interpreter.output_buffer.clear()
        try:
            # Try parsing as a program (definitions)
            tokens = Lexer(source, "<repl>").tokenize()
            parsed = _parse_input(tokens, source)

            # Check if it looks like a definition
            if isinstance(parsed, Program):
                program = parsed
                from .api import _parse_modules
                from .module_resolver import resolve_modules

                # An import is resolved as in a file of the current directory.
                modules = resolve_modules(Path.cwd() / "<repl>", program)
                result = self._define(program, _parse_modules(modules))
                for definition in program.definitions:
                    if isinstance(definition, TestBlock):
                        test_env = self.interpreter.global_env.child()
                        with self.interpreter._execution_deadline(
                            self.interpreter.sandbox_config.timeout
                        ):
                            for statement in definition.body:
                                self.interpreter.exec_stmt(statement, test_env)
                        self._flush_output()
                        print(f"Passed: {definition.name}")
                self._flush_output()
                if not _is_unit_result(result):
                    self._show_result(result)
                elif all(isinstance(d, ImportStatement) for d in program.definitions):
                    print("Imported.")
                else:
                    print("Defined.")

            else:
                if isinstance(parsed, list):
                    result, defined = self._run_statements(parsed)
                else:
                    result, defined = self._eval_expression(parsed), False
                self._flush_output()
                if not _is_unit_result(result):
                    self._show_result(result)
                elif defined:
                    print("Defined.")

            self.history.append(source)

        except (LexerError, ParseError, ParseErrors) as e:
            self._flush_output()
            for error in e.errors if isinstance(e, ParseErrors) else [e]:
                print(f"Syntax Error: {error.message}")
                print(f"  at {error.location}")

        except TypeError as e:
            self._flush_output()
            print(f"Type Error: {e.message}")
            if hasattr(e, "location"):
                print(f"  at {e.location}")

        except GenoRuntimeError as e:
            self._flush_output()
            # The shared runtime report (proposal 0018): the Geno stack (or
            # ``  at <location>``), a snippet when the source is a file, then
            # ``Runtime Error: <message>`` last.
            from .cli._util import runtime_report_lines

            for line in runtime_report_lines(e):
                print(line)

        except Exception as e:
            self._flush_output()
            print(f"Error: {e}")
            if "--debug" in sys.argv:
                traceback.print_exc()

    def _show_result(self, result: Any) -> None:
        with self.interpreter.run_deadline():
            print(f"=> {self.interpreter.format_result(result)}")

    def _flush_output(self) -> None:
        """Show what the last input printed; the interpreter only buffers it."""
        output = self.interpreter.get_output()
        self.interpreter.output_buffer.clear()
        if output:
            print(output, end="")

    def _define(self, program: Program, modules: dict[str, Program]) -> Any:
        """Check *program* and its imports, then run it."""
        from .api import _check_modules

        summaries = _check_modules(modules, None, "all")
        with _undone_on_error(self.type_checker):
            self.type_checker.check_program(program, modules=summaries)
        return self.interpreter.run(program, modules=modules)

    def _type_of(self, expression: Expression) -> Any:
        """Type check an expression typed at the prompt."""
        with self._checking_input() as checker:
            return checker._check_expression(expression, checker.global_env)

    @contextmanager
    def _checking_input(self) -> Iterator[TypeChecker]:
        """The checker, for code that stands at the prompt as if in ``main``."""
        checker = self.type_checker
        checker.errors = []
        checker._in_main_function = True
        try:
            yield checker
            checker._check_generic_value_refs()
            checker._settle_typed_json_calls()
        finally:
            checker._in_main_function = False
        if checker.errors:
            raise checker.errors[0]

    def _check_statements(self, statements: list[Statement]) -> list[TypeEnv]:
        """Type check *statements*; return the scope that each one adds.

        A scope for each lets a name get another type, as in a later input."""
        scopes: list[TypeEnv] = []
        with _undone_on_error(self.type_checker), self._checking_input() as checker:
            scope = checker.global_env
            for statement in statements:
                scope = scope.child()
                checker._check_statement(statement, scope)
                for name in scope.bindings:
                    if name in checker.trait_methods:
                        checker._report_dispatcher_name(name, statement.location)
                scopes.append(scope)
        return scopes

    def _run_statements(self, statements: list[Statement]) -> tuple[Any, bool]:
        """Check and run *statements*, whose names stay bound at the prompt.

        Returns the value of a last statement that is an expression, and whether
        anything was bound.
        """
        interpreter = self.interpreter
        global_env = interpreter.global_env
        scopes = self._check_statements(statements)
        result = None
        for statement, scope in zip(statements, scopes):
            if isinstance(statement, ExpressionStatement):
                result = self._eval_expression(statement.expression, check=False)
            else:
                result = None
                self._run_input(partial(interpreter.exec_stmt, statement, global_env))
            # Only now: the value may have failed.
            for name, type_ in scope.bindings.items():
                self.type_checker._bind_global_value(
                    name, type_, mutable=name in scope.mutable_vars
                )
        return result, any(scope.bindings for scope in scopes)

    def _eval_expression(self, expression: Expression, *, check: bool = True) -> Any:
        """Evaluate an expression typed at the prompt."""
        if check:
            self._type_of(expression)
        interpreter = self.interpreter
        return self._run_input(
            partial(interpreter.eval_expr, expression, interpreter.global_env)
        )

    def _run_input(self, body: Callable[[], Any]) -> Any:
        """Run code of the prompt in a stack frame called ``<repl>``."""
        interpreter = self.interpreter

        def run() -> Any:
            interpreter._call_stack.append(("<repl>", None))
            try:
                with interpreter._execution_deadline(
                    interpreter.sandbox_config.timeout
                ):
                    return body()
            except (GenoRuntimeError, SandboxError) as e:
                if e.geno_stack is None:
                    e.geno_stack = CapturedStack(
                        list(interpreter._call_stack), e.location
                    )
                raise
            finally:
                interpreter._call_stack.pop()

        return interpreter.run_with_recursion_room(run)

    def _load_file(self, filename: str) -> None:
        """Load and execute a file."""
        if not filename:
            print("Usage: :load <filename>")
            return

        try:
            with open(filename, encoding="utf-8-sig") as f:
                source = f.read()

            print(f"Loading {filename}...")

            tokens = Lexer(source, filename).tokenize()
            program = Parser(tokens, source).parse_program()
            definitions = len(program.definitions)
            modules: dict[str, Program] = {}
            if any(isinstance(d, ImportStatement) for d in program.definitions):
                from .project_resolution import resolve_project_context

                context = resolve_project_context(filename)
                modules = context.parsed_modules
                # Its imports name the modules by the keys of *modules*.
                program = context.dependency_graph.parsed[context.entrypoint]

            result = self._define(program, modules)
            self._flush_output()

            print(f"Loaded {definitions} definitions.")
            if not _is_unit_result(result):
                self._show_result(result)

        except FileNotFoundError:
            print(f"File not found: {filename}")
        except Exception as e:  # Boundary: diverse parse/typecheck/runtime errors
            # What the program printed before failing still belongs to it.
            self._flush_output()
            print(f"Error loading file: {e}")

    def _show_type(self, source: str) -> None:
        """Show the type of an expression."""
        if not source:
            print("Usage: :type <expression>")
            return

        try:
            expression = _parse_expression(Lexer(source, "<repl>").tokenize())
            print(f"{source} : {self._type_of(expression)}")

        except (LexerError, ParseError) as e:
            print(f"Syntax Error: {e.message}")
        except TypeError as e:
            print(f"Type Error: {e.message}")
        except Exception as e:
            print(f"Error: {e}")

    def _show_ast(self, source: str) -> None:
        """Show the AST of source code."""
        if not source:
            print("Usage: :ast <code>")
            return

        try:
            tokens = Lexer(source, "<repl>").tokenize()

            print("Tokens:")
            for tok in tokens:
                print(f"  {tok}")

            tree = _parse_input(tokens, source)

            print("\nAST:")
            for node in tree if isinstance(tree, list) else [tree]:
                self._print_ast(node, indent=0)

        except (LexerError, ParseError, ParseErrors, RecursionError) as e:
            print(f"Error: {e}")

    def _print_ast(self, node, indent: int = 0) -> None:
        """Pretty print an AST node."""
        prefix = "  " * indent
        node_type = type(node).__name__

        if hasattr(node, "__dataclass_fields__"):
            print(f"{prefix}{node_type}:")
            for field_name in node.__dataclass_fields__:
                value = getattr(node, field_name)
                if field_name == "location":
                    continue
                print(f"{prefix}  {field_name}:", end="")
                if isinstance(value, list):
                    if value:
                        print()
                        for item in value:
                            self._print_ast(item, indent + 2)
                    else:
                        print(" []")
                elif hasattr(value, "__dataclass_fields__"):
                    print()
                    self._print_ast(value, indent + 2)
                else:
                    print(f" {value!r}")
        else:
            print(f"{prefix}{node!r}")


def run_repl(grant: HostGrant | None = None) -> None:
    """Entry point for the REPL. *grant* is what ``--cap`` gives its inputs."""
    repl = REPL(grant)
    repl.run()


if __name__ == "__main__":
    run_repl()
