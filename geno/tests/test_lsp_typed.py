"""Editor features that read the checked program (milestone M9).

Types of locals the checker inferred, method calls resolved to the function
they call, completion of a receiver's methods, and diagnostics' fixes as
code actions.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import geno

types = pytest.importorskip("lsprotocol.types")
workspace = pytest.importorskip("pygls.workspace")

from pygls.exceptions import JsonRpcException  # noqa: E402

from geno import lsp_server  # noqa: E402
from geno.lsp_server import create_server  # noqa: E402

SOURCE = """type Shape = Circle(radius: Float) | Square(side: Float)

trait Describe
    func describe(self: Self) -> String
end trait

impl Describe for Shape
    func describe(self: Shape) -> String
        example Circle(1.0) -> "circle"
        return match self with
            | Circle(_) -> "circle"
            | Square(_) -> "square"
        end match
    end func
end impl

func largest[T: Ord](xs: List[T], fallback: T) -> T
    example ([3, 1], 0) -> 3
    var best = fallback
    for x in xs do
        if x > best then
            best = x
        end if
    end for
    return best
end func

func main() -> Unit
    let xs = [3, 1, 2]
    let doubled = xs.map(fn(x) -> x * 2)
    let top = largest(doubled, 0)
    let pair = (top, "label")
    let first = pair.0
    let ages = {"ada": 36}
    let shape = Circle(2.0)
    print(shape.describe())
    print(ages.contains_key("ada"))
    print(first + 1)
end func
"""

URI = "untitled:Typed.geno"


class _Editor:
    def __init__(self, source: str, uri: str = URI) -> None:
        self.uri = uri
        self.server = create_server(diag_debounce_sec=0)
        self.server.lsp._workspace = workspace.Workspace(
            None, sync_kind=types.TextDocumentSyncKind.Full
        )
        self.published: dict[str, list] = {}
        self.server.publish_diagnostics = lambda uri, ds: self.published.__setitem__(
            uri, list(ds)
        )
        self.source = source
        self.open(self.uri, source)

    def _handler(self, method: str):
        return self.server.lsp._get_handler(method)

    def open(self, uri: str, source: str) -> None:
        self._handler(types.TEXT_DOCUMENT_DID_OPEN)(
            types.DidOpenTextDocumentParams(
                text_document=types.TextDocumentItem(
                    uri=uri, language_id="geno", version=1, text=source
                )
            )
        )

    def close(self, uri: str) -> None:
        self._handler(types.TEXT_DOCUMENT_DID_CLOSE)(
            types.DidCloseTextDocumentParams(
                text_document=types.TextDocumentIdentifier(uri=uri)
            )
        )

    def write(self, path: Path, source: str) -> None:
        """Change a file on disk and report it, as an editor's watcher does."""
        path.write_text(source, encoding="utf-8")
        self._handler(types.WORKSPACE_DID_CHANGE_WATCHED_FILES)(
            types.DidChangeWatchedFilesParams(
                changes=[
                    types.FileEvent(
                        uri=path.as_uri(), type=types.FileChangeType.Changed
                    )
                ]
            )
        )

    def problems(self) -> dict[str, list[tuple[int, str]]]:
        """Each file's published problems: 0-based line and message."""
        return {
            uri.rsplit("/", 1)[-1]: [(d.range.start.line, d.message) for d in found]
            for uri, found in self.published.items()
            if found
        }

    def edit(self, source: str) -> None:
        self.source = source
        self._handler(types.TEXT_DOCUMENT_DID_CHANGE)(
            types.DidChangeTextDocumentParams(
                text_document=types.VersionedTextDocumentIdentifier(
                    uri=self.uri, version=2
                ),
                content_changes=[
                    types.TextDocumentContentChangeEvent_Type2(text=source)
                ],
            )
        )

    def position(self, needle: str, offset: int = 0):
        for line, text in enumerate(self.source.split("\n")):
            column = text.find(needle)
            if column >= 0:
                return types.Position(line=line, character=column + offset)
        raise AssertionError(needle)

    @property
    def document(self):
        return types.TextDocumentIdentifier(uri=self.uri)

    def hover(self, needle: str, offset: int = 0) -> str | None:
        result = self._handler(types.TEXT_DOCUMENT_HOVER)(
            types.HoverParams(
                text_document=self.document, position=self.position(needle, offset)
            )
        )
        return None if result is None else result.contents.value

    def definition(self, needle: str, offset: int = 0):
        return self._handler(types.TEXT_DOCUMENT_DEFINITION)(
            types.DefinitionParams(
                text_document=self.document, position=self.position(needle, offset)
            )
        )

    def completion(self, needle: str, offset: int = 0) -> dict:
        result = self._handler(types.TEXT_DOCUMENT_COMPLETION)(
            types.CompletionParams(
                text_document=self.document, position=self.position(needle, offset)
            )
        )
        return {item.label: item for item in result.items}

    def quick_fixes(self, uri: str | None = None) -> dict:
        """The published diagnostics' quick fixes for ``uri``, by title."""
        uri = uri or self.uri
        everything = types.Range(
            start=types.Position(line=0, character=0),
            end=types.Position(line=999, character=0),
        )
        actions = self._handler(types.TEXT_DOCUMENT_CODE_ACTION)(
            types.CodeActionParams(
                text_document=types.TextDocumentIdentifier(uri=uri),
                range=everything,
                context=types.CodeActionContext(diagnostics=self.published[uri]),
            )
        )
        return {action.title: action for action in actions}

    def signature(self, needle: str, offset: int = 0):
        return self._handler(types.TEXT_DOCUMENT_SIGNATURE_HELP)(
            types.SignatureHelpParams(
                text_document=self.document, position=self.position(needle, offset)
            )
        )


