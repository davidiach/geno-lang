"""Phase 4 (v0.7) everyday ergonomics & module polish tests.

Covers:
  4.1 Numeric literals (hex, binary, octal, digit separators, scientific notation)
  4.2 Record field shorthand (Config(host:, port:)) & irrefutable let/var destructuring
  4.3 Selective imports (import Mod (a, b as c)) & re-exports (export import ...)
  4.4 Configurable example policy ([checks] examples = "all"|"exported"|"off") & @no_example
"""

from __future__ import annotations

from pathlib import Path

import pytest

import geno
from geno.ast_nodes import ImportStatement
from geno.cli.check import check_file
from geno.dependency_graph import DependencyGraph
from geno.formatter import format_source
from geno.lexer import Lexer, LexerError
from geno.manifest import parse_manifest, save_manifest
from geno.mcp_server import GenoMcpServer, McpServerConfig
from geno.parser import ParseError, ParseErrors, parse
from geno.project_graph import ProjectGraph
from geno.symbol_table import SymbolTableBuilder
from geno.tests.test_backend_parity import (
    HAS_NODE,
    _compiled_js_output,
    _compiled_js_project_output,
    _compiled_python_output,
    _compiled_python_project_output,
    _interpreter_output,
    _interpreter_project_output,
)
from geno.tokens import TokenType
from geno.typechecker import TypeChecker
from geno.types import TypeError as GenoTypeError

needs_node = pytest.mark.skipif(not HAS_NODE, reason="Node.js not available")

BACKENDS = [
    _interpreter_output,
    _compiled_python_output,
    pytest.param(_compiled_js_output, marks=needs_node),
]

PROJECT_BACKENDS = [
    _interpreter_project_output,
    _compiled_python_project_output,
    pytest.param(_compiled_js_project_output, marks=needs_node),
]


def _write_project(tmp_path: Path, files: dict[str, str], toml: str) -> Path:
    (tmp_path / "geno.toml").write_text(toml, encoding="utf-8")
    for rel, content in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return tmp_path


# =============================================================================
# 4.1 Numeric Literals
# =============================================================================


