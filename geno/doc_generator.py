"""
Geno Documentation Generator
=============================

Generates HTML documentation from Geno source files, extracting
function signatures, type definitions, examples, contracts,
impl blocks, and /// doc comments.
"""

import html as _html
import re
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Dict, List, Mapping, Sequence

from .ast_nodes import (
    SLICE_OPERATOR,
    ExampleClause,
    Expression,
    FunctionDef,
    FunctionType,
    ImplDef,
    Parameter,
    SimpleType,
    TraitDef,
    TraitMethodSig,
    TupleExpr,
    TypeAlias,
    TypeAnnotation,
    TypeDef,
    TypeVariant,
    slice_bounds,
)
from .lexer import Lexer
from .panic_outcome import quote_panic_message
from .parser import Parser
from .parser_base import code_on_one_line
from .tokens import SourceLocation, Token, TokenType

if TYPE_CHECKING:
    from .dependency_graph import DependencyGraph

# ---------------------------------------------------------------------------
# Type rendering
# ---------------------------------------------------------------------------


def _render_type(t: TypeAnnotation) -> str:
    """Render a type annotation as a human-readable string."""
    if isinstance(t, SimpleType):
        if t.type_params:
            params = ", ".join(_render_type(p) for p in t.type_params)
            if t.name == "Tuple":
                return f"({params})"  # written `(A, B)` in Geno
            return f"{t.name}[{params}]"
        return t.name
    if isinstance(t, FunctionType):
        params = ", ".join(_render_type(p) for p in t.param_types)
        ret = _render_type(t.return_type)
        base = f"({params}) -> {ret}"
        if t.effects:
            return f"{base} with {', '.join(sorted(t.effects))}"
        return base
    return str(t)


def _render_field(name: str, type_: TypeAnnotation, defaults: Mapping[str, str]) -> str:
    """Render a parameter or field as 'name: Type' or 'name: Type = default'."""
    base = f"{name}: {_render_type(type_)}"
    return f"{base} = {defaults[name]}" if name in defaults else base


def _render_type_params(
    names: Sequence[str], bounds: Mapping[str, Sequence[str]] | None = None
) -> str:
    """Render type parameters as '[T, U: Ord + Hash]', or '' for none."""
    if not names:
        return ""
    shown = [
        f"{name}: {' + '.join(bounds[name])}" if bounds and bounds.get(name) else name
        for name in names
    ]
    return f"[{', '.join(shown)}]"


# ---------------------------------------------------------------------------
# Doc comment extraction
# ---------------------------------------------------------------------------


_DOC_COMMENT_RE = re.compile(r"^(\s*)///\s?(.*)")


def _extract_doc_comments(source: str) -> Dict[int, str]:
    """Extract /// doc comments, keyed by the line number of the definition
    that immediately follows the comment block.

    Returns {line_number: doc_text} where line_number is 1-based.

    Blank lines between the doc-comment block and the following
    definition are tolerated — before #663 / F-0025 the code's own
    comment claimed it skipped them, but it actually attached the doc
    comment to whatever came immediately after, so a single blank
    separator orphaned the doc.
    """
    lines = source.split("\n")
    result: Dict[int, str] = {}
    i = 0
    while i < len(lines):
        # Collect consecutive /// lines
        doc_lines: List[str] = []
        while i < len(lines):
            m = _DOC_COMMENT_RE.match(lines[i])
            if m:
                doc_lines.append(m.group(2))
                i += 1
            else:
                break
        if doc_lines:
            # Skip any blank lines between the doc-comment block and
            # the next definition so a stray blank separator does not
            # orphan the documentation.  If the blank-skip lands on
            # another ``///`` block instead of a definition, the first
            # block has no owner — drop it rather than letting the
            # next iteration overwrite the intended attachment of the
            # second block.
            def_line = i
            while def_line < len(lines) and not lines[def_line].strip():
                def_line += 1
            if def_line < len(lines) and not _DOC_COMMENT_RE.match(lines[def_line]):
                result[def_line + 1] = "\n".join(doc_lines)
            # Resume scanning at the first blank-skipped line so the
            # next iteration can pick up a second ``///`` block (or a
            # normal definition) without re-reading the one we just
            # consumed.
            i = def_line
        else:
            i += 1
    return result