def _apply(source: str, edits: list) -> str:
    """``source`` after an editor applies ``edits``."""
    lines = source.split("\n")

    def offset(position) -> int:
        # A client clamps a position past the end of the document.
        if position.line >= len(lines):
            return len(source)
        before = sum(len(line) + 1 for line in lines[: position.line])
        return before + min(position.character, len(lines[position.line]))

    for edit in sorted(edits, key=lambda e: offset(e.range.start), reverse=True):
        start, end = offset(edit.range.start), offset(edit.range.end)
        source = source[:start] + edit.new_text + source[end:]
    return source


@pytest.fixture(scope="module")
def editor() -> _Editor:
    return _Editor(SOURCE)


@pytest.mark.parametrize(
    ("needle", "offset", "label", "kind"),
    [
        ("let doubled", 5, "doubled: List[Int]", "(variable)"),
        ("fn(x) -> x * 2", 3, "x: Int", "(variable)"),
        ("x * 2", 0, "x: Int", "(variable)"),
        ("for x in", 4, "x: T", "(variable)"),
        ("fallback: T", 0, "fallback: T", "(parameter)"),
        ("let first", 5, "first: Int", "(variable)"),
        ("pair.0", 5, "0: Int", "(field)"),
        ("let ages", 5, "ages: Map[String, Int]", "(variable)"),
        ("first + 1", 0, "first: Int", "(variable)"),
    ],
)
def test_hover_shows_the_checked_type(editor, needle, offset, label, kind) -> None:
    contents = editor.hover(needle, offset)
    assert contents is not None
    assert f"```\n{label}\n```" in contents
    assert kind in contents


def test_hover_on_a_method_names_the_function_it_calls(editor) -> None:
    contents = editor.hover("contains_key", 2)
    assert "contains_key(K) -> Bool" in contents
    assert "method, calls `map_contains_key`" in contents
    assert "map((T) -> U) -> List[Int]" in editor.hover(".map(", 2)


def test_hover_on_a_function_keeps_its_signature(editor) -> None:
    assert "largest[T: Ord](xs: List[T], fallback: T) -> T" in editor.hover(
        "largest(doubled", 2
    )


def test_hover_survives_an_import_that_does_not_resolve(tmp_path) -> None:
    path = tmp_path / "Loose.geno"
    path.write_text("import Missing\n\n" + SOURCE)
    editor = _Editor(path.read_text(), path.as_uri())
    assert "doubled: List[Int]" in (editor.hover("doubled") or "")


def test_definition_of_a_local_is_its_binding(editor) -> None:
    location = editor.definition("x * 2")
    binding = editor.position("fn(x)", 3)
    assert (location.range.start.line, location.range.start.character) == (
        binding.line,
        binding.character,
    )