class TestNumericLiterals:
    @pytest.mark.parametrize(
        ("source", "expected_type", "expected_value"),
        [
            ("1_000_000", TokenType.INTEGER, 1_000_000),
            ("0xff", TokenType.INTEGER, 255),
            ("0xFF_FF", TokenType.INTEGER, 65535),
            ("0X1a_2B", TokenType.INTEGER, 0x1A2B),
            ("0b1010", TokenType.INTEGER, 10),
            ("0b1010_0101", TokenType.INTEGER, 0b10100101),
            ("0B1111_0000", TokenType.INTEGER, 240),
            ("0o755", TokenType.INTEGER, 0o755),
            ("0O7_5_5", TokenType.INTEGER, 0o755),
            ("3.141_592", TokenType.FLOAT, 3.141592),
            ("1_000.25_5", TokenType.FLOAT, 1000.255),
            ("1e-6", TokenType.FLOAT, 1e-6),
            ("1.5e20", TokenType.FLOAT, 1.5e20),
            ("1E+10", TokenType.FLOAT, 1e10),
            ("1_000e-3", TokenType.FLOAT, 1.0),
            ("2.5E-2", TokenType.FLOAT, 0.025),
        ],
    )
    def test_lex_valid_numeric_literals(self, source, expected_type, expected_value):
        tokens = Lexer(source).tokenize()
        assert tokens[0].type is expected_type
        assert tokens[0].value == expected_value
        assert tokens[1].type is TokenType.EOF

    def test_hex_minus_not_scientific_exponent(self):
        tokens = Lexer("0x1e-2").tokenize()
        assert [t.type for t in tokens[:3]] == [
            TokenType.INTEGER,
            TokenType.MINUS,
            TokenType.INTEGER,
        ]
        assert tokens[0].value == 30
        assert tokens[2].value == 2

    def test_numeric_method_call_not_consumed_as_decimal(self):
        tokens = Lexer("1_000.to_string()").tokenize()
        assert tokens[0].type is TokenType.INTEGER
        assert tokens[0].value == 1000
        assert tokens[1].type is TokenType.DOT
        assert tokens[2].type is TokenType.IDENTIFIER
        assert tokens[2].value == "to_string"

    @pytest.mark.parametrize(
        "bad",
        [
            "0x",
            "0X",
            "0b",
            "0B",
            "0o",
            "0O",
            "0x_ff",
            "0xff_",
            "0x1__f",
            "0b_10",
            "0b10_",
            "0b102",
            "0o78",
            "0x1g",
            "1_",
            "1__0",
            "1_.5",
            "3.14_",
            "3.1__4",
            "1e",
            "1E",
            "1e+",
            "1e-",
            "1e_5",
            "1e5_",
            "1e1__0",
            "1_e5",
            "0.5_e2",
            "1e2e3",
            "123abc",
        ],
    )
    def test_lex_malformed_numeric_literals_rejected(self, bad):
        with pytest.raises(LexerError):
            Lexer(bad).tokenize()

    @pytest.mark.parametrize("run_backend", BACKENDS)
    def test_numeric_literals_backend_parity(self, run_backend):
        source = """
let mask = 0xFF_00
let eps = 1e-3

func main() -> Unit with io
    let big = 1_000_000
    let bits = 0b1010_0101
    let perm = 0o755
    let hex_sub = 0x1e-2
    let pi_approx = 3.141_592
    let scaled = 1_000e-3
    let huge = 1.5e4
    let matched = match bits with
        | 0xa5 -> "ok"
        | _ -> "bad"
    end match
    print(f"{mask}:{big}:{bits}:{perm}:{hex_sub}:{scaled}:{huge}:{matched}:{eps}:{pi_approx}")
end func
"""
        out = run_backend(source)
        assert out == "65280:1000000:165:493:28:1.0:15000.0:ok:0.001:3.141592\n"

    def test_formatter_preserves_numeric_literal_spelling(self):
        src = (
            "func main() -> Int\n"
            "    let a = 1_000_000\n"
            "    let b = 0xFF_FF\n"
            "    let c = 0b1010_0101\n"
            "    let d = 0o755\n"
            "    let e = 1e-6\n"
            "    let f = 3.141_592\n"
            "    return a + b + c + d\n"
            "end func\n"
        )
        assert format_source(src) == src


# =============================================================================
# 4.2 Record Field Shorthand & Irrefutable Record Destructuring
# =============================================================================


