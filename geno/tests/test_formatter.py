"""Tests for geno fmt auto-formatter."""

import pytest

from geno.formatter import format_source


class TestMultilineStrings:
    @pytest.mark.parametrize(
        "literal",
        [
            '"""  alpha  \nend func\n  omega  """',
            '"""first\n\n   \nlast\n"""',
            '"""/* comment text\nif true then\n// literal text\n"""',
            '"""  first  \r\n\tsecond\t"""',
        ],
    )
    def test_literal_contents_survive_formatting(self, literal):
        from geno.lexer import Lexer
        from geno.tokens import TokenType

        source = f"func main() -> String\nreturn {literal}\nend func\n"
        formatted = format_source(source)
        before = [
            token.value
            for token in Lexer(source).tokenize()
            if token.type == TokenType.STRING
        ]
        after = [
            token.value
            for token in Lexer(formatted).tokenize()
            if token.type == TokenType.STRING
        ]

        assert before == after
        assert f"    return {literal}\nend func\n" in formatted
        assert format_source(formatted) == formatted

    def test_multiple_literals_and_comment_delimiters_are_distinct(self):
        source = (
            '// triple quotes in comment: """\n'
            "func main() -> String\n"
            'return "__geno_format_literal_0__" + """ a \n b """ + """ c \n d """\n'
            "end func\n"
        )
        expected = source.replace("\nreturn ", "\n    return ")
        assert format_source(source) == expected

    def test_incomplete_multiline_literal_is_left_unchanged(self):
        source = 'func main() -> String\nreturn """text  \n  unclosed  '
        assert format_source(source) == source


class TestBasicIndentation:
    def test_function_body(self):
        source = (
            "func add(x: Int, y: Int) -> Int\n"
            "example 1, 2 -> 3\n"
            "return x + y\n"
            "end func\n"
        )
        expected = (
            "func add(x: Int, y: Int) -> Int\n"
            "    example 1, 2 -> 3\n"
            "    return x + y\n"
            "end func\n"
        )
        assert format_source(source) == expected

    def test_if_else(self):
        source = (
            "func abs(x: Int) -> Int\n"
            "example -1 -> 1\n"
            "if x < 0 then\n"
            "return -x\n"
            "else\n"
            "return x\n"
            "end if\n"
            "end func\n"
        )
        result = format_source(source)
        lines = result.strip().split("\n")
        assert lines[0] == "func abs(x: Int) -> Int"
        assert lines[1] == "    example -1 -> 1"
        assert lines[2] == "    if x < 0 then"
        assert lines[3] == "        return -x"
        assert lines[4] == "    else"
        assert lines[5] == "        return x"
        assert lines[6] == "    end if"
        assert lines[7] == "end func"

    def test_match_block(self):
        source = (
            "func f(x: Int) -> Int\n"
            "example 1 -> 1\n"
            "match x with\n"
            "| 0 -> return 0\n"
            "| _ -> return x\n"
            "end match\n"
            "end func\n"
        )
        result = format_source(source)
        lines = result.strip().split("\n")
        assert lines[2] == "    match x with"
        assert lines[3] == "        | 0 -> return 0"
        assert lines[4] == "        | _ -> return x"
        assert lines[5] == "    end match"

    def test_nested_blocks(self):
        source = (
            "func f(x: Int) -> Int\n"
            "example 1 -> 1\n"
            "if x > 0 then\n"
            "while x > 0 do\n"
            "return x\n"
            "end while\n"
            "end if\n"
            "return 0\n"
            "end func\n"
        )
        result = format_source(source)
        lines = result.strip().split("\n")
        assert lines[3] == "        while x > 0 do"
        assert lines[4] == "            return x"
        assert lines[5] == "        end while"


class TestCommentPreservation:
    def test_line_comments_preserved(self):
        source = (
            "// This is a comment\n"
            "func f(x: Int) -> Int\n"
            "    example 1 -> 1\n"
            "    // inner comment\n"
            "    return x\n"
            "end func\n"
        )
        result = format_source(source)
        assert "// This is a comment" in result
        assert "// inner comment" in result

    def test_blank_lines_preserved(self):
        source = (
            "func f(x: Int) -> Int\n"
            "    example 1 -> 1\n"
            "    return x\n"
            "end func\n"
            "\n"
            "func g(x: Int) -> Int\n"
            "    example 2 -> 2\n"
            "    return x\n"
            "end func\n"
        )
        result = format_source(source)
        assert "\n\n" in result