def test_definition_and_hover_follow_block_scope() -> None:
    """A binding in a closed block does not shadow the outer one after it."""
    scoped = _Editor(
        "func main() -> Unit\n"
        "    let x = 1\n"
        "    if true then\n"
        '        let x = "inner"\n'
        "        print(x)\n"
        "    end if\n"
        "    print(x)\n"
        "end func\n"
    )
    for line, binding_line, label in [(6, 1, "x: Int"), (4, 3, "x: String")]:
        position = types.Position(
            line=line, character=scoped.source.split("\n")[line].index("(x") + 1
        )
        location = scoped._handler(types.TEXT_DOCUMENT_DEFINITION)(
            types.DefinitionParams(text_document=scoped.document, position=position)
        )
        assert location.range.start.line == binding_line
        hover = scoped._handler(types.TEXT_DOCUMENT_HOVER)(
            types.HoverParams(text_document=scoped.document, position=position)
        )
        assert f"```\n{label}\n```" in hover.contents.value
        assert scoped.source.split("\n")[binding_line].strip() in hover.contents.value


def test_definition_of_a_trait_method_is_the_receivers_impl(editor) -> None:
    location = editor.definition("shape.describe", 7)
    impl_method = editor.position("func describe(self: Shape)", 5)
    assert (location.range.start.line, location.range.start.character) == (
        impl_method.line,
        impl_method.character,
    )


def test_signature_help_inside_a_method_call_leaves_out_the_receiver(editor) -> None:
    help_ = editor.signature('contains_key("', 13)
    assert [s.label for s in help_.signatures] == ["contains_key(key: K) -> Bool"]


def test_completion_after_a_dot_offers_the_receivers_methods() -> None:
    editor = _Editor(SOURCE)
    editor.edit(
        SOURCE.replace("    print(first + 1)\n", "    print(first + 1)\n    xs.\n")
    )
    items = editor.completion("    xs.", 7)
    assert {"map", "filter", "length", "sort"} <= items.keys()
    assert "func" not in items  # not the keyword list
    assert items["map"].kind == types.CompletionItemKind.Method
    assert items["map"].detail.startswith("map((T) -> U) -> List[U]")
    assert "(list_map)" in items["map"].detail
    assert "abs" not in items  # numeric builtins take only Int and Float


def test_completion_lists_a_records_fields_and_trait_methods() -> None:
    source = SOURCE.replace(
        "type Shape = Circle(radius: Float) | Square(side: Float)",
        "type Shape = Circle(radius: Float)",
    ).replace('            | Square(_) -> "square"\n', "")
    editor = _Editor(source)
    editor.edit(
        source.replace("    print(first + 1)\n", "    print(first + 1)\n    shape.\n")
    )
    items = editor.completion("    shape.", 10)
    assert items["radius"].kind == types.CompletionItemKind.Field
    assert items["describe"].kind == types.CompletionItemKind.Method


def test_a_fix_becomes_a_quick_fix_over_the_misspelled_name() -> None:
    source = "func main() -> Unit\n    print([1].lenght())\nend func\n"
    editor = _Editor(source)
    diagnostic = editor.published[URI][0]
    assert (diagnostic.range.start.character, diagnostic.range.end.character) == (
        14,
        20,
    )
    actions = editor._handler(types.TEXT_DOCUMENT_CODE_ACTION)(
        types.CodeActionParams(
            text_document=editor.document,
            range=diagnostic.range,
            context=types.CodeActionContext(diagnostics=[diagnostic]),
        )
    )
    fix = next(action for action in actions if action.title.startswith("Change"))
    assert fix.is_preferred
    [edit] = fix.edit.changes[URI]
    assert edit.new_text == "length"
    assert (edit.range.start.character, edit.range.end.character) == (14, 20)


_PANICS = (
    "func safe_div(a: Int, b: Int) -> Int\n"
    "    example 6, 3 -> 2\n"
    "    {example}\n"
    "    return a / b\n"
    "end func\n\n"
    "func usage() -> String\n"
    "    example () panics\n"
    '    panic("not implemented")\n'
    "end func\n\n"
    "func main() -> Unit\n"
    "    print(safe_div(6, 3))\n"
    "end func\n"
)


def test_panics_examples_publish_no_diagnostics() -> None:
    """Panic examples (0.7 draft, proposal 0017) are a valid program."""
    editor = _Editor(_PANICS.format(example='example 1, 0 panics "division"'))
    assert editor.published[URI] == []


