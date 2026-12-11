"""
Tests for ``geno.doc_generator``.

Focuses on the doc-comment-extraction helper that associates consecutive
``///`` comment blocks with the definition that follows them.  Adds a
regression for #663 / F-0025: the pre-fix code attached the comment
block to the very next line, so a single blank separator between the
comment block and the definition orphaned the documentation.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

from geno.doc_generator import _extract_doc_comments, generate_html, parse_module


class TestExtractDocComments:
    def test_single_comment_attaches_to_next_line(self):
        source = "/// Doubles its input.\nfunc double(x: Int) -> Int\n    return x * 2\nend func\n"
        docs = _extract_doc_comments(source)
        # ``func double`` is the 2nd line (1-based)
        assert docs.get(2) == "Doubles its input."

    def test_multi_line_comment_block(self):
        source = (
            "/// First line.\n"
            "/// Second line.\n"
            "func foo() -> Int\n"
            "    return 0\n"
            "end func\n"
        )
        docs = _extract_doc_comments(source)
        assert docs.get(3) == "First line.\nSecond line."

    def test_blank_line_between_comment_and_definition_is_skipped(self):
        """F-0025 regression: the code comment claimed blank lines were
        skipped, but the code attached the doc to whatever was on the
        very next line.  After the fix the comment jumps past blanks
        to the following definition."""
        source = (
            "/// Documented helper.\n\nfunc helper() -> Int\n    return 1\nend func\n"
        )
        docs = _extract_doc_comments(source)
        # ``func helper`` is now line 3 (1-based) with the blank at line 2
        assert docs.get(3) == "Documented helper."
        # And we must not have spuriously attached to the blank line
        assert 2 not in docs

    def test_multiple_blank_lines_between_comment_and_definition(self):
        source = (
            "/// Distant doc.\n\n\n\nfunc distant() -> Int\n    return 0\nend func\n"
        )
        docs = _extract_doc_comments(source)
        # ``func distant`` is line 5
        assert docs.get(5) == "Distant doc."

    def test_trailing_comment_block_with_no_following_definition(self):
        """A comment block at EOF with no definition must not crash and
        must not be recorded as attached to any line."""
        source = "/// Orphaned comment.\n"
        docs = _extract_doc_comments(source)
        assert docs == {}

    def test_non_doc_comment_lines_are_ignored(self):
        """Plain ``//`` comments are not doc comments."""
        source = "// not a doc comment\nfunc foo() -> Int\n    return 0\nend func\n"
        docs = _extract_doc_comments(source)
        assert docs == {}

    def test_adjacent_comment_blocks_separated_only_by_blank(self):
        """Two ``///`` blocks separated only by a blank line (no
        definition between them) must not silently drop the second
        block.  The first block has no owner — the helper drops it;
        the second block attaches to the following definition.

        Earlier iterations of the F-0025 fix overwrote the second
        block's mapping by having the first block's blank-skip chase
        past the second block and claim the same definition line.
        """
        source = (
            "/// First block.\n"
            "\n"
            "/// Second block.\n"
            "func foo() -> Int\n"
            "    return 0\n"
            "end func\n"
        )
        docs = _extract_doc_comments(source)
        # Second block attaches to func foo (line 4)
        assert docs.get(4) == "Second block."
        # First block has no owner — it must not squat on line 4
        assert docs.get(4) != "First block."

    def test_two_separate_comment_blocks_do_not_merge(self):
        source = (
            "/// First function doc.\n"
            "func first() -> Int\n"
            "    return 1\n"
            "end func\n"
            "\n"
            "/// Second function doc.\n"
            "func second() -> Int\n"
            "    return 2\n"
            "end func\n"
        )
        docs = _extract_doc_comments(source)
        assert docs.get(2) == "First function doc."
        assert docs.get(7) == "Second function doc."