class TestIdempotency:
    def test_already_formatted(self):
        source = (
            "func add(x: Int, y: Int) -> Int\n"
            "    example 1, 2 -> 3\n"
            "    return x + y\n"
            "end func\n"
        )
        assert format_source(source) == source

    def test_double_format(self):
        source = (
            "func f(x: Int) -> Int\n"
            "example 1 -> 1\n"
            "if x > 0 then\n"
            "return x\n"
            "else\n"
            "return -x\n"
            "end if\n"
            "end func\n"
        )
        once = format_source(source)
        twice = format_source(once)
        assert once == twice


class TestEdgeCases:
    def test_empty_source(self):
        assert format_source("") == "\n"

    def test_type_definition(self):
        source = "type Color = Red\n| Green\n| Blue\n"
        result = format_source(source)
        # type opens a block, | lines get indented
        assert "    | Green" in result
        assert "    | Blue" in result

    def test_trait_and_impl(self):
        source = (
            "trait Describable\n"
            "func describe(self: Self) -> String\n"
            "end trait\n"
            "\n"
            "impl Describable for Int\n"
            "func describe(self: Int) -> String\n"
            'example 5 -> "5"\n'
            "return to_string(self)\n"
            "end func\n"
            "end impl\n"
        )
        result = format_source(source)
        lines = result.strip().split("\n")
        assert lines[0] == "trait Describable"
        assert lines[1] == "    func describe(self: Self) -> String"
        assert lines[2] == "end trait"

    def test_test_block(self):
        source = 'test "double works"\nassert double(2) == 4\nend test\n'
        result = format_source(source)
        lines = result.strip().split("\n")
        assert lines[0] == 'test "double works"'
        assert lines[1] == "    assert double(2) == 4"
        assert lines[2] == "end test"

    def test_for_loop(self):
        source = (
            "func f(items: List[Int]) -> Int\n"
            "example [1] -> 1\n"
            "for item in items do\n"
            "return item\n"
            "end for\n"
            "return 0\n"
            "end func\n"
        )
        result = format_source(source)
        lines = result.strip().split("\n")
        assert lines[2] == "    for item in items do"
        assert lines[3] == "        return item"
        assert lines[4] == "    end for"

    def test_trailing_newline(self):
        source = "func f(x: Int) -> Int\n    example 1 -> 1\n    return x\nend func"
        result = format_source(source)
        assert result.endswith("\n")
        assert not result.endswith("\n\n")

    def test_inline_if_then_end_if(self):
        source = (
            "func clamp(value: Int, lo: Int, hi: Int) -> Int\n"
            "    example 5, 0, 10 -> 5\n"
            "    if value < lo then return lo end if\n"
            "    if value > hi then return hi end if\n"
            "    return value\n"
            "end func\n"
        )
        result = format_source(source)
        lines = result.strip().split("\n")
        # Both inline ifs should be at the same indent level
        assert lines[2] == "    if value < lo then return lo end if"
        assert lines[3] == "    if value > hi then return hi end if"

    def test_string_contents_do_not_close_inline_block(self):
        source = (
            "func f(message: String) -> Int\n"
            'if message == "end if" then\n'
            "return 1\n"
            "end if\n"
            "return 0\n"
            "end func\n"
        )
        result = format_source(source)
        lines = result.strip().split("\n")
        assert lines[1] == '    if message == "end if" then'
        assert lines[2] == "        return 1"
        assert lines[3] == "    end if"
        assert lines[4] == "    return 0"
        assert lines[5] == "end func"

    def test_import_at_top_level(self):
        source = "import Utils\n\nfunc main() -> Int\n    return 42\nend func\n"
        result = format_source(source)
        assert result.startswith("import Utils\n")