def _definition_doc_comments(source: str, tokens: Sequence[Token]) -> Dict[int, str]:
    """Doc comments keyed by the line of the ``func``, ``type``, ... they precede.

    Annotations and ordinary comments may stand between the two.
    """
    result: Dict[int, str] = {}
    index = 0
    for line, text in sorted(_extract_doc_comments(source).items()):
        while index < len(tokens) - 1 and tokens[index].location.line < line:
            index += 1
        result[tokens[index].location.line] = text
        after = index
        while tokens[after].type is TokenType.AT:
            after += 2  # `@` and the annotation's name
            depth = 0
            while after < len(tokens) - 1:
                if tokens[after].type is TokenType.LPAREN:
                    depth += 1
                elif tokens[after].type is TokenType.RPAREN:
                    depth -= 1
                elif depth == 0:
                    break
                after += 1
        if after < len(tokens):
            result[tokens[after].location.line] = text
    return result


# ---------------------------------------------------------------------------
# Expressions
# ---------------------------------------------------------------------------


class _SourceParser(Parser):
    """A parser that can say how each expression it parsed was written."""

    def __init__(self, tokens: List[Token], source: str) -> None:
        super().__init__(tokens, source)
        self._spans: dict[int, tuple[SourceLocation, SourceLocation]] = {}

    def _parse_expression(self) -> Expression:
        start = self._token_start(self._current())
        expr = super()._parse_expression()
        # Parentheses return the expression inside them, so the widest span,
        # recorded last, is the one kept.
        self._spans[id(expr)] = (start, self._token_start(self._current()))
        return expr

    def text_of(self, expr: Expression) -> str:
        """The source text of *expr*, on one line and without comments."""
        raw = self._source_between(*self._spans[id(expr)])
        return code_on_one_line(raw or "", _string_on_one_line)


def _string_on_one_line(literal: str) -> str:
    """A string literal, with the line breaks of a raw one written as escapes."""
    if literal.startswith('"""') and "\n" in literal:
        return quote_panic_message(literal[3:-3])
    return literal


def _render_expr(expr) -> str:
    """Best-effort rendering of an expression whose source text is not known."""
    from .ast_nodes import (
        BinaryOp,
        BooleanLiteral,
        ConstructorCall,
        FloatLiteral,
        FunctionCall,
        Identifier,
        IntegerLiteral,
        ListLiteral,
        MapLiteral,
        StringLiteral,
        UnaryOp,
    )

    def operand(node: Expression) -> str:
        text = _render_expr(node)
        nested = isinstance(node, BinaryOp) and node.operator != SLICE_OPERATOR
        return f"({text})" if nested else text

    if isinstance(expr, IntegerLiteral):
        return str(expr.value)
    if isinstance(expr, FloatLiteral):
        return str(expr.value)
    if isinstance(expr, StringLiteral):
        return quote_panic_message(expr.value)
    if isinstance(expr, BooleanLiteral):
        return "true" if expr.value else "false"
    if isinstance(expr, Identifier):
        return expr.name
    if isinstance(expr, ListLiteral):
        elems = ", ".join(_render_expr(e) for e in expr.elements)
        return f"[{elems}]"
    if isinstance(expr, TupleExpr):
        elems = ", ".join(_render_expr(e) for e in expr.elements)
        return f"({elems})"
    if isinstance(expr, MapLiteral):
        entries = ", ".join(
            f"{_render_expr(e.key)}: {_render_expr(e.value)}" for e in expr.entries
        )
        return "{" + entries + "}"
    if isinstance(expr, ConstructorCall):
        if expr.arguments:
            names = expr.argument_names or [None] * len(expr.arguments)
            args = ", ".join(
                f"{name}: {_render_expr(a)}" if name else _render_expr(a)
                for name, a in zip(names, expr.arguments)
            )
            return f"{expr.constructor}({args})"
        return expr.constructor
    if isinstance(expr, FunctionCall):
        fn_name = _render_expr(expr.function)
        args = ", ".join(
            f"{a.name}: {_render_expr(a.value)}" if a.name else _render_expr(a.value)
            for a in expr.arguments
        )
        return f"{fn_name}({args})"
    if isinstance(expr, BinaryOp):
        if expr.operator == SLICE_OPERATOR:
            start, stop = (
                "" if bound is None else _render_expr(bound)
                for bound in slice_bounds(expr)
            )
            return f"{operand(expr.left)}[{start}:{stop}]"
        return f"{operand(expr.left)} {expr.operator} {operand(expr.right)}"
    if isinstance(expr, UnaryOp):
        space = " " if expr.operator.isalpha() else ""
        return f"{expr.operator}{space}{operand(expr.operand)}"
    return "..."