class TestRecordErgonomics:
    @pytest.mark.parametrize("run_backend", BACKENDS)
    def test_field_shorthand_calls_constructors_with_and_patterns(self, run_backend):
        source = """
type Config = Config(host: String = "127.0.0.1", port: Int = 8080, tls: Bool = false)

func connect(host: String, port: Int, tls: Bool) -> String
    example ("a", 80, false) -> "a:80:false"
    return f"{host}:{port}:{tls}"
end func

func main() -> Unit with io
    let host = "example.com"
    let port = 443
    let tls = true
    let c1 = Config(host:, port:)
    let c2 = c1 with (tls:, port: 8443)
    let Config(host: h, port: p, tls: t) = c2
    let Config(host:, ..) = c1
    let msg = connect(host:, port:, tls:)
    let m2 = match c2 with
        | Config(port:, ..) -> port
    end match
    print(f"{h}:{p}:{t}|{host}|{msg}|{m2}")
end func
"""
        assert (
            run_backend(source)
            == "example.com:8443:true|example.com|example.com:443:true|8443\n"
        )

    @pytest.mark.parametrize("run_backend", BACKENDS)
    def test_let_and_var_record_destructuring_nested_generic_and_value_copy(
        self, run_backend
    ):
        source = """
type Inner = Inner(a: Int, b: String)
type Outer = Outer(inner: Inner, pair: (Int, Int))
type Box[T] = Box(value: T)

func main() -> Unit with io
    let o = Outer(Inner(10, "hi"), (2, 3))
    let Outer(Inner(a, b), (x, y)) = o
    var Outer(mut_inner, _) = o
    mut_inner.a = 99
    let Box(v): Box[Int] = Box(42)

    // Same-scope rebinding via destructuring
    let Inner(n, _) = Inner(5, "x")
    let Inner(n, _) = Inner(n + 7, "y")

    // Closure inside loop capturing destructured binding
    var fns: Vec[() -> Int] = vec_new()
    for i in [1, 2, 3] do
        let Box(k) = Box(i * 10)
        vec_push(fns, fn() -> k)
    end for
    var sum = 0
    for f in vec_to_list(fns) do
        sum = sum + f()
    end for
    print(f"{a}:{b}:{x + y}:{o.inner.a}:{mut_inner.a}:{v}:{n}:{sum}")
end func
"""
        assert run_backend(source) == "10:hi:5:10:99:42:12:60\n"

    @pytest.mark.parametrize(
        ("source", "snippet"),
        [
            (
                "func main() -> Int\n"
                "    let Some(x) = Some(1)\n"
                "    return x\n"
                "end func\n",
                "multi-variant type 'Option'",
            ),
            (
                "type Shape = Circle(r: Int) | Empty\n"
                "func main() -> Int\n"
                "    let Circle(r) = Circle(3)\n"
                "    return r\n"
                "end func\n",
                "multi-variant type 'Shape'",
            ),
            (
                "type Box[T] = Box(value: T)\n"
                "func main() -> Int\n"
                "    let Box(Some(x)) = Box(Some(1))\n"
                "    return x\n"
                "end func\n",
                "multi-variant type 'Option'",
            ),
            (
                "type Box[T] = Box(value: T)\n"
                "func main() -> Int\n"
                "    let Box(1) = Box(1)\n"
                "    return 0\n"
                "end func\n",
                "Refutable pattern is not allowed",
            ),
            (
                "type Point = Point(x: Int, y: Int)\n"
                "func main() -> Int\n"
                "    let Point(x, x) = Point(1, 2)\n"
                "    return x\n"
                "end func\n",
                "Duplicate binding 'x'",
            ),
            (
                "type Point = Point(x: Int, y: Int)\n"
                "func main() -> Int\n"
                "    let Point(x, y) = Point(1, 2)\n"
                "    x = 5\n"
                "    return x + y\n"
                "end func\n",
                "Cannot assign to immutable variable: x",
            ),
            (
                "type Point = Point(x: Int, y: Int)\n"
                "func f(p: Point) -> Int\n"
                "    ensures result >= 0\n"
                "    example Point(1, 2) -> 1\n"
                "    let Point(result, _) = p\n"
                "    return result\n"
                "end func\n",
                "`result` is reserved",
            ),
        ],
    )
    def test_record_destructuring_rejections(self, source, snippet):
        res = geno.check(source)
        assert not res.ok
        assert any(snippet in d.message for d in res.diagnostics), res.diagnostics

    def test_formatter_preserves_shorthand_and_destructuring(self):
        messy = (
            "type Config = Config(host: String, port: Int)\n"
            "func main() -> Int\n"
            '    let host = "localhost"\n'
            "    let port = 8080\n"
            "    let c = Config(host:,port:)\n"
            "    let c2 = c with (port:,host:)\n"
            "    let Config(host:,..)=c2\n"
            "    return length(host)\n"
            "end func\n"
        )
        expected = (
            "type Config = Config(host: String, port: Int)\n"
            "func main() -> Int\n"
            '    let host = "localhost"\n'
            "    let port = 8080\n"
            "    let c = Config(host:, port:)\n"
            "    let c2 = c with (port:, host:)\n"
            "    let Config(host:, ..) = c2\n"
            "    return length(host)\n"
            "end func\n"
        )
        formatted = format_source(messy)
        assert formatted == expected
        assert format_source(formatted) == expected


# =============================================================================
# 4.3 Selective Imports & Re-exports
# =============================================================================