class TestBlockCommentEdgeCases:
    def test_block_comment_marker_inside_string(self):
        """/* inside a string literal should NOT trigger block comment mode."""
        source = (
            "func check_val() -> String\n"
            '    example () -> "a"\n'
            '    let s: String = "hello /* world"\n'
            "    return s\n"
            "end func\n"
        )
        result = format_source(source)
        lines = result.strip().split("\n")
        # The return should still be indented inside the function, not
        # corrupted by a false block-comment detection
        assert lines[2] == '    let s: String = "hello /* world"'
        assert lines[3] == "    return s"
        assert lines[4] == "end func"

    def test_real_block_comment_still_works(self):
        """A real block comment should still be handled."""
        source = "/* this is\na comment */\nfunc foo() -> Int\nreturn 1\nend func\n"
        result = format_source(source)
        lines = result.strip().split("\n")
        assert lines[0] == "/* this is"
        assert lines[1] == "a comment */"
        assert lines[3] == "    return 1"


class TestTypeVariantBlankLines:
    def test_blank_line_between_variants(self):
        """Blank line between type variants should preserve indentation."""
        source = "type Color = Red\n\n| Green\n| Blue\n"
        result = format_source(source)
        lines = result.strip().split("\n")
        # Variants after blank line should still be indented
        assert lines[2] == "    | Green"
        assert lines[3] == "    | Blue"

    def test_comment_between_variants(self):
        """Comments between type variants should preserve type-list indentation."""
        source = (
            "type Color = Red\n"
            "// secondary colors\n"
            "| Green\n"
            "/* terminal color */\n"
            "| Blue\n"
        )
        result = format_source(source)
        lines = result.strip().split("\n")
        assert lines[1] == "    // secondary colors"
        assert lines[2] == "    | Green"
        assert lines[3] == "    /* terminal color */"
        assert lines[4] == "    | Blue"


class TestRoundtrip:
    """Verify formatter preserves AST structure on all shipped files."""

    def _strip_locations(self, s: str) -> str:
        import re

        return re.sub(r"(location|filename)=SourceLocation\([^)]*\)", "LOC", s)

    def _check_roundtrip(self, path: str) -> None:
        from geno.parser import parse

        source = open(path).read()
        formatted = format_source(source)
        ast_before = self._strip_locations(str(parse(source)))
        ast_after = self._strip_locations(str(parse(formatted)))
        assert ast_before == ast_after, f"AST mismatch for {path}"

    def test_all_examples_roundtrip(self):
        """Formatter preserves AST structure on all example programs."""
        import glob

        files = sorted(glob.glob("examples/**/*.geno", recursive=True))
        assert len(files) >= 10, f"Expected >=10 example files, found {len(files)}"
        for f in files:
            self._check_roundtrip(f)

    def test_all_selfhost_roundtrip(self):
        """Formatter preserves AST structure on all selfhost files."""
        import glob

        files = sorted(glob.glob("selfhost/*.geno"))
        assert len(files) >= 5, f"Expected >=5 selfhost files, found {len(files)}"
        for f in files:
            self._check_roundtrip(f)

    def test_examples_are_formatted(self):
        """All example files pass geno fmt --check."""
        import glob

        files = sorted(glob.glob("examples/**/*.geno", recursive=True))
        for f in files:
            source = open(f).read()
            assert format_source(source) == source, f"{f} is not formatted"

    def test_selfhost_is_formatted(self):
        """All selfhost files pass geno fmt --check."""
        import glob

        files = sorted(glob.glob("selfhost/*.geno"))
        for f in files:
            source = open(f).read()
            assert format_source(source) == source, f"{f} is not formatted"


class TestExportKeywordIndentation:
    """Regression tests for #663 / F-0020.  The formatter used to
    classify lines by their first token, so ``export func`` / ``export
    type`` bypassed the block-opener handling intended for ``func`` /
    ``type`` and came out with the wrong depth."""

    def test_export_func_opens_block(self):
        source = (
            "export func add(x: Int, y: Int) -> Int\n"
            "example 1, 2 -> 3\n"
            "return x + y\n"
            "end func\n"
        )
        expected = (
            "export func add(x: Int, y: Int) -> Int\n"
            "    example 1, 2 -> 3\n"
            "    return x + y\n"
            "end func\n"
        )
        assert format_source(source) == expected

    def test_export_type_is_not_treated_as_block(self):
        """``export type Foo = Bar`` is a single-line alias; the
        formatter must not begin indenting subsequent top-level
        definitions as if they were inside an open block."""
        source = "export type MyInt = Int\n\nfunc main() -> Int\nreturn 0\nend func\n"
        expected = (
            "export type MyInt = Int\n\nfunc main() -> Int\n    return 0\nend func\n"
        )
        assert format_source(source) == expected

    def test_export_async_func_opens_block(self):
        """``export async func`` is a real construct (used across
        ``geno/tests/test_qualified_imports.py``).  The ``async func``
        detection must run against the post-``export`` prefix so the
        body gets indented like a regular ``async func``."""
        source = (
            "export async func fetch(url: String) -> String\n"
            'example "x" -> "ok"\n'
            'return "ok"\n'
            "end func\n"
        )
        expected = (
            "export async func fetch(url: String) -> String\n"
            '    example "x" -> "ok"\n'
            '    return "ok"\n'
            "end func\n"
        )
        assert format_source(source) == expected