def test_an_expected_panic_gets_a_quick_fix_to_the_panics_form() -> None:
    source = _PANICS.format(example='example 1, 0 -> panic("division")')
    editor = _Editor(source)
    [diagnostic] = editor.published[URI]
    assert diagnostic.code == "E330"
    # The range is the text the fix replaces: ` -> panic("division")`, the
    # whole expected value, so parentheses around it go too.
    start, end = diagnostic.range.start, diagnostic.range.end
    assert (start.line, start.character, end.line, end.character) == (2, 16, 2, 37)
    actions = editor._handler(types.TEXT_DOCUMENT_CODE_ACTION)(
        types.CodeActionParams(
            text_document=editor.document,
            range=diagnostic.range,
            context=types.CodeActionContext(diagnostics=[diagnostic]),
        )
    )
    fix = next(action for action in actions if action.title.startswith("Write"))
    assert fix.title == "Write 'panics \"division\"'"
    assert fix.is_preferred
    lines = source.split("\n")
    for edit in sorted(
        fix.edit.changes[URI],
        key=lambda e: (e.range.start.line, e.range.start.character),
        reverse=True,
    ):
        assert edit.range.start.line == edit.range.end.line == 2
        text = lines[2]
        lines[2] = (
            text[: edit.range.start.character]
            + edit.new_text
            + text[edit.range.end.character :]
        )
    assert lines[2] == '    example 1, 0 panics "division"'
    editor.edit("\n".join(lines))
    assert editor.published[URI] == []


def test_a_local_may_be_renamed_to_or_from_a_builtins_name(tmp_path) -> None:
    """A local shadows a builtin only in its scope (proposals 0011, 0012)."""
    source = (
        "func main() -> Unit\n"
        "    let total = [1, 2].sum()\n"
        "    let count = total + 1\n"
        "    print(count)\n"
        "end func\n"
    )
    path = tmp_path / "Main.geno"
    path.write_text(source, encoding="utf-8")
    editor = _Editor(source, path.as_uri())
    rename = editor._handler(types.TEXT_DOCUMENT_RENAME)

    def rename_at(needle: str, new_name: str):
        return rename(
            types.RenameParams(
                text_document=editor.document,
                position=editor.position(needle),
                new_name=new_name,
            )
        )

    to_builtin = rename_at("total =", "sum")
    assert to_builtin is not None
    assert {edit.new_text for edit in to_builtin.changes[editor.uri]} == {"sum"}
    from_builtin = rename_at("count =", "tally")
    assert from_builtin is not None
    assert len(from_builtin.changes[editor.uri]) == 2


def test_a_top_level_function_keeps_off_builtin_names(tmp_path) -> None:
    """Renaming one to `count` would capture every call of the builtin."""
    source = (
        "func helper(n: Int) -> Int\n    example 1 -> 1\n    return n\nend func\n\n"
        "func main() -> Unit\n    print(helper(1))\nend func\n"
    )
    path = tmp_path / "Main.geno"
    path.write_text(source, encoding="utf-8")
    editor = _Editor(source, path.as_uri())
    with pytest.raises(JsonRpcException, match="'count' is a builtin"):
        editor._handler(types.TEXT_DOCUMENT_RENAME)(
            types.RenameParams(
                text_document=editor.document,
                position=editor.position("helper(n"),
                new_name="count",
            )
        )


@pytest.mark.parametrize(
    "first_line",
    [
        "// a\x0bb",
        "// a\x0cb",
        "// a\x1cb\x1d\x1e",
        "// a\x85b",
        "// a\u2028b",
        'let t = "a\u2029b"',
    ],
)
def test_only_a_newline_ends_a_line(tmp_path, first_line) -> None:
    """``str.splitlines`` breaks at characters that end no line in an editor."""
    source = (
        f"{first_line}\n"
        "func double(total: Int) -> Int\n"
        "    example 1 -> 2\n"
        "    return total + total\n"
        "end func\n"
        "\n"
        "func main() -> Unit\n"
        "    let count = double(2)\n"
        "    print(count)\n"
        "end func\n"
    )
    editor = _Editor(source, (tmp_path / "Main.geno").as_uri())
    assert editor.published[editor.uri] == []
    assert "count: Int" in editor.hover("count)")
    assert "double(total: Int) -> Int" in editor.hover("double(2")
    assert editor.definition("double(2").range.start == editor.position("double(total")
    assert editor.signature("(2", 1).signatures[0].label == "double(total: Int) -> Int"

    def found(method, params, uri=editor.uri) -> list:
        result = editor._handler(method)(params)
        ranges = [getattr(item, "location", item).range for item in result]
        return [(r.start.line, r.start.character, r.end.character) for r in ranges]

    where = {"text_document": editor.document}
    count = {**where, "position": editor.position("count)")}
    highlights = types.DocumentHighlightParams(**count)
    uses = [(7, 8, 13), (8, 10, 15)]
    assert sorted(found(types.TEXT_DOCUMENT_DOCUMENT_HIGHLIGHT, highlights)) == uses
    references = types.ReferenceParams(
        **count, context=types.ReferenceContext(include_declaration=True)
    )
    assert sorted(found(types.TEXT_DOCUMENT_REFERENCES, references)) == uses
    symbols = [(1, 5, 11), (6, 5, 9)]
    document_symbols = types.DocumentSymbolParams(**where)
    assert found(types.TEXT_DOCUMENT_DOCUMENT_SYMBOL, document_symbols) == symbols
    workspace_symbols = types.WorkspaceSymbolParams(query="")
    assert found(types.WORKSPACE_SYMBOL, workspace_symbols) == symbols
    renamed = editor._handler(types.TEXT_DOCUMENT_RENAME)(
        types.RenameParams(**count, new_name="n")
    )
    assert _apply(source, renamed.changes[editor.uri]) == source.replace("count", "n")