class TestSelectiveImportsAndReexports:
    @pytest.mark.parametrize("run_project", PROJECT_BACKENDS)
    def test_selective_imports_and_aliases_across_backends(self, run_project):
        modules = {
            "Alpha": (
                "export type Point = Point(x: Int = 1, y: Int = 2)\n"
                "export type Color = Red | Green\n"
                "export func compute(a: Int, b: Int, c: Int) -> Int\n"
                "    example (1, 2, 3) -> 6\n"
                "    return a + b + c\n"
                "end func\n"
                "export func twice[T: Num](x: T) -> T\n"
                "    example 3 -> 6\n"
                "    return x + x\n"
                "end func\n"
            ),
            "Beta": (
                "export func compute(a: Int, b: Int, c: Int) -> Int\n"
                "    example (1, 2, 3) -> 7\n"
                "    return a + b + c + 1\n"
                "end func\n"
            ),
        }
        main_source = (
            "import Alpha (Point as Pt, Red as Crimson, compute as calc_a, twice as dbl)\n"
            "import Beta (compute as calc_b)\n"
            "\n"
            "func main() -> Unit with io\n"
            "    let p: Pt = Pt(x: 10)\n"
            "    let Pt(px, py) = p\n"
            "    let c = match Crimson with\n"
            '        | Crimson -> "r"\n'
            '        | _ -> "o"\n'
            "    end match\n"
            "    let sa = calc_a(a: 1, b: 2, c: 3)\n"
            "    let sb = calc_b(a: 1, b: 2, c: 3)\n"
            "    let di = dbl(4)\n"
            "    let df = dbl(1.5)\n"
            '    print(f"{px}:{py}:{c}:{sa}:{sb}:{di}:{df}")\n'
            "end func\n"
        )
        assert run_project(main_source, modules) == "10:2:r:6:7:8:3.0\n"

    @pytest.mark.parametrize("run_project", PROJECT_BACKENDS)
    def test_chained_reexports_and_facade_module(self, run_project):
        modules = {
            "Core": (
                "export type Token = Token(kind: String, value: Int)\n"
                "export func parse_num(text: String, base: Int, offset: Int) -> Token\n"
                '    example ("a", 10, 1) -> Token("a", 11)\n'
                "    return Token(text, base + offset)\n"
                "end func\n"
                "export func scale[T: Num](x: T) -> T\n"
                "    example 2 -> 4\n"
                "    return x + x\n"
                "end func\n"
            ),
            "Mid": (
                "export import Core (Token, parse_num, scale)\n"
                "func private_mid() -> Int\n"
                "    example () -> 99\n"
                "    return 99\n"
                "end func\n"
            ),
            "Api": (
                "export import Mid (Token, parse_num as parse, scale as dbl)\n"
                "func secret() -> Int\n"
                "    example () -> 0\n"
                "    return 0\n"
                "end func\n"
            ),
        }
        main_source = (
            "import Api (Token, parse, dbl)\n"
            "import Api as A\n"
            "\n"
            "func main() -> Unit with io\n"
            '    let Token(k1, v1) = parse(text: "num", base: 10, offset: 5)\n'
            '    let Token(k2, v2) = A.parse(text: "hex", base: 16, offset: 4)\n'
            "    let f = dbl(2.5)\n"
            '    print(f"{k1}:{v1}|{k2}:{v2}|{f}")\n'
            "end func\n"
        )
        assert run_project(main_source, modules) == "num:15|hex:20|5.0\n"

    @pytest.mark.parametrize("run_project", PROJECT_BACKENDS)
    def test_whole_module_reexport(self, run_project):
        modules = {
            "Inner": (
                "export func greet(name: String) -> String\n"
                '    example "Geno" -> "hi Geno"\n'
                '    return f"hi {name}"\n'
                "end func\n"
            ),
            "Facade": "export import Inner\n",
        }
        main_source = (
            "import Facade\n"
            "func main() -> Unit with io\n"
            '    print(greet("world"))\n'
            "end func\n"
        )
        assert run_project(main_source, modules) == "hi world\n"

    def test_selective_import_hides_unlisted_and_namespace_and_private(self):
        lib = (
            "export func pub_a() -> Int\n"
            "    example () -> 1\n"
            "    return 1\n"
            "end func\n"
            "export func pub_b() -> Int\n"
            "    example () -> 2\n"
            "    return 2\n"
            "end func\n"
            "func secret() -> Int\n"
            "    example () -> 3\n"
            "    return 3\n"
            "end func\n"
        )
        # Unselected pub_b is not in scope
        res_unselected = geno.check(
            "import Lib (pub_a)\nfunc main() -> Int\n    return pub_b()\nend func\n",
            modules={"Lib": lib},
        )
        assert not res_unselected.ok

        # Namespace Lib is not bound by selective import
        res_ns = geno.check(
            "import Lib (pub_a)\nfunc main() -> Int\n    return Lib.pub_a()\nend func\n",
            modules={"Lib": lib},
        )
        assert not res_ns.ok

        # Importing private symbol gives clear error
        res_priv = geno.check(
            "import Lib (secret)\nfunc main() -> Int\n    return secret()\nend func\n",
            modules={"Lib": lib},
        )
        assert not res_priv.ok
        assert any(
            "private and not exported" in d.message for d in res_priv.diagnostics
        )

        # Importing missing symbol gives clear error
        res_missing = geno.check(
            "import Lib (nope)\nfunc main() -> Int\n    return 0\nend func\n",
            modules={"Lib": lib},
        )
        assert not res_missing.ok
        assert any(
            "does not export 'nope'" in d.message for d in res_missing.diagnostics
        )

    def test_selective_import_ambiguity_and_facade_privacy(self):
        mod_a = (
            "export func dup() -> Int\n    example () -> 1\n    return 1\nend func\n"
        )
        mod_b = (
            "export func dup() -> Int\n    example () -> 2\n    return 2\nend func\n"
        )
        res_amb = geno.check(
            "import A (dup)\nimport B (dup)\nfunc main() -> Int\n    return dup()\nend func\n",
            modules={"A": mod_a, "B": mod_b},
        )
        assert not res_amb.ok
        assert any("ambiguous" in d.message for d in res_amb.diagnostics)

        # Facade with export import keeps its own non-exported helper private
        facade = (
            "export import A (dup)\n"
            "func helper() -> Int\n"
            "    example () -> 0\n"
            "    return 0\n"
            "end func\n"
        )
        res_priv = geno.check(
            "import Facade (helper)\nfunc main() -> Int\n    return helper()\nend func\n",
            modules={"A": mod_a, "Facade": facade},
        )
        assert not res_priv.ok
        assert any(
            "private and not exported" in d.message for d in res_priv.diagnostics
        )

    @pytest.mark.parametrize(
        ("source", "snippet"),
        [
            ("import Math ()\n", "cannot be empty"),
            ("import Math as M (sqrt)\n", "Cannot combine"),
            ("export import Math as M\n", "module alias"),
            ("import Math (sqrt, sqrt)\n", "Duplicate imported name 'sqrt'"),
            ("import Math (sqrt as a, abs as a)\n", "Duplicate imported name 'a'"),
            ("import Math (sqrt as Sqrt)\n", "snake_case alias"),
            ("import Math (Point as pt)\n", "PascalCase alias"),
        ],
    )
    def test_malformed_selective_or_reexport_imports(self, source, snippet):
        with pytest.raises((ParseError, ParseErrors)) as raised:
            parse(source)
        assert snippet in str(raised.value)

    def test_formatter_preserves_selective_and_reexport_import_spacing(self):
        messy = (
            "import Math(sqrt,abs as a)\n"
            "export import Parser(parse,Ast as Node)\n"
            "func main() -> Int\n"
            "    return 0\n"
            "end func\n"
        )
        expected = (
            "import Math (sqrt, abs as a)\n"
            "export import Parser (parse, Ast as Node)\n"
            "func main() -> Int\n"
            "    return 0\n"
            "end func\n"
        )
        formatted = format_source(messy)
        assert formatted == expected
        assert format_source(formatted) == expected

    def test_symbol_table_resolves_reexported_and_selective_imports(self):
        core = parse(
            "export func leaf(x: Int) -> Int\n    example 1 -> 2\n    return x + 1\nend func\n",
            filename="Core.geno",
        )
        api = parse("export import Core (leaf as inc)\n", filename="Api.geno")
        main = parse(
            "import Api (inc)\nfunc main() -> Int\n    return inc(5)\nend func\n",
            filename="Main.geno",
        )
        table = SymbolTableBuilder().build(
            main, filename="Main.geno", modules={"Core": core, "Api": api}
        )
        inc_refs = [ref for ref in table.references if ref.name == "inc"]
        assert [ref.location.line for ref in inc_refs] == [1, 3]
        for ref in inc_refs:
            # The alias is a name of its own, which stands for `leaf`.
            assert ref.definition.location.filename == "Api.geno"
            assert ref.definition.origin.name == "leaf"
            assert ref.definition.origin.location.filename == "Core.geno"