class TestFormatFilesErrorBoundary:
    """`geno fmt` must not abort the whole run when one file cannot be read."""

    def test_unreadable_file_does_not_abort_run(self, tmp_path, capsys):
        from geno._cli_format import format_files

        good = tmp_path / "good.geno"
        good.write_text(
            "func add(x: Int, y: Int) -> Int\n"
            "example 1, 2 -> 3\n"
            "return x + y\n"
            "end func\n"
        )
        bad = tmp_path / "bad.geno"
        bad.write_bytes(b"\xff\xfe func main() -> Int\n")

        with pytest.raises(SystemExit) as exc_info:
            format_files(str(tmp_path))

        assert exc_info.value.code == 1  # non-zero: a file failed
        captured = capsys.readouterr()
        # The unreadable file is reported to stderr, not raised as a traceback...
        assert "bad.geno" in captured.err
        assert "cannot read" in captured.err
        # ...and the good file was still formatted rather than skipped by the abort.
        assert "good.geno" in captured.out
        assert good.read_text(encoding="utf-8").startswith(
            "func add(x: Int, y: Int) -> Int\n    example"
        )


def _assert_fixed_point_and_parses(source: str) -> None:
    from geno.parser import parse

    assert format_source(source) == source
    parse(source)


class TestStructurePreservation:
    """Formatting must never change how a program parses (#131)."""

    def test_match_expression_assigned_to_existing_variable(self):
        source = (
            "func f(n: Int) -> Int\n"
            "    example 1 -> 11\n"
            "    var r = 0\n"
            "    if n > 0 then\n"
            "        r = match n with\n"
            "            | 1 -> 10\n"
            "            | _ -> 20\n"
            "        end match\n"
            "    else\n"
            "        if n < 0 then\n"
            "            r = -1\n"
            "        end if\n"
            "        r = r * 100\n"
            "    end if\n"
            "    return r\n"
            "end func\n"
        )
        _assert_fixed_point_and_parses(source)

    def test_returned_match_expression(self):
        source = (
            "func f(x: Option[Int]) -> Int\n"
            "    example Some(1) -> 1\n"
            "    return match x with\n"
            "        | Some(v) -> v\n"
            "        | None -> 0\n"
            "    end match\n"
            "end func\n"
            "\n"
            "func main() -> Unit\n"
            "    print(f(None))\n"
            "end func\n"
        )
        _assert_fixed_point_and_parses(source)

    def test_block_lambda_body(self):
        source = (
            "func g(n: Int) -> Int\n"
            "    example 1 -> 2\n"
            "    let h = fn(x: Int) do\n"
            "        let y = x + 1\n"
            "        return y\n"
            "    end fn\n"
            "    let ys = map([n], fn(x: Int) do\n"
            "        return x\n"
            "    end fn)\n"
            "    return h(n)\n"
            "end func\n"
        )
        _assert_fixed_point_and_parses(source)

    def test_else_newline_if_chain_stays_level(self):
        source = (
            "func sign(n: Int) -> String\n"
            '    example 5 -> "pos"\n'
            "    if n > 0 then\n"
            '        return "pos"\n'
            "    else\n"
            "    if n < 0 then\n"
            '        return "neg"\n'
            "    else\n"
            '        return "zero"\n'
            "    end if\n"
            "end func\n"
        )
        _assert_fixed_point_and_parses(source)

    def test_comprehension_and_impl_for_do_not_open_blocks(self):
        source = (
            "trait Show\n"
            "    func show(self: Int) -> String\n"
            "end trait\n"
            "\n"
            "impl Show for Int\n"
            "    func show(self: Int) -> String\n"
            '        example 1 -> "1"\n'
            "        return to_string(self)\n"
            "    end func\n"
            "end impl\n"
            "\n"
            "func evens(xs: List[Int]) -> List[Int]\n"
            "    example [1, 2] -> [2]\n"
            "    return [x for x: Int in xs if x % 2 == 0]\n"
            "end func\n"
        )
        _assert_fixed_point_and_parses(source)

    def test_guard_refuses_a_meaning_change(self, monkeypatch):
        from geno import formatter
        from geno.formatter import FormatError

        source = (
            "func sign(n: Int) -> String\n"
            '    example 5 -> "pos"\n'
            "    if n > 0 then\n"
            '        return "pos"\n'
            "    else\n"
            "    if n < 0 then\n"
            '        return "neg"\n'
            "    end if\n"
            "end func\n"
        )
        broken = source.replace("    if n < 0", "        if n < 0")
        monkeypatch.setattr(
            formatter, "_format_source_text", lambda _src, **_options: broken
        )
        with pytest.raises(FormatError):
            format_source(source)

    def test_guard_checks_files_with_expect_headers(self, monkeypatch):
        from geno import formatter
        from geno.formatter import FormatError

        source = (
            "# EXPECT: E503\n"
            "func sign(n: Int) -> String\n"
            '    example 5 -> "pos"\n'
            "    if n > 0 then\n"
            '        return "pos"\n'
            "    else\n"
            "    if n < 0 then\n"
            '        return "neg"\n'
            "    end if\n"
            "end func\n"
        )
        broken = source.replace("    if n < 0", "        if n < 0")
        monkeypatch.setattr(
            formatter, "_format_source_text", lambda _src, **_options: broken
        )
        with pytest.raises(FormatError):
            format_source(source)

    def test_cli_reports_a_refused_file_and_leaves_it(
        self, tmp_path, capsys, monkeypatch
    ):
        from geno import formatter
        from geno._cli_format import format_files

        target = tmp_path / "prog.geno"
        target.write_text("func main() -> Unit\nprint(1)\nend func\n")
        monkeypatch.setattr(
            formatter,
            "_format_source_text",
            lambda _src, **_options: "func main( -> Unit\n",
        )
        with pytest.raises(SystemExit) as exc_info:
            format_files(str(target))
        assert exc_info.value.code == 1
        assert "cannot format" in capsys.readouterr().err
        assert target.read_text() == "func main() -> Unit\nprint(1)\nend func\n"