class TestModuleDocGeneration:
    def test_function_signatures_include_effects(self):
        source = """
/// Calls an effectful callback and prints.
func call_and_print(cb: () -> String with io) -> Unit with io
    print(cb())
    return ()
end func call_and_print
"""

        module = parse_module(source, "Main.geno")
        html = generate_html([module])

        assert len(module.functions) == 1
        assert module.functions[0].effects == ["io"]
        assert "func</span> call_and_print" in html
        assert "() -&gt; String with io" in html
        assert 'Unit</span> <span class="keyword">with</span> io' in html

    def test_signatures_show_declared_effects_not_inferred_ones(self):
        """Proposal 0019 changes which effects are inferred; docs show only
        what a signature declares, so masking changes no rendered page."""
        source = """
/// Declares the effect 0.6 required; it now infers pure.
func local_sum(n: Int) -> Int with mutation
    example 2 -> 3
    var y = n
    y = y + 1
    return y
end func

/// Infers `mutation`, declares nothing.
func bump(counter: Array[Int]) -> Int
    example array_new(1, 0) -> 1
    var alias = counter
    alias[0] = alias[0] + 1
    return alias[0]
end func

/// Infers pure, declares nothing.
func total(xs: List[Int]) -> Int
    example [1, 2] -> 3
    var sum = 0
    for x in xs do
        sum = sum + x
    end for
    return sum
end func
"""

        module = parse_module(source, "Main.geno")
        html = generate_html([module])

        assert [(f.name, f.effects) for f in module.functions] == [
            ("local_sum", ["mutation"]),
            ("bump", []),
            ("total", []),
        ]
        assert 'Int</span> <span class="keyword">with</span> mutation' in html
        assert html.count('<span class="keyword">with</span>') == 1

    def test_type_aliases_and_traits_are_documented(self):
        source = """
/// Alias docs
export type Label = String

/// Callback docs
type Callback = () -> String with io

/// Trait docs
trait Named
    func name(self: Self) -> String
end trait

/// Function docs
export func label(x: Label) -> Label
    example "hi" -> "hi"
    return x
end func label
"""

        module = parse_module(source, "Main.geno")
        html = generate_html([module])

        assert [alias.name for alias in module.type_aliases] == ["Label", "Callback"]
        assert [trait.name for trait in module.traits] == ["Named"]
        assert module.type_aliases[0].doc_comment == "Alias docs"
        assert module.type_aliases[0].exported is True
        assert module.type_aliases[1].doc_comment == "Callback docs"
        assert module.traits[0].doc_comment == "Trait docs"

        assert '<div class="section-label">Type Aliases</div>' in html
        assert 'href="#alias-Label"' in html
        assert "Alias docs" in html
        assert (
            '<span class="keyword">type</span> <span class="type-name">Label</span> = '
            in html
        )
        assert '<span class="type-name">String</span>' in html
        assert "() -&gt; String with io" in html
        assert '<div class="section-label">Traits</div>' in html
        assert 'href="#trait-Named"' in html
        assert "Trait docs" in html
        assert "func</span> name" in html


def test_signatures_render_tuple_types_as_written():
    from geno.doc_generator import _render_type
    from geno.parser import parse

    program = parse(
        "func swap[A, B](pair: (A, B)) -> (B, A)\n"
        '    example (1, "x") -> ("x", 1)\n'
        "    return (pair.1, pair.0)\n"
        "end func\n"
    )
    swap = program.definitions[0]
    assert _render_type(swap.params[0].param_type) == "(A, B)"
    assert _render_type(swap.return_type) == "(B, A)"


def test_panics_examples_are_rendered():
    """`example 1, 0 panics "division"` (proposal 0017), HTML-escaped."""
    source = """
/// Divides.
func safe_div(a: Int, b: Int) -> Int
    example 6, 3 -> 2
    example 1, 0 panics "division <by> zero"
    example 2, 0 panics
    return a / b
end func
"""

    module = parse_module(source, "Main.geno")
    html = generate_html([module])

    assert '<div class="example">(6, 3) &rarr; 2</div>' in html
    assert (
        '<div class="example">(1, 0) panics &quot;division &lt;by&gt; zero&quot;</div>'
        in html
    )
    assert '<div class="example">(2, 0) panics</div>' in html


# ---------------------------------------------------------------------------
# Inferred effects (proposal 0019, Unresolved Question 4; #247, item 2)
# ---------------------------------------------------------------------------