_SIGNATURES = """func lookup(m: Map[String, Int], key: String) -> Result[Int, String]
    return Err("x")
end func

func apply2(f: (Int, Int) -> Int, n: Int) -> (Int, String)
    return (f(n, n), "")
end func

func dflt(a: String = ")", b: Int = 2) -> Int
    return b
end func

export func spread[T: Ord + Hash](
    xs: List[
        T
    ], // the values
    f: (T) -> Unit with io,
) -> List[T] with io
    return xs
end func

func main() -> Unit
    print(lookup({"a": 1}, "a"))
    print(apply2(fn(a: Int, b: Int) -> a, 1))
    print(dflt())
    print(spread([1], fn(x) -> print(x)))
end func
"""


@pytest.mark.parametrize(
    ("needle", "label", "parameters"),
    [
        (
            "lookup({",
            "lookup(m: Map[String, Int], key: String) -> Result[Int, String]",
            ["m: Map[String, Int]", "key: String"],
        ),
        (
            "apply2(fn",
            "apply2(f: (Int, Int) -> Int, n: Int) -> (Int, String)",
            ["f: (Int, Int) -> Int", "n: Int"],
        ),
        (
            "dflt()",
            'dflt(a: String = ")", b: Int = 2) -> Int',
            ['a: String = ")"', "b: Int = 2"],
        ),
        (
            "spread([1]",
            "spread[T: Ord + Hash](xs: List[T], f: (T) -> Unit with io) "
            "-> List[T] with io",
            ["xs: List[T]", "f: (T) -> Unit with io"],
        ),
    ],
)
def test_signatures_are_shown_as_written(needle, label, parameters) -> None:
    editor = _Editor(_SIGNATURES)
    assert f"```\n{label}\n```" in editor.hover(needle)
    [signature] = editor.signature(needle, needle.index("(") + 1).signatures
    assert signature.label == label
    assert [parameter.label for parameter in signature.parameters] == parameters


@pytest.mark.parametrize(
    ("call", "expected"),
    [
        ('lookup({"a": 1, "b": 2}, |', ("lookup", 1)),
        ('lookup({"a": 1, |', ("lookup", 0)),
        ('lookup(\n        {"a": 1},\n        "|', ("lookup", 1)),
        ('lookup({}, // m, then key (a\n        |"a")', ("lookup", 1)),
        ('lookup({}, "a,|', ("lookup", 1)),
        ('print(f"{lookup(m, "a|', ("lookup", 1)),
        ('lookup({}, "a") + (1, |', None),
        (
            "apply2(fn(a, b) do\n        let c = [a, b]\n        c.sum()\n    end fn, |",
            ("apply2", 1),
        ),
        ("apply2(fn(a, b) do\n        return |", None),
        ("apply2(if x then (1, 2) else dflt(1, 2) end if, |", ("apply2", 1)),
        ("dflt(1\n    let y = |", None),
        ("if dflt(1, 2) == 2 then\n        |", None),
    ],
)
def test_signature_help_finds_the_call_around_the_cursor(call, expected) -> None:
    source = _SIGNATURES.replace("print(dflt())", call)
    lines = source.split("|")[0].split("\n")
    editor = _Editor(source.replace("|", "", 1))
    editor.position = lambda *_: types.Position(  # type: ignore[method-assign]
        line=len(lines) - 1, character=len(lines[-1])
    )
    help_ = editor.signature("")
    found = help_ and (
        help_.signatures[0].label.split("(")[0],
        help_.active_parameter,
    )
    assert found == expected