# ---------------------------------------------------------------------------
# Module documentation model
# ---------------------------------------------------------------------------


_ExprText = Callable[[Expression], str]


def _param_defaults(params: Sequence[Parameter], text_of: _ExprText) -> dict[str, str]:
    return {
        p.name: text_of(p.default_value) for p in params if p.default_value is not None
    }


class ExampleDoc:
    __slots__ = ("input", "output", "panic_message")

    def __init__(self, example: ExampleClause, text_of: _ExprText) -> None:
        inputs = example.input_expr
        if isinstance(inputs, TupleExpr) and inputs.location == example.location:
            # Several inputs, or none, which the parser wraps in a tuple.
            self.input = f"({', '.join(text_of(e) for e in inputs.elements)})"
        else:
            self.input = text_of(inputs)
        # None for a panics example (proposal 0017): `1, 0 panics "division"`.
        self.output = (
            None if example.output_expr is None else text_of(example.output_expr)
        )
        self.panic_message = example.panic_message


class FuncDoc:
    __slots__ = (
        "anchor",
        "defaults",
        "doc_comment",
        "effects",
        "ensures",
        "examples",
        "exported",
        "inferred_effects",
        "is_async",
        "is_extern",
        "name",
        "params",
        "requires",
        "return_type",
        "type_param_bounds",
        "type_params",
    )

    def __init__(
        self,
        fdef: FunctionDef,
        text_of: _ExprText,
        doc: str | None = None,
        inferred_effects: frozenset[str] | None = None,
    ):
        self.name = fdef.name
        self.anchor = f"fn-{fdef.name}"
        self.type_params = list(fdef.type_params)
        self.type_param_bounds = fdef.type_param_bounds
        self.params = fdef.params
        self.defaults = _param_defaults(fdef.params, text_of)
        self.return_type = fdef.return_type
        self.effects = fdef.effects
        # The effects the checker settled on, for a function that declares
        # none (proposal 0019, Unresolved Question 4); None when unknown.
        self.inferred_effects = inferred_effects
        self.examples = [ExampleDoc(ex, text_of) for ex in fdef.specs.examples]
        self.requires = [text_of(clause.condition) for clause in fdef.specs.requires]
        self.ensures = [text_of(clause.condition) for clause in fdef.specs.ensures]
        self.doc_comment = doc
        self.is_async = fdef.is_async
        self.is_extern = fdef.is_extern
        self.exported = fdef.exported


class VariantDoc:
    __slots__ = ("defaults", "doc_comment", "fields", "name")

    def __init__(
        self, variant: TypeVariant, text_of: _ExprText, doc: str | None
    ) -> None:
        self.name = variant.name
        self.fields = variant.fields
        self.defaults = {
            name: text_of(default) for name, default in variant.field_defaults.items()
        }
        self.doc_comment = doc

    @property
    def signature(self) -> str:
        if not self.fields:
            return self.name
        fields = (_render_field(name, t, self.defaults) for name, t in self.fields)
        return f"{self.name}({', '.join(fields)})"


class TypeDoc:
    __slots__ = ("anchor", "doc_comment", "exported", "name", "type_params", "variants")

    def __init__(self, tdef: TypeDef, variants: list[VariantDoc], doc: str | None):
        self.name = tdef.name
        self.anchor = f"type-{tdef.name}"
        self.type_params = tdef.type_params
        self.variants = variants
        self.doc_comment = doc
        self.exported = tdef.exported


class TypeAliasDoc:
    __slots__ = (
        "anchor",
        "doc_comment",
        "exported",
        "name",
        "target_type",
        "type_params",
    )

    def __init__(self, alias: TypeAlias, doc: str | None = None):
        self.name = alias.name
        self.anchor = f"alias-{alias.name}"
        self.type_params = alias.type_params
        self.target_type = alias.target_type
        self.doc_comment = doc
        self.exported = alias.exported