# =============================================================================
# 4.4 Configurable Example Policy & @no_example
# =============================================================================


class TestExamplePolicyAndNoExample:
    @pytest.mark.parametrize("run_backend", BACKENDS)
    def test_no_example_exempts_individual_function(self, run_backend):
        source = """
@no_example
func glue(x: Int) -> Int
    return x + 1
end func

export @no_example
func exported_glue(x: Int) -> Int
    return glue(x) * 2
end func

func main() -> Unit with io
    print(to_string(exported_glue(5)))
end func
"""
        assert run_backend(source) == "12\n"

    def test_no_example_before_export_also_accepted(self):
        source = """
@no_example
export func helper(x: Int) -> Int
    return x
end func
"""
        res = geno.check(source)
        assert res.ok, res.diagnostics

    def test_manifest_checks_examples_exported_policy(self, tmp_path):
        _write_project(
            tmp_path,
            {
                "Lib.geno": (
                    "func private_helper(x: Int) -> Int\n"
                    "    return x + 1\n"
                    "end func\n"
                    "export func api(x: Int) -> Int\n"
                    "    example 2 -> 3\n"
                    "    return private_helper(x)\n"
                    "end func\n"
                ),
                "Main.geno": (
                    "import Lib (api)\n"
                    "func main() -> Int\n"
                    "    return api(4)\n"
                    "end func\n"
                ),
            },
            'entrypoint = "Main"\nfiles = ["Lib", "Main"]\n\n[checks]\nexamples = "exported"\n',
        )
        pg = ProjectGraph.discover(tmp_path)
        assert pg.example_policy == "exported"
        dg = DependencyGraph.resolve(pg)
        TypeChecker().check_project_graph(dg)

        # Exported function missing an example must STILL fail under "exported"
        (tmp_path / "Lib.geno").write_text(
            "export func api(x: Int) -> Int\n    return x + 1\nend func\n",
            encoding="utf-8",
        )
        dg_bad = DependencyGraph.resolve(ProjectGraph.discover(tmp_path))
        with pytest.raises(GenoTypeError, match="must have at least one example"):
            TypeChecker().check_project_graph(dg_bad)

    def test_manifest_checks_examples_off_policy(self, tmp_path):
        _write_project(
            tmp_path,
            {
                "Lib.geno": (
                    "export func api(x: Int) -> Int\n    return x + 1\nend func\n"
                ),
                "Main.geno": (
                    "import Lib (api)\nfunc main() -> Int\n    return api(4)\nend func\n"
                ),
            },
            'entrypoint = "Main"\nfiles = ["Lib", "Main"]\n\n[checks]\nexamples = "off"\n',
        )
        pg = ProjectGraph.discover(tmp_path)
        assert pg.example_policy == "off"
        dg = DependencyGraph.resolve(pg)
        TypeChecker().check_project_graph(dg)

    @pytest.mark.parametrize("imports", [False, True])
    @pytest.mark.parametrize("path", ["", "Main.geno"])
    def test_manifest_example_policy_holds_however_the_project_is_named(
        self, tmp_path, imports, path
    ):
        helper = "func next(x: Int) -> Int\n    return x + 1\nend func\n"
        main = "func main() -> Int\n    return next(1)\nend func\n"
        files = (
            {"Lib.geno": f"export {helper}", "Main.geno": f"import Lib (next)\n{main}"}
            if imports
            else {"Main.geno": helper + main}
        )
        manifest = 'name = "demo"\nentrypoint = "Main"\n[checks]\nexamples = "off"\n'
        _write_project(tmp_path, files, manifest)
        target = str(tmp_path / path)

        check_file(target)  # exits on an error
        checked = geno.check_path(target)
        assert checked.ok, checked.diagnostics
        server = GenoMcpServer(McpServerConfig(root=tmp_path))
        assert server._tool_check({"path": path or "."})["ok"]
        ran = geno.run_path(target)
        assert ran.ok, ran.diagnostics
        assert ran.value == 2
        # The policy a caller names still wins over the project's.
        assert not geno.run_path(target, geno.RunConfig(example_policy="all")).ok

        for name, source in files.items():
            (tmp_path / name).write_text(source.replace("return x + 1", "return x"))
        targets = 'targets = ["python-cli", "node-cli"]\n'
        (tmp_path / "geno.toml").write_text(targets + manifest, encoding="utf-8")
        assert geno.check_path(target).ok
        assert geno.run_path(target).value == 1

    @pytest.mark.parametrize(
        ("project", "dependency", "accepted"),
        [
            ("all", "off", True),
            ("all", "exported", False),
            ("exported", "all", False),
            ("off", "all", True),
            ("all", None, False),
        ],
    )
    def test_dependency_is_checked_under_the_laxer_policy(
        self, tmp_path, project, dependency, accepted
    ):
        import geno

        _write_project(
            tmp_path,
            {
                "Main.geno": (
                    "import Dep\nfunc main() -> Int\n    return api(4)\nend func\n"
                )
            },
            f'entrypoint = "Main"\n[checks]\nexamples = "{project}"\n'
            '[dependencies.dep]\ngit = "https://example.invalid/dep"\n',
        )
        package = tmp_path / "geno_modules" / "dep"
        package.mkdir(parents=True)
        manifest = 'entrypoint = "Dep"\n'
        if dependency is not None:
            manifest += f'[checks]\nexamples = "{dependency}"\n'
        # The functions without examples are in a private module too.
        _write_project(
            package,
            {
                "Dep.geno": (
                    "import Inner\n"
                    "export func api(x: Int) -> Int\n    return inner(x)\nend func\n"
                ),
                "Inner.geno": (
                    "export func inner(x: Int) -> Int\n    return x\nend func\n"
                ),
            },
            manifest,
        )
        graph = DependencyGraph.resolve(ProjectGraph.discover(tmp_path))
        if accepted:
            TypeChecker().check_project_graph(graph)
        else:
            with pytest.raises(GenoTypeError, match="must have at least one example"):
                TypeChecker().check_project_graph(graph)
        if project == "all":
            assert geno.check_path(str(tmp_path)).ok is accepted
            assert geno.run_path(str(tmp_path)).ok is accepted

    def test_manifest_checks_invalid_value_and_save_roundtrip(self, tmp_path):
        bad_toml = tmp_path / "geno.toml"
        bad_toml.write_text('[checks]\nexamples = "sometimes"\n', encoding="utf-8")
        with pytest.raises(ValueError, match=r"Invalid checks\.examples"):
            parse_manifest(bad_toml)

        good_toml = tmp_path / "good.toml"
        good_toml.write_text(
            'name = "demo"\n\n[checks]\nexamples = "exported"\n', encoding="utf-8"
        )
        manifest = parse_manifest(good_toml)
        assert manifest.checks_examples == "exported"
        saved = tmp_path / "saved.toml"
        save_manifest(manifest, saved)
        reloaded = parse_manifest(saved)
        assert reloaded.checks_examples == "exported"

    @pytest.mark.parametrize(
        ("source", "snippet"),
        [
            (
                '@no_example("why")\nfunc f() -> Int\n    return 1\nend func\n',
                "does not take arguments",
            ),
            (
                "@no_example\ntype A = A(x: Int)\n",
                "only valid on functions",
            ),
            (
                '@no_example\nextern func f(x: Int) -> Int with ffi\n    python "math:floor"\nend extern\n',
                "not needed on an extern function",
            ),
            (
                '@no_example\nexport @untested("x")\nfunc f() -> Int\n    return 1\nend func\n',
                "Cannot combine @no_example and @untested",
            ),
        ],
    )
    def test_malformed_no_example_rejected(self, source, snippet):
        with pytest.raises((ParseError, ParseErrors)) as raised:
            parse(source)
        assert snippet in str(raised.value)

    def test_formatter_preserves_no_example(self):
        src = "@no_example\nexport func glue(x: Int) -> Int\n    return x\nend func\n"
        assert format_source(src) == src
        assert isinstance(
            parse("export import Foo (a, b as c)\n").definitions[0], ImportStatement
        )