@pytest.mark.parametrize(
    ("source", "title"),
    [
        ("func f(x: Int) -> Int\n    return x", "end func"),
        ("func f(x: Int) -> Int\n    return x // note\n\n", "end func"),
        (
            "func f(x: Int) -> Int\n    if x > 1 then return 1 end if\n    return x\n",
            "end func",
        ),
        (
            "func f(x: Int) -> Int\n    if x > 1 then\n        return 1\n"
            "    else if x > 2 then\n        return 2\n    end if\n    return x\n",
            "end func",
        ),
        (
            "func f(xs: List[Int]) -> List[Int]\n"
            "    return [x * 2 for x in xs if x > 1]\n",
            "end func",
        ),
        ("trait T\n    func a(self: Self) -> Int\n", "end trait"),
        (
            "func f(x: Int) -> Int\n    return match x with\n        | _ -> 1\n",
            "end match",
        ),
        (
            "func f(xs: List[Int]) -> List[Int]\n    return xs.map(fn(x) do\n"
            "        return x\n",
            "end fn)",
        ),
        ('test "t"\n    assert true\n', "end test"),
    ],
)
def test_add_missing_end_closes_the_open_block(source, title) -> None:
    editor = _Editor(source)
    while f"Add missing '{title}'" in (fixes := editor.quick_fixes()):
        edits = fixes[f"Add missing '{title}'"].edit.changes[URI]
        source = _apply(source, edits)
        assert source.rstrip().split("\n")[-1].strip() == title
        editor.edit(source)
        title = "end func"  # an inner block's function is still open
    assert geno.check(source, example_policy="off").ok


_AREA = (
    "export func area(x: Int) -> Int\n    example 2 -> 4\n    return x * x\nend func\n"
)
_BAD_AREA = _AREA.replace("return x * x", 'return "a".upper()')
_UNPARSED_AREA = _AREA.replace("return x * x", "let = 1")
_USES_AREA = (
    "import Util\n\nfunc main() -> Unit\n"
    "    let b = Util.area(1)\n    print(b)\nend func\n"
)
_MANIFEST = 'name = "demo"\nentrypoint = "Main"\n'


def _project(root: Path, manifest: str | None, **files: str) -> dict[str, Path]:
    if manifest is not None:
        (root / "geno.toml").write_text(manifest, encoding="utf-8")
    paths = {name: root / f"{name}.geno" for name in files}
    for name, path in paths.items():
        path.write_text(files[name], encoding="utf-8")
    return paths


@pytest.mark.parametrize("manifest", [None, _MANIFEST])
@pytest.mark.parametrize(
    ("util", "line", "message"),
    [
        (_BAD_AREA, 2, "Type String has no method 'upper'"),
        (_UNPARSED_AREA, 2, "Expected identifier, got '='"),
    ],
)
def test_a_problem_in_an_import_is_shown_in_that_file(
    tmp_path, manifest, util, line, message
) -> None:
    paths = _project(tmp_path, manifest, Main=_USES_AREA, Util=util)
    main, other = paths["Main"].as_uri(), paths["Util"].as_uri()
    editor = _Editor(_USES_AREA, main)

    def only_in_util() -> bool:
        problems = editor.problems()
        [(found_line, found)] = problems.pop("Util.geno")
        return problems == {} and found_line == line and found.startswith(message)

    assert only_in_util()
    # Opening, then closing, the import does not move or lose the problem.
    editor.open(other, util)
    assert only_in_util()
    editor.close(other)
    assert only_in_util()
    # It goes once the import is fixed, though the import is not open.
    editor.write(paths["Util"], _AREA)
    assert editor.problems() == {}


@pytest.mark.parametrize("manifest", [None, _MANIFEST])
def test_problems_found_from_a_document_go_when_it_closes(tmp_path, manifest) -> None:
    paths = _project(tmp_path, manifest, Main=_USES_AREA, Util=_BAD_AREA)
    editor = _Editor(_USES_AREA, paths["Main"].as_uri())
    assert list(editor.problems()) == ["Util.geno"]
    editor.close(editor.uri)
    assert editor.problems() == {}


def test_problems_go_when_the_import_that_showed_them_goes(tmp_path) -> None:
    paths = _project(tmp_path, None, Main=_USES_AREA, Util=_BAD_AREA)
    editor = _Editor(_USES_AREA, paths["Main"].as_uri())
    assert list(editor.problems()) == ["Util.geno"]
    editor.edit("func main() -> Unit\n    print(1)\nend func\n")
    assert editor.problems() == {}