class TraitMethodDoc:
    __slots__ = ("defaults", "doc_comment", "name", "params", "return_type")

    def __init__(self, method: TraitMethodSig, text_of: _ExprText, doc: str | None):
        self.name = method.name
        self.params = method.params
        self.defaults = _param_defaults(method.params, text_of)
        self.return_type = method.return_type
        self.doc_comment = doc


class TraitDoc:
    __slots__ = ("anchor", "doc_comment", "methods", "name")

    def __init__(self, trait: TraitDef, methods: list[TraitMethodDoc], doc: str | None):
        self.name = trait.name
        self.anchor = f"trait-{trait.name}"
        self.methods = methods
        self.doc_comment = doc


class ImplDoc:
    __slots__ = ("anchor", "doc_comment", "methods", "target_type", "trait_name")

    def __init__(self, idef: ImplDef, methods: list[FuncDoc], doc: str | None):
        self.trait_name = idef.trait_name
        self.target_type = idef.target_type
        self.anchor = f"impl-{idef.trait_name}-{idef.target_type}"
        self.methods = methods
        self.doc_comment = doc


class ModuleDoc:
    __slots__ = (
        "anchor",
        "functions",
        "impls",
        "name",
        "path",
        "traits",
        "type_aliases",
        "types",
    )

    def __init__(self, name: str, path: str):
        self.name = name
        self.anchor = f"mod-{name}"
        self.path = path
        self.functions: List[FuncDoc] = []
        self.types: List[TypeDoc] = []
        self.type_aliases: List[TypeAliasDoc] = []
        self.traits: List[TraitDoc] = []
        self.impls: List[ImplDoc] = []


# ---------------------------------------------------------------------------
# Parse a file into a ModuleDoc
# ---------------------------------------------------------------------------


def resolve_doc_modules(path: str) -> list[ModuleDoc]:
    """Resolve the modules that should be included in generated docs."""
    from .project_resolution import resolve_project_context

    resolved = resolve_project_context(path)
    inferred = _inferred_effects(resolved.dependency_graph)
    modules = []
    for rf in resolved.project.files:
        source = resolved.dependency_graph.original_sources[rf.graph_key]
        modules.append(
            parse_module(source, str(rf.path), inferred.get(rf.graph_key, {}))
        )
    return modules


def _inferred_effects(
    dependency_graph: "DependencyGraph",
) -> dict[str, dict[tuple[str, int], frozenset[str]]]:
    """Per module, the inferred effects of each function that declares none.

    Keyed by the function's name and line, as hover reads them (proposal
    0019, Unresolved Question 4). Empty when the project does not check:
    documentation is still generated, from the signatures as written.
    """
    from .typechecker import TypeChecker
    from .typechecker import TypeError as GenoTypeError
    from .types import FuncType

    checker = TypeChecker()
    try:
        checker.check_project_graph(dependency_graph, retain_module_checkers=True)
    except (GenoTypeError, RecursionError):
        # `geno doc` documents programs that do not check, or that nest too
        # deeply for the checker, from their signatures alone.
        return {}
    inferred: dict[str, dict[tuple[str, int], frozenset[str]]] = {}
    for module_name, module_checker in checker.module_checkers.items():
        if not module_checker.effects_settled:
            continue
        functions: dict[tuple[str, int], frozenset[str]] = {}
        for defn in dependency_graph.parsed[module_name].definitions:
            if not isinstance(defn, FunctionDef) or defn.effects:
                continue
            function_type = module_checker.global_env.lookup(defn.name)
            if isinstance(function_type, FuncType):
                functions[(defn.name, defn.location.line)] = function_type.effects
        inferred[module_name] = functions
    return inferred


def document_inline_source(source: str, filename: str) -> ModuleDoc:
    """Infer effects in an isolated module. The filename is only a display label."""
    from .dependency_graph import DependencyGraph, DependencyGraphError
    from .project_graph import ProjectGraph, ResolvedFile

    main = ResolvedFile("Main", Path("Main.geno"))
    project = ProjectGraph(root=None, entrypoint="Main", files=[main], dependencies={})
    try:
        graph = DependencyGraph.resolve(project, source_overrides={main.path: source})
    except DependencyGraphError:
        # Even with circular imports we can document the declarations.
        return parse_module(source, filename)
    return parse_module(source, filename, _inferred_effects(graph).get("Main"))