class TestContinuationLines:
    """Lines inside open brackets keep a hanging indent (#145)."""

    def test_named_arguments_and_closing_paren(self):
        source = (
            "func main() -> Unit\n"
            "    let s = substring(\n"
            '        text: "hello",\n'
            "        start: 0,\n"
            "        stop: 2\n"
            "    )\n"
            "    print(s)\n"
            "end func\n"
        )
        _assert_fixed_point_and_parses(source)
        flattened = "\n".join(line.strip() for line in source.split("\n"))
        assert format_source(flattened) == source

    def test_multi_line_record_type(self):
        source = "type P = P(\n    x: Int,\n    y: Int\n)\n"
        _assert_fixed_point_and_parses(source)

    def test_pipeline_continuation(self):
        source = (
            "func main() -> Unit\n"
            "    let xs = [1, 2, 3]\n"
            "        |> map(_, fn(x: Int) -> x + 1)\n"
            "        |> filter(_, fn(x: Int) -> x > 2)\n"
            "    print(xs)\n"
            "end func\n"
        )
        _assert_fixed_point_and_parses(source)


class TestCanonicalLayout:
    """Layout rules added when the formatter became Stable (milestone M9)."""

    def test_an_arm_body_below_its_pattern_is_indented_under_it(self):
        source = (
            "func f(o: Option[Int]) -> Int\n"
            "    example None -> 0\n"
            "    match o with\n"
            "    | Some(n) ->\n"
            "    let m = n + 1\n"
            "    return m\n"
            "    // the empty case\n"
            "    | None ->\n"
            "    return 0\n"
            "    end match\n"
            "end func\n"
        )
        assert format_source(source) == (
            "func f(o: Option[Int]) -> Int\n"
            "    example None -> 0\n"
            "    match o with\n"
            "        | Some(n) ->\n"
            "            let m = n + 1\n"
            "            return m\n"
            "        // the empty case\n"
            "        | None ->\n"
            "            return 0\n"
            "    end match\n"
            "end func\n"
        )

    def test_a_method_chain_continues_the_line_above(self):
        source = (
            "func main() -> Unit\n"
            "    let total = [1, 2]\n"
            ".map(fn(x) -> x * 2)\n"
            "        .filter(fn(x) -> x > 2)\n"
            "    print(total)\n"
            "end func\n"
        )
        assert format_source(source) == (
            "func main() -> Unit\n"
            "    let total = [1, 2]\n"
            "        .map(fn(x) -> x * 2)\n"
            "        .filter(fn(x) -> x > 2)\n"
            "    print(total)\n"
            "end func\n"
        )

    @pytest.mark.parametrize("ending", ["=", "+", "and", "->", "|>"])
    def test_a_line_ending_in_an_operator_continues(self, ending):
        rest = {"->": "fn(x: Int) ->", "|>": "1 |>"}.get(ending, f"x {ending}")
        tail = {"->": "x * 2", "|>": "inc(_)"}.get(ending, "1")
        source = f"func main() -> Unit\n    let y = {rest}\n{tail}\nend func\n"
        lines = format_source(source).splitlines()
        assert lines[2] == "        " + tail

    def test_a_string_at_the_end_of_a_line_does_not_continue_it(self):
        source = (
            "func f(s: String) -> String\n"
            '    example "a" -> "b"\n'
            '    return "b"\n'
            "end func\n"
        )
        assert format_source(source) == source

    def test_an_open_bracket_already_indents_a_lambda_body(self):
        source = (
            "func main() -> Unit\n"
            "    print([1].map(fn(x: Int) ->\n"
            "        x * 2\n"
            "    ))\n"
            "end func\n"
        )
        assert format_source(source) == source

    def test_runs_of_blank_lines_collapse(self):
        source = "\n\nfunc main() -> Unit\n\n\n    print(1)\nend func\n\n\n"
        assert (
            format_source(source) == "func main() -> Unit\n\n    print(1)\nend func\n"
        )