@pytest.mark.parametrize("util", [_BAD_AREA, _UNPARSED_AREA])
def test_a_problem_stays_while_an_open_document_imports_its_file(
    tmp_path, util
) -> None:
    paths = _project(tmp_path, None, Main=_USES_AREA, Other=_USES_AREA, Util=util)
    main, editor = paths["Main"].as_uri(), _Editor(_USES_AREA, paths["Main"].as_uri())
    editor.uri = paths["Other"].as_uri()
    editor.open(editor.uri, _USES_AREA)
    shown = editor.problems()
    assert list(shown) == ["Util.geno"]
    editor.edit("func main() -> Unit\n    print(1)\nend func\n")
    assert editor.problems() == shown
    editor.close(main)
    assert editor.problems() == {}


def test_a_file_that_does_not_parse_hides_no_other_problems(tmp_path) -> None:
    """Each open document is still checked with the modules it imports."""
    bad = "func {0}() -> Int\n    example () -> 1\n    return missing_{0}\nend func\n"
    files = {name: bad.format(name) for name in ("one", "two")}
    broken = "func broken( -> Int\n"
    paths = _project(
        tmp_path, _MANIFEST, Main=_USES_AREA, Util=_AREA, broken=broken, **files
    )
    editor = _Editor(_USES_AREA, paths["Main"].as_uri())
    assert list(editor.problems()) == ["broken.geno"]
    for name, source in files.items():
        editor.open(paths[name].as_uri(), source)
    problems = editor.problems()
    assert sorted(problems) == ["broken.geno", "one.geno", "two.geno"]
    for name in files:
        [(line, message)] = problems[f"{name}.geno"]
        assert (line, f"missing_{name}" in message) == (2, True)


def test_types_follow_an_imported_module(tmp_path) -> None:
    paths = _project(tmp_path, _MANIFEST, Main=_USES_AREA, Util=_AREA)
    util = paths["Util"].as_uri()
    editor = _Editor(_USES_AREA, paths["Main"].as_uri())

    def returning(type_: str, value: str) -> str:
        return (
            f"export func area(x: Int) -> {type_}\n    example 2 -> {value}\n"
            f"    return {value}\nend func\n"
        )

    assert "b: Int" in editor.hover("b = ")
    editor.write(paths["Util"], returning("String", '"4"'))
    assert "b: String" in editor.hover("b = ")
    # An unsaved buffer counts for more than the file on disk,
    editor.open(util, returning("Float", "4.0"))
    assert "b: Float" in editor.hover("b = ")
    # unless it does not parse,
    editor.close(util)
    editor.open(util, "export func area(\n")
    assert "b: String" in editor.hover("b = ")
    # and closing it brings back the file.
    editor.close(util)
    assert "b: String" in editor.hover("b = ")


_CHAINS = """type B = MkB(v: Int)

type A = MkA(v: B)

func fields(a: A) -> Int
    example MkA(MkB(1)) -> 1
    return a.v.v
end func

func methods(rows: List[List[Int]]) -> List[Int]
    example [[1]] -> [1]
    return rows.map(fn(row) -> row.map(fn(x) -> to_string(x))).map(fn(s) -> length(s))
end func

func split(xs: List[Int]) -> List[Int]
    example [1] -> [3]
    return xs
        .map(fn(x) -> x + 1)
        .map(fn(x) -> x + 1)
end func
"""


@pytest.mark.parametrize(
    ("needle", "offset", "expected"),
    [
        ("a.v.v\n", 2, "v: B"),
        ("a.v.v\n", 4, "v: Int"),
        ("rows.map", 5, "-> List[List[String]]"),
        ("row.map", 4, "-> List[String]"),
        (").map(fn(s)", 2, "-> List[Int]"),
    ],
)
def test_hover_on_each_member_of_a_chain(needle, offset, expected) -> None:
    editor = _Editor(_CHAINS)
    assert editor.published[URI] == []
    if needle.endswith("\n"):
        needle, offset = "return " + needle.rstrip(), offset + len("return ")
    assert expected in editor.hover(needle, offset)


def test_highlights_in_an_untitled_document() -> None:
    source = (
        "/* a\n   a */\nfunc f(a: Int) -> Int\n    example 1 -> 1\n"
        '    print("a") // a\n    return a\nend func\n'
    )
    editor = _Editor(source, "untitled:x")
    highlights = editor._handler(types.TEXT_DOCUMENT_DOCUMENT_HIGHLIGHT)(
        types.DocumentHighlightParams(
            text_document=editor.document, position=editor.position("a: Int")
        )
    )
    found = [(h.range.start.line, h.range.start.character) for h in highlights]
    assert found == [(2, 7), (5, 11)]