def parse_module(
    source: str,
    filename: str,
    inferred_effects: Mapping[tuple[str, int], frozenset[str]] | None = None,
) -> ModuleDoc:
    """Parse a Geno source file and extract documentation.

    *inferred_effects* maps a top-level function's name and line to the
    effects the checker inferred for it. A function that declares no effects
    and has an entry is documented with them; the signature still shows only
    what it declares.
    """
    lexer = Lexer(source, filename)
    tokens = lexer.tokenize()
    parser = _SourceParser(tokens, source)
    program = parser.parse_program()
    text_of = parser.text_of
    doc_comments = _definition_doc_comments(source, tokens)

    mod_name = Path(filename).stem
    mod = ModuleDoc(mod_name, filename)

    for defn in program.definitions:
        line = defn.location.line if hasattr(defn, "location") else 0
        doc = doc_comments.get(line)

        if isinstance(defn, FunctionDef):
            if defn.name != "main":
                inferred = (
                    inferred_effects.get((defn.name, line))
                    if inferred_effects is not None and not defn.effects
                    else None
                )
                mod.functions.append(FuncDoc(defn, text_of, doc, inferred))
        elif isinstance(defn, TypeDef):
            # On the type's own line, a comment above it documents the type.
            variants = [
                VariantDoc(
                    v,
                    text_of,
                    doc_comments.get(v.location.line)
                    if v.location.line != line
                    else None,
                )
                for v in defn.variants
            ]
            mod.types.append(TypeDoc(defn, variants, doc))
        elif isinstance(defn, TypeAlias):
            mod.type_aliases.append(TypeAliasDoc(defn, doc))
        elif isinstance(defn, TraitDef):
            signatures = [
                TraitMethodDoc(m, text_of, doc_comments.get(m.location.line))
                for m in defn.methods
            ]
            mod.traits.append(TraitDoc(defn, signatures, doc))
        elif isinstance(defn, ImplDef):
            methods = [
                FuncDoc(m, text_of, doc_comments.get(m.location.line))
                for m in defn.methods
            ]
            mod.impls.append(ImplDoc(defn, methods, doc))

    return mod


# ---------------------------------------------------------------------------
# HTML generation
# ---------------------------------------------------------------------------

_CSS = """\
:root { --bg: #1a1a2e; --fg: #e0e0e0; --accent: #0f3460;
        --link: #53a8b6; --code-bg: #16213e; --border: #333; }
* { margin: 0; padding: 0; box-sizing: border-box; }
body { font-family: 'Segoe UI', system-ui, sans-serif; background: var(--bg);
       color: var(--fg); line-height: 1.6; display: flex; min-height: 100vh; }
nav { width: 260px; background: var(--accent); padding: 1.5rem 1rem;
      position: fixed; top: 0; left: 0; bottom: 0; overflow-y: auto; }
nav h2 { color: #fff; margin-bottom: 1rem; font-size: 1.1rem; }
nav a { display: block; color: var(--link); text-decoration: none;
        padding: 0.2rem 0.4rem; border-radius: 4px; font-size: 0.9rem; }
nav a:hover { background: rgba(255,255,255,0.1); }
nav .section-label { color: #aaa; font-size: 0.75rem; text-transform: uppercase;
                     letter-spacing: 0.05em; margin-top: 0.8rem; margin-bottom: 0.2rem; }
main { margin-left: 260px; padding: 2rem 3rem; max-width: 900px; flex: 1; }
h1 { font-size: 1.8rem; margin-bottom: 1.5rem; border-bottom: 1px solid var(--border);
     padding-bottom: 0.5rem; }
h2 { font-size: 1.3rem; margin-top: 2rem; margin-bottom: 0.8rem;
     color: var(--link); }
h3 { font-size: 1.05rem; margin-top: 1.2rem; margin-bottom: 0.4rem; }
.doc-comment { color: #aaa; margin-bottom: 0.5rem; font-style: italic; }
.signature { background: var(--code-bg); padding: 0.6rem 1rem; border-radius: 6px;
             font-family: 'JetBrains Mono', 'Fira Code', monospace; font-size: 0.9rem;
             overflow-x: auto; margin-bottom: 0.5rem; border: 1px solid var(--border); }
.inferred-effects { color: #aaa; font-size: 0.85rem; margin: -0.3rem 0 0.5rem; }
.keyword { color: #c792ea; }
.type-name { color: #82aaff; }
.param-name { color: #f78c6c; }
.example { background: var(--code-bg); padding: 0.4rem 0.8rem; border-radius: 4px;
           font-family: monospace; font-size: 0.85rem; margin: 0.2rem 0;
           border-left: 3px solid var(--link); }
.contract { font-family: monospace; font-size: 0.85rem; color: #c3e88d; margin: 0.2rem 0; }
.variant { font-family: monospace; font-size: 0.9rem; margin: 0.2rem 0 0.2rem 1rem; }
.badge { display: inline-block; font-size: 0.7rem; padding: 0.1rem 0.4rem;
         border-radius: 3px; margin-left: 0.5rem; vertical-align: middle; }
.badge-async { background: #c792ea33; color: #c792ea; }
.badge-export { background: #c3e88d33; color: #c3e88d; }
.impl-block { border: 1px solid var(--border); border-radius: 6px;
              padding: 1rem; margin: 0.5rem 0; background: rgba(255,255,255,0.02); }
.module-link { font-weight: bold; }
"""