class TestSelectiveImportConstructorEdgeCases:
    """Regressions for aliased constructor re-exports and same-named records."""

    @pytest.mark.parametrize("runner", PROJECT_BACKENDS)
    def test_selective_import_of_aliased_reexported_record_and_chained_alias(
        self, runner
    ):
        modules = {
            "Core": "export type Point = Point(x: Int)\n",
            "Mid": "export import Core (Point as Pt)\n",
            "Api": "export import Mid (Pt as P2)\n",
        }
        main_source = (
            "import Mid (Pt)\n"
            "import Api (P2)\n"
            "func main() -> Unit with io\n"
            "    let a: Pt = Pt(3)\n"
            "    let b: P2 = P2(x: 4)\n"
            "    let Pt(x1) = a\n"
            "    let P2(x2) = b\n"
            "    print(to_string(x1 + x2))\n"
            "end func\n"
        )
        assert runner(main_source, modules) == "7\n"

    @pytest.mark.parametrize("runner", PROJECT_BACKENDS)
    def test_distinct_same_named_records_imported_under_separate_aliases(self, runner):
        modules = {
            "ModA": "export type Point = Point(x: Int)\n",
            "ModB": "export type Point = Point(y: String)\n",
        }
        main_source = (
            "import ModA (Point as AP)\n"
            "import ModB (Point as BP)\n"
            "func main() -> Unit with io\n"
            "    let a: AP = AP(x: 42)\n"
            '    let b: BP = BP(y: "hi")\n'
            "    let AP(x) = a\n"
            "    let BP(y) = b\n"
            "    let matched = match b with\n"
            "        | BP(s) -> s\n"
            "    end match\n"
            '    print(to_string(x) + ":" + y + ":" + matched)\n'
            "end func\n"
        )
        assert runner(main_source, modules) == "42:hi:hi\n"

    def test_cross_module_same_named_record_alias_mismatch_rejected(self, tmp_path):
        _write_project(
            tmp_path,
            {
                "ModA.geno": "export type Point = Point(x: Int)\n",
                "ModB.geno": "export type Point = Point(y: String)\n",
                "Main.geno": (
                    "import ModA (Point as AP)\n"
                    "import ModB (Point as BP)\n"
                    "func main() -> String\n"
                    '    let b: BP = BP(y: "hi")\n'
                    "    let AP(x) = b\n"
                    "    return to_string(x)\n"
                    "end func\n"
                ),
            },
            'entrypoint = "Main"\nfiles = ["ModA", "ModB", "Main"]\n',
        )
        dg = DependencyGraph.resolve(ProjectGraph.discover(tmp_path))
        with pytest.raises(GenoTypeError):
            TypeChecker().check_project_graph(dg)