class TestCanonicalSpacing:
    @pytest.mark.parametrize(
        ("line", "expected"),
        [
            ("let x=a+b*-c", "let x = a + b * -c"),
            ("print( f(x ,y) )", "print(f(x, y))"),
            ("xs.map(fn (x)->x*2)", "xs.map(fn(x) -> x * 2)"),
            ("let [x , ...rest] = xs", "let [x, ...rest] = xs"),
            ("let y = ?todo", "let y = ?todo"),
            ("return f(x)?", "return f(x)?"),
            ('let m = { "a" : 1 }', 'let m = {"a": 1}'),
            ('let s = f"a {b}"  +  "  c  "', 'let s = f"a {b}" + "  c  "'),
            ("let r = p with (x:1)", "let r = p with (x: 1)"),
            ("let n = t.0.1 + x.0", "let n = t.0.1 + x.0"),
            ("return not(x) and ~y", "return not (x) and ~y"),
            ("let a = b   // keep   this", "let a = b   // keep   this"),
            ('@untested( "r" )', '@untested("r")'),
        ],
    )
    def test_spaces_between_tokens(self, line, expected):
        from geno.formatter import _normalize_spacing

        assert _normalize_spacing(line) == expected

    def test_a_signature_is_spaced(self):
        source = "func id[T: Ord](x:T)->T\n    example 1 -> 1\n    return x\nend func\n"
        assert format_source(source).splitlines()[0] == "func id[T: Ord](x: T) -> T"

    def test_a_mistyped_compound_assignment_stays_together(self):
        from geno.formatter import _normalize_spacing

        assert _normalize_spacing("x += 1") == "x += 1"

    def test_spacing_falls_back_to_indentation_when_it_would_change_the_program(
        self, monkeypatch
    ):
        from geno import formatter

        source = "func main() -> Unit\nprint(1 - 2)\nend func\n"
        monkeypatch.setattr(formatter, "_normalize_spacing", lambda _line: "print(1)")
        assert format_source(source) == (
            "func main() -> Unit\n    print(1 - 2)\nend func\n"
        )