def _esc(text: str) -> str:
    return _html.escape(text)


def _doc_comment_html(text: str | None) -> list[str]:
    return [f'<p class="doc-comment">{_esc(text)}</p>'] if text else []


def _params_html(params: Sequence[Parameter], defaults: Mapping[str, str]) -> str:
    """Render a parameter list with syntax highlighting."""
    return ", ".join(
        f'<span class="param-name">{_esc(p.name)}</span>: '
        f'<span class="type-name">{_esc(_render_type(p.param_type))}</span>'
        + (f" = {_esc(defaults[p.name])}" if p.name in defaults else "")
        for p in params
    )


def _render_signature_html(func: FuncDoc) -> str:
    """Render a function signature with syntax highlighting."""
    kw = '<span class="keyword">'
    tn = '<span class="type-name">'
    end = "</span>"

    if func.is_async and func.is_extern:
        prefix = f"{kw}async extern func{end}"
    elif func.is_async:
        prefix = f"{kw}async func{end}"
    elif func.is_extern:
        prefix = f"{kw}extern func{end}"
    else:
        prefix = f"{kw}func{end}"
    params_str = _params_html(func.params, func.defaults)
    ret = f"{tn}{_esc(_render_type(func.return_type))}{end}"
    effects = ""
    if func.effects:
        effects = f" {kw}with{end} {_esc(', '.join(sorted(func.effects)))}"
    type_params = _esc(_render_type_params(func.type_params, func.type_param_bounds))
    if type_params:
        type_params = f"{tn}{type_params}{end}"
    return f"{prefix} {_esc(func.name)}{type_params}({params_str}) -> {ret}{effects}"


def _render_func_html(func: FuncDoc) -> str:
    """Render a complete function documentation block."""
    parts = [f'<div class="func-doc" id="{_esc(func.anchor)}">']

    # Header
    badges = ""
    if func.is_async:
        badges += '<span class="badge badge-async">async</span>'
    if func.exported:
        badges += '<span class="badge badge-export">export</span>'
    parts.append(f"<h3>{_esc(func.name)}{badges}</h3>")

    # Doc comment
    parts += _doc_comment_html(func.doc_comment)

    # Signature
    parts.append(f'<div class="signature">{_render_signature_html(func)}</div>')
    if func.inferred_effects is not None:
        if func.inferred_effects:
            inferred = _esc(", ".join(sorted(func.inferred_effects)))
            parts.append(
                f'<p class="inferred-effects">Inferred <code>with {inferred}</code></p>'
            )
        else:
            parts.append('<p class="inferred-effects">Inferred pure</p>')

    # Examples
    if func.examples:
        parts.append("<h4>Examples</h4>")
        for ex in func.examples:
            inp = _esc(ex.input)
            if ex.output is None:
                expectation = "panics"
                if ex.panic_message is not None:
                    expectation += f" {quote_panic_message(ex.panic_message)}"
                parts.append(f'<div class="example">{inp} {_esc(expectation)}</div>')
                continue
            parts.append(f'<div class="example">{inp} &rarr; {_esc(ex.output)}</div>')

    # Contracts
    if func.requires:
        parts.append("<h4>Requires</h4>")
        for condition in func.requires:
            parts.append(f'<div class="contract">requires {_esc(condition)}</div>')
    if func.ensures:
        parts.append("<h4>Ensures</h4>")
        for condition in func.ensures:
            parts.append(f'<div class="contract">ensures {_esc(condition)}</div>')

    parts.append("</div>")
    return "\n".join(parts)