@pytest.mark.parametrize("use", ["area(1)", "MkPt(1)", "area"])
def test_import_quick_fix_for_every_kind_of_name(tmp_path, use) -> None:
    util = _AREA + "export type Pt = MkPt(a: Int)\n"
    main = f"func main() -> Unit\n    let b = {use}\nend func\n"
    paths = _project(tmp_path, _MANIFEST, Main=main, Util=util)
    editor = _Editor(main, paths["Main"].as_uri())
    assert "Add 'import Util'" in editor.quick_fixes()


def test_missing_arm_quick_fix() -> None:
    source = (
        "type Light = Red | Green\nfunc f(l: Light) -> Int\n    example Red -> 1\n"
        "    return match l with\n        | Red -> 1\n    end match\nend func\n"
    )
    action = _Editor(source).quick_fixes()["Add '| Green -> ...'"]
    assert not action.is_preferred  # its body is for the author to write
    (edits,) = action.edit.changes.values()
    assert _apply(source, edits) == source.replace(
        "-> 1\n    end", '-> 1\n        | Green -> panic("todo")\n    end'
    )


_MEMBERS = """\
type Point = Point(east: Int)

func moved(point: Point) -> Point
    return point with (east: point.east + 1)
end func

func main() -> Unit
    print(moved(Point(1)).east)
end func
"""


@pytest.mark.parametrize(
    ("needle", "uses"),
    [
        # A type and its constructor of the same name are renamed together.
        ("Point =", [(0, 5), (0, 13), (2, 18), (2, 28), (7, 16)]),
        ("east:", [(0, 19), (3, 23), (3, 35), (7, 26)]),
    ],
)
def test_highlights_show_every_use_in_the_document(tmp_path, needle, uses) -> None:
    editor = _Editor(_MEMBERS, (tmp_path / "Main.geno").as_uri())
    highlights = editor._handler(types.TEXT_DOCUMENT_DOCUMENT_HIGHLIGHT)(
        types.DocumentHighlightParams(
            text_document=editor.document, position=editor.position(needle)
        )
    )
    found = [(h.range.start.line, h.range.start.character) for h in highlights]
    assert sorted(found) == uses


def test_definition_in_a_project_opened_through_a_link(tmp_path) -> None:
    root = tmp_path / "real"
    root.mkdir()
    _project(root, _MANIFEST, Main=_USES_AREA, Util=_AREA)
    link = tmp_path / "link"
    link.symlink_to(root, target_is_directory=True)
    editor = _Editor(_USES_AREA, (link / "Main.geno").as_uri())
    found = editor.definition("b = ")
    start = found.range.start
    assert (found.uri, start.line, start.character) == (editor.uri, 3, 8)


def test_definition_checks_types_only_for_a_member(tmp_path, monkeypatch) -> None:
    """Checking the whole project makes the request slow in a large one."""
    editor = _Editor(_MEMBERS, (tmp_path / "Main.geno").as_uri())
    checked = []
    load = lsp_server._load_project_symbols
    monkeypatch.setattr(
        lsp_server,
        "_load_project_symbols",
        lambda *args: checked.append(args) or load(*args),
    )

    def target(needle: str, offset: int = 0) -> tuple[int, int] | None:
        found = editor.definition(needle, offset)
        return found and (found.range.start.line, found.range.start.character)

    assert target("moved(Point(1))") == (2, 5)
    assert target("point with") == (2, 11)
    assert target("Point(1)") == (0, 13)
    assert target("print(") is None
    assert checked == []
    assert target("point.east", 6) == (0, 19)
    assert len(checked) == 1


def test_completion_lists_the_fields_of_a_type_only_an_import_uses(tmp_path) -> None:
    main = "import Util\n\nfunc main() -> Unit\n    let p = mk()\n    print(p.x)\nend func\n"
    paths = _project(
        tmp_path,
        _MANIFEST,
        Core="export type Pt = Pt(x: Int)\n",
        Util="import Core\n\nexport func mk() -> Pt\n"
        "    example () -> Pt(1)\n    return Pt(1)\nend func\n",
        Main=main,
    )
    editor = _Editor(main, paths["Main"].as_uri())
    assert "x" in editor.completion("p.x", 2)