class TestPanicsExamples:
    """`example <inputs> panics "m"` (proposal 0017) formats like any example."""

    MESSY = (
        "type Box = MkBox(n: Int)\n"
        "\n"
        "trait Checked\n"
        "func check(self: Self) -> Int\n"
        "end trait\n"
        "\n"
        "impl Checked for Box\n"
        "func check(self: Box) -> Int\n"
        'example   MkBox( 0 )   panics   "zero"\n'
        "return 10 / self.n\n"
        "end func\n"
        "end impl\n"
        "\n"
        "func div(a:Int,b:Int)->Int\n"
        "  example 6,3 -> 2\n"
        '      example 1 ,0    panics\t"division"   // the zero case\n'
        "example (1,0)panics\n"
        '  example -1 , 0 panics """by "zero" """\n'
        "return a/b\n"
        "end func\n"
        "\n"
        "func usage() -> String\n"
        "example ()   panics\n"
        'panic("usage")\n'
        "end func\n"
    )

    def test_messy_lines_are_canonicalized(self):
        formatted = format_source(self.MESSY)
        lines = formatted.splitlines()

        assert '        example MkBox(0) panics "zero"' in lines
        assert '    example 1, 0 panics "division"   // the zero case' in lines
        assert "    example (1, 0) panics" in lines
        assert '    example -1, 0 panics """by "zero" """' in lines
        assert "    example () panics" in lines

    def test_round_trip_keeps_the_program(self):
        from geno.formatter import _ast_key
        from geno.parser import parse

        formatted = format_source(self.MESSY)

        assert _ast_key(parse(formatted)) == _ast_key(parse(self.MESSY))

    def test_idempotent(self):
        once = format_source(self.MESSY)

        assert format_source(once) == once

    def test_a_changed_message_is_a_different_program(self):
        from geno.formatter import _ast_key
        from geno.parser import parse

        source = (
            'func f(n: Int) -> Int\n    example 1 panics "a"\n    return n\nend func\n'
        )
        other = source.replace('"a"', '"b"')

        assert _ast_key(parse(source)) != _ast_key(parse(other))


# Each program is in canonical layout already. The first group is told apart by
# what is a comment or a string, the second by what stays open between lines.
_ALREADY_FORMATTED = {
    "a block comment opener inside a line comment": """\
// Reads every file under src/*
func main() -> Unit
    if true then
        print("a")  // also src/*
        print("/*")
    end if
end func
""",
    "a string alone on a continuation line": """\
func greet(name: String) -> Int
    example "Al" -> 17
    let text = "Hello " + name +
        ", welcome"
    let size = length(text)
    return size
end func
""",
    "code after an inline block comment": """\
func main() -> Unit
    let a = scale(3, /* factor ( */ 4)
    if a > 0 then
        print(a)
    /* the end */ end if
    print("done")
end func
""",
    "a comment that opens after one that closes": """\
func main() -> Unit
    let a = 1 /* first */ + 2 /* second
        note
    */
    /* show it */
    print(a)
end func
""",
    "a block opened before a multi-line comment, and one after it": """\
func main() -> Unit
    if a then /* why
                 so */
        print(1)
    end if
    /* and
       now */ if b then
        print(2)
    end if
end func
""",
    "text laid out inside a block comment": """\
/*
Usage:
    parse(text)
        |> render()

  - a list
*/
func main() -> Unit
    print(1)
end func
""",
    "a wrapped interpolation": """\
func main() -> Unit
    print(f"{max(
        1,
      2)} {"a"}")
    print(2)
end func
""",
    "a variant whose fields span lines": """\
type Shape =
    | Circle(
        r: Int
    )
    // flat
    | Square(side: Int)
    | Empty

func main() -> Unit
    print(Empty)
end func
""",
    "variants after an unbarred first one": """\
type Shape =
    Circle(r: Int)
    | @json(name: "sq")
    Square(side: Int)
    | Empty
@untested("draws")
func main() -> Unit
    print(Empty)
end func
""",
    "an annotation on the line of the type": """\
@json(rename_all: "snake_case") type Shape =
    | Circle(r: Int)
    | Empty
""",
    "variants level with an = on its own line": """\
type Shape
= Circle(
    r: Int
)
| Empty
""",
    "an arm whose pattern spans lines": """\
func port(c: Cfg) -> Int
    match c with
        | Cfg(
            port: p,
            ..
        ) ->
            let q = p
            return q
        /* anything
             else */
        | _ -> return 0
    end match
end func
""",
    "a lambda whose do starts a line": """\
func main() -> Unit
    let g = fn(x: Int)
        do
            return x + 1
        end fn
    let y = g(1)
    print(y)
end func
""",
    "operators and comments that start a continuation line": """\
func f(a: Int, b: Int) -> Bool
    example 1, 2 -> true
    requires a > 0
        and b > 0
    if a > 1
        and b > 2
        // the header is indented once
        or a - b
        == 3 then
        return true
    end if
    let y = if a > 1 then 1 else 2 end if
        - 1
        // twice
        * -2
    let z = max(a
        - 1,
        -1)
    match a
        + 1 with
        | 1 -> return b
            in [1]
        | x when x > 1
            and x < 3 ->
            let q = [x]
                // the first
                .length()
                - 1
            return -q
                != 1
        | _ ->
            return y
                not in [z]
    end match
end func
""",
    "if expressions inside brackets": """\
func main() -> Unit
    let xs = [1, 2]
    if length(xs) > 1 then
        print(if length(xs) > 5 then "big" else "small" end if)
        draw(
            size: if length(xs) > 2 then
                1
            else if length(xs) > 1 then
                2
            else
                3
            end if,
            scale: 1 + if xs[0] > 1 then 1 else 2 end if
        )
        print("done")
    end if
    print([x for x in xs if x > 1])
    print([x for x in if xs[0] > 1 then xs else [3] end if if x > 1])
    print([
        if x > 1 then x else 0 end if
        for x in xs
        if x > 0
    ])
    print("end")
end func
""",
}