def _render_type_html(tdef: TypeDoc) -> str:
    """Render a type definition documentation block."""
    parts = [f'<div class="type-doc" id="{_esc(tdef.anchor)}">']

    badges = ""
    if tdef.exported:
        badges += '<span class="badge badge-export">export</span>'

    tp = ""
    if tdef.type_params:
        tp = f"[{', '.join(tdef.type_params)}]"
    parts.append(f"<h3>{_esc(tdef.name)}{_esc(tp)}{badges}</h3>")

    parts += _doc_comment_html(tdef.doc_comment)

    for v in tdef.variants:
        parts.append(f'<div class="variant">| {_esc(v.signature)}</div>')
        parts += _doc_comment_html(v.doc_comment)

    parts.append("</div>")
    return "\n".join(parts)


def _render_type_alias_html(alias: TypeAliasDoc) -> str:
    """Render a type alias documentation block."""
    parts = [f'<div class="type-doc" id="{_esc(alias.anchor)}">']

    badges = ""
    if alias.exported:
        badges += '<span class="badge badge-export">export</span>'

    tp = ""
    if alias.type_params:
        tp = f"[{', '.join(alias.type_params)}]"
    parts.append(f"<h3>{_esc(alias.name)}{_esc(tp)}{badges}</h3>")

    parts += _doc_comment_html(alias.doc_comment)

    parts.append(
        f'<div class="signature"><span class="keyword">type</span> '
        f'<span class="type-name">{_esc(alias.name)}{_esc(tp)}</span> = '
        f'<span class="type-name">{_esc(_render_type(alias.target_type))}</span></div>'
    )

    parts.append("</div>")
    return "\n".join(parts)


def _render_trait_method_signature_html(method: TraitMethodDoc) -> str:
    """Render a trait method signature with syntax highlighting."""
    kw = '<span class="keyword">'
    tn = '<span class="type-name">'
    end = "</span>"

    params_str = _params_html(method.params, method.defaults)
    ret = f"{tn}{_esc(_render_type(method.return_type))}{end}"
    return f"{kw}func{end} {_esc(method.name)}({params_str}) -> {ret}"


def _render_trait_html(trait: TraitDoc) -> str:
    """Render a trait documentation block."""
    parts = [f'<div class="trait-doc" id="{_esc(trait.anchor)}">']
    parts.append(f"<h3>{_esc(trait.name)}</h3>")

    parts += _doc_comment_html(trait.doc_comment)

    for method in trait.methods:
        parts.append(
            f'<div class="signature">{_render_trait_method_signature_html(method)}</div>'
        )
        parts += _doc_comment_html(method.doc_comment)

    parts.append("</div>")
    return "\n".join(parts)


def _render_impl_html(idef: ImplDoc) -> str:
    """Render an impl block."""
    parts = [f'<div class="impl-block" id="{_esc(idef.anchor)}">']
    parts.append(f"<h3>impl {_esc(idef.trait_name)} for {_esc(idef.target_type)}</h3>")

    parts += _doc_comment_html(idef.doc_comment)

    for method in idef.methods:
        parts.append(_render_func_html(method))

    parts.append("</div>")
    return "\n".join(parts)