_INFERRED_SOURCE = """
/// Infers pure.
func total(xs: List[Int]) -> Int
    example [1, 2] -> 3
    var sum = 0
    for x in xs do
        sum = sum + x
    end for
    return sum
end func

/// Infers mutation.
func bump(counter: Array[Int]) -> Int
    example array_new(1, 0) -> 1
    var alias = counter
    alias[0] = alias[0] + 1
    return alias[0]
end func

/// Declares its effect.
func greet(name: String) -> Unit with io
    example "a" -> ()
    print(name)
end func
"""


def _block(html: str, name: str) -> str:
    start = html.index(f'id="fn-{name}"')
    end = html.find('<div class="func-doc"', start)
    return html[start : end if end != -1 else len(html)]


def test_parse_module_without_inferred_effects_renders_no_inferred_line():
    html = generate_html([parse_module(_INFERRED_SOURCE, "Main.geno")])
    assert 'inferred-effects">' not in html


def test_inferred_effects_are_shown_for_functions_that_declare_none():
    inferred = {
        ("total", 3): frozenset(),
        ("bump", 13): frozenset({"mutation"}),
        ("greet", 21): frozenset({"io"}),
    }
    module = parse_module(_INFERRED_SOURCE, "Main.geno", inferred)
    html = generate_html([module])

    assert [(f.name, f.inferred_effects) for f in module.functions] == [
        ("total", frozenset()),
        ("bump", frozenset({"mutation"})),
        ("greet", None),
    ]
    assert '<p class="inferred-effects">Inferred pure</p>' in _block(html, "total")
    assert (
        '<p class="inferred-effects">Inferred <code>with mutation</code></p>'
        in _block(html, "bump")
    )
    assert 'inferred-effects">' not in _block(html, "greet")
    # Signatures still show only what each function declares.
    assert html.count('<span class="keyword">with</span>') == 1


def test_geno_doc_reads_inferred_effects_from_the_checker(tmp_path):
    from geno.cli.docs import _resolve_doc_modules

    path = tmp_path / "Main.geno"
    path.write_text(_INFERRED_SOURCE)
    (module,) = _resolve_doc_modules(str(path))

    assert [(f.name, f.inferred_effects) for f in module.functions] == [
        ("total", frozenset()),
        ("bump", frozenset({"mutation"})),
        ("greet", None),
    ]


def test_geno_doc_reads_inferred_effects_per_module(tmp_path):
    from geno.cli.docs import _resolve_doc_modules

    (tmp_path / "Util.geno").write_text(
        """export func shout(s: String) -> Unit
    example "a" -> ()
    print(s)
end func
"""
    )
    (tmp_path / "Main.geno").write_text(
        """import Util

func twice(s: String) -> Unit
    example "a" -> ()
    Util.shout(s)
    Util.shout(s)
end func

func main() -> Unit with io
    twice("hi")
end func
"""
    )
    modules = _resolve_doc_modules(str(tmp_path / "Main.geno"))

    assert {
        (m.name, f.name, f.inferred_effects) for m in modules for f in m.functions
    } == {
        ("Util", "shout", frozenset({"io"})),
        ("Main", "twice", frozenset({"io"})),
    }


def test_geno_doc_documents_a_program_that_does_not_check(tmp_path):
    from geno.cli.docs import _resolve_doc_modules

    path = tmp_path / "Main.geno"
    path.write_text(_INFERRED_SOURCE.replace("return sum", 'return "sum"'))
    (module,) = _resolve_doc_modules(str(path))

    assert [f.name for f in module.functions] == ["total", "bump", "greet"]
    assert all(f.inferred_effects is None for f in module.functions)


def test_geno_doc_documents_a_program_too_deep_for_the_checker(tmp_path, monkeypatch):
    from geno.cli.docs import _resolve_doc_modules
    from geno.typechecker import TypeChecker

    def overflow(self, *args, **kwargs):
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(TypeChecker, "check_project_graph", overflow)
    path = tmp_path / "Main.geno"
    path.write_text(_INFERRED_SOURCE)
    (module,) = _resolve_doc_modules(str(path))

    assert [f.name for f in module.functions] == ["total", "bump", "greet"]
    assert all(f.inferred_effects is None for f in module.functions)