class TestLayoutState:
    """What one line leaves open is known on the next."""

    @pytest.mark.parametrize("name", _ALREADY_FORMATTED)
    def test_a_formatted_program_is_unchanged(self, name):
        _assert_fixed_point_and_parses(_ALREADY_FORMATTED[name])

    @pytest.mark.parametrize(
        "name",
        sorted(
            _ALREADY_FORMATTED.keys()
            - {
                # Their unindented text is another valid layout.
                "a comment that opens after one that closes",
                "a block opened before a multi-line comment, and one after it",
                "text laid out inside a block comment",
                "a wrapped interpolation",
                "an arm whose pattern spans lines",
            }
        ),
    )
    def test_indentation_is_rebuilt_from_nothing(self, name):
        source = _ALREADY_FORMATTED[name]
        flattened = "\n".join(line.strip() for line in source.split("\n"))
        assert format_source(flattened) == source

    def test_a_comment_before_an_unspaced_variant_settles_in_one_run(self):
        source = "type S =\n    // round\n    |Circle(r: Int)\n    // flat\n    |Sq\n"
        assert format_source(source) == (
            "type S =\n    // round\n    | Circle(r: Int)\n    // flat\n    | Sq\n"
        )

    @pytest.mark.parametrize(
        ("source", "expected"),
        [
            # Moved with its first line.
            (
                "        /* a\n             b\n           c\n        */\n",
                "    /* a\n         b\n       c\n    */\n",
            ),
            # Moved only as far as its leftmost line allows.
            ("        /* a\n  b\n    c */\n", "    /* a\nb\n  c */\n"),
            ("\t\t/* a\n\t\t   b */\n", "    /* a\n       b */\n"),
            ("/* a\n     b\n*/\n", "    /* a\n         b\n    */\n"),
        ],
    )
    def test_a_block_comment_moves_as_a_whole(self, source, expected):
        head, tail = "func main() -> Unit\n", "    print(1)\nend func\n"
        formatted = format_source(head + source + tail)
        assert formatted == head + expected + tail
        assert format_source(formatted) == formatted

    def test_a_long_operator_chain_is_formatted(self):
        chain = " + ".join(["1"] * 800)
        source = f"func main() -> Unit\n    print( {chain})\nend func\n"
        assert format_source(source) == source.replace("( ", "(")