def _render_module_html(mod: ModuleDoc) -> str:
    """Render a single module's documentation."""
    parts = [f"<h1>{_esc(mod.name)}</h1>"]
    parts.append(f'<p class="doc-comment">Source: {_esc(mod.path)}</p>')

    if mod.types:
        parts.append("<h2>Types</h2>")
        for tdef in mod.types:
            parts.append(_render_type_html(tdef))

    if mod.type_aliases:
        parts.append("<h2>Type Aliases</h2>")
        for alias in mod.type_aliases:
            parts.append(_render_type_alias_html(alias))

    if mod.traits:
        parts.append("<h2>Traits</h2>")
        for trait in mod.traits:
            parts.append(_render_trait_html(trait))

    if mod.functions:
        parts.append("<h2>Functions</h2>")
        for func in mod.functions:
            parts.append(_render_func_html(func))

    if mod.impls:
        parts.append("<h2>Implementations</h2>")
        for idef in mod.impls:
            parts.append(_render_impl_html(idef))

    return "\n".join(parts)


def _assign_anchors(modules: Sequence[ModuleDoc]) -> None:
    """Give every entry an HTML id of its own.

    An id is the entry's name, such as ``fn-area``. A name the page already
    has gets its module (``fn-Shapes-area``), then a number.
    """
    taken: set[str] = set()

    def claim(kind: str, name: str, module: str) -> str:
        anchor = f"{kind}-{name}"
        if anchor in taken:
            anchor = qualified = f"{kind}-{module}-{name}"
            number = 2
            while anchor in taken:
                anchor = f"{qualified}-{number}"
                number += 1
        taken.add(anchor)
        return anchor

    for mod in modules:
        mod.anchor = claim("mod", mod.name, Path(mod.path).parent.name)
        for tdef in mod.types:
            tdef.anchor = claim("type", tdef.name, mod.name)
        for alias in mod.type_aliases:
            alias.anchor = claim("alias", alias.name, mod.name)
        for trait in mod.traits:
            trait.anchor = claim("trait", trait.name, mod.name)
        for func in mod.functions:
            func.anchor = claim("fn", func.name, mod.name)
        for idef in mod.impls:
            owner = f"{idef.trait_name}-{idef.target_type}"
            idef.anchor = claim("impl", owner, mod.name)
            for method in idef.methods:
                method.anchor = claim("method", f"{owner}-{method.name}", mod.name)


def generate_html(modules: List[ModuleDoc], title: str = "Geno Documentation") -> str:
    """Generate a complete HTML documentation page for multiple modules."""
    _assign_anchors(modules)
    # Navigation
    nav_parts = [f"<h2>{_esc(title)}</h2>"]
    for mod in modules:
        nav_parts.append(
            f'<a class="module-link" href="#{_esc(mod.anchor)}">{_esc(mod.name)}</a>'
        )
        if mod.types:
            nav_parts.append('<div class="section-label">Types</div>')
            for type_doc in mod.types:
                nav_parts.append(
                    f'<a href="#{_esc(type_doc.anchor)}">{_esc(type_doc.name)}</a>'
                )
        if mod.type_aliases:
            nav_parts.append('<div class="section-label">Type Aliases</div>')
            for alias in mod.type_aliases:
                nav_parts.append(
                    f'<a href="#{_esc(alias.anchor)}">{_esc(alias.name)}</a>'
                )
        if mod.traits:
            nav_parts.append('<div class="section-label">Traits</div>')
            for trait in mod.traits:
                nav_parts.append(
                    f'<a href="#{_esc(trait.anchor)}">{_esc(trait.name)}</a>'
                )
        if mod.functions:
            nav_parts.append('<div class="section-label">Functions</div>')
            for func in mod.functions:
                nav_parts.append(
                    f'<a href="#{_esc(func.anchor)}">{_esc(func.name)}</a>'
                )
        if mod.impls:
            nav_parts.append('<div class="section-label">Impl</div>')
            for impl in mod.impls:
                nav_parts.append(
                    f'<a href="#{_esc(impl.anchor)}">'
                    f"{_esc(impl.trait_name)} for {_esc(impl.target_type)}</a>"
                )

    nav_html = "\n".join(nav_parts)

    # Main content
    main_parts = []
    for mod in modules:
        main_parts.append(f'<section id="{_esc(mod.anchor)}">')
        main_parts.append(_render_module_html(mod))
        main_parts.append("</section>")
    main_html = "\n".join(main_parts)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(title)}</title>
<style>{_CSS}</style>
</head>
<body>
<nav>{nav_html}</nav>
<main>{main_html}</main>
</body>
</html>"""
