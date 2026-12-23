"""Values and errors compiled JavaScript once computed differently.

Each program runs on the interpreter, in compiled Python and in Node, and must
write the same text.
"""

import json
import re
import shutil
import sys
import warnings

import pytest

from geno import _runtime_support as runtime
from geno import builtins
from geno.api import RunConfig, run
from geno.compiler import compile_to_python
from geno.js_compiler import compile_to_js
from geno.js_runtime_prelude import JS_RUNTIME_PRELUDE
from geno.tests._script_runner import run_node_code, run_python_code

HAS_NODE = shutil.which("node") is not None
needs_node = pytest.mark.skipif(not HAS_NODE, reason="Node.js not available")

CAPS = {"print", "regex"}

HEADER = """
type P = P(x: Float)
func total[T: Num](xs: List[T], zero: T) -> T
    example [1, 2], 0 -> 3
    return fold(list: xs, initial: zero, reducer: add)
end func
func ratio[T: Num](xs: List[T], start: T) -> T
    example [2], 8 -> 4
    return fold(list: xs, initial: start, reducer: divide)
end func
func failed[T](error: T) -> Result[Int, T]
    example 1 -> Err(1)
    return Err(error)
end func
"""


def _program(lines: list[str]) -> str:
    body = "".join(f"    {line}\n" for line in lines)
    return (
        f"{HEADER}func main() -> Unit with io, regex\n"
        "    let inf = 1.0e308 * 10.0\n    let nan = inf - inf\n"
        f"{body}end func\n"
    )


def _outputs(source: str) -> dict[str, tuple[str, str]]:
    """Backend name to its stdout and the message of a runtime error, if any."""
    result = run(source, config=RunConfig(timeout=10.0, capabilities=CAPS))
    outputs = {
        "interpreter": (
            result.output,
            result.diagnostics[0].message if result.diagnostics else "",
        )
    }
    args = ["--cap", ",".join(sorted(CAPS))]
    compiled = {
        "python": run_python_code(
            compile_to_python(source), python_executable=sys.executable, args=args
        ),
        "javascript": run_node_code(compile_to_js(source), args=args),
    }
    for name, process in compiled.items():
        error = re.search(r"^Runtime Error: (.*)$", process.stderr, re.MULTILINE)
        assert process.returncode == 0 or error, process.stderr
        outputs[name] = (process.stdout, error.group(1) if error else "")
    return outputs


# (expression, what every backend prints)
VALUES = [
    # Float arithmetic builtins: the safe-integer range limits Int only.
    ("add(1.0e16, 1.0)", "1e+16"),
    ("subtract(1.0e16, 1.0)", "1e+16"),
    ("multiply(1.0e10, 1.0e10)", "1e+20"),
    ("multiply(-3.0, 0.0)", "-0.0"),
    ("add(1, 1.0e16)", "1e+16"),
    ("subtract(b: 1.0e16, a: 2.0)", "-9999999999999998.0"),
    ("9.0e15 |> add(_, _) |> multiply(2.0)", "3.6e+16"),
    ("fold(list: [1.0e16, 2.0], initial: 0.0, reducer: add)", "1.0000000000000002e+16"),
    ("total([1.0e16, 2.0], 0.0)", "1.0000000000000002e+16"),
    ("total([1, 2], 0)", "3"),
    ("7.0 |> divide(2.0)", "3.5"),
    ("7 |> divide(2)", "3"),
    ("divide(b: 2.0, a: 7.0)", "3.5"),
    ("ratio([2.0], 7.0)", "3.5"),
    ("ratio([2], 7)", "3"),
    # Infinities stay apart as Set elements, nested too; the first of two
    # equal elements is kept.
    ("set_from_list([inf, -inf, 1.0])", "Set({-inf, 1.0, inf})"),
    ("set_contains(set_from_list([inf]), -inf)", "false"),
    ("set_contains(set_from_list([inf]), nan)", "false"),
    ("set_size(set_from_list([P(inf), P(-inf), P(nan)]))", "3"),
    ("set_from_list([(inf, 1), (-inf, 1)])", "Set({(-inf, 1), (inf, 1)})"),
    (
        "set_intersection(set_from_list([inf, 1.0]), set_from_list([-inf, 1.0]))",
        "Set({1.0})",
    ),
    ("set_from_list([0.0, -0.0])", "Set({0.0})"),
    ("set_union(set_from_list([0.0]), set_from_list([-0.0]))", "Set({0.0})"),
    # nan and signed zeros.
    ("sort([nan, 1.0, inf, -1.0])", "[-1.0, 1.0, inf, nan]"),
    ("sort([(nan, 1), (0.5, 2)])", "[(0.5, 2), (nan, 1)]"),
    ("[2.0, nan, 1.0].max()", "Some(value: nan)"),
    ("[nan, 2.0, 1.0].min()", "Some(value: 1.0)"),
    ("(math_min(2.5, nan), math_min(nan, 2.5))", "(2.5, nan)"),
    ("(math_max(2.5, nan), math_max(nan, 2.5))", "(2.5, nan)"),
    ("(math_max(-0.0, 0.0), math_min(0.0, -0.0))", "(-0.0, 0.0)"),
    ("math_clamp(value: nan, lo: 0.0, hi: 1.0)", "1.0"),
    ("clamp(value: nan, min: 0.0, max: 1.0)", "1.0"),
    ("(inf ** 2.0, nan ** 2.0, 1.0 ** nan)", "(inf, nan, 1.0)"),
    ("((-1.0) ** inf, 0.0 ** -inf, 2.0 ** -inf)", "(1.0, inf, 0.0)"),
    # JSON text.
    (
        'json_stringify(JsonObject([("a", JsonInt(1)), ("b", JsonNull), '
        '("a", JsonInt(2))]))',
        '{"a":2,"b":null}',
    ),
    ("json_stringify(JsonString(from_char_code(127)))", r'"\u007f"'),
    ("json_to_string(from_char_code(127))", r'"\u007f"'),
    # Lazy patterns that match empty text first.
    ('regex_find_all(pattern: "a??", text: "ab")', '["", "a", "", ""]'),
    ('regex_find_all(pattern: "^b*?", text: "bb")', '["", "b"]'),
    ('regex_replace(pattern: "a??", replacement: "X", text: "aa")', "XXXXX"),
    (
        'regex_replace(pattern: "(a)??", replacement: "<\\\\1>", text: "\U0001f600a")',
        "<>\U0001f600<><a><>",
    ),
    # A field's size is counted once per character, not once per field prefix.
    ('csv_parse("a,\\"b\\"\\"c\\"\\n\\n,\\r\\nx\\r,")[0]', '["a", "b\\"c"]'),
    ('length(csv_parse(string_repeat(text: "x", count: 100000))[0][0])', "100000"),
]


@needs_node
def test_values_match_on_every_backend() -> None:
    source = _program([f"print({expression})" for expression, _ in VALUES])
    for backend, (output, error) in _outputs(source).items():
        assert error == "", backend
        lines = output.splitlines()
        assert len(lines) == len(VALUES), backend
        for (expression, expected), line in zip(VALUES, lines):
            assert line == expected, f"{backend}: {expression}"


@needs_node
@pytest.mark.parametrize(
    ("statement", "message"),
    [
        ("print({P(1.0): 1}[P(3.0)])", "Key not found: P(x: 3.0)"),
        ('print({(1.0, "b"): 1}[(3.0, "a")])', 'Key not found: (3.0, "a")'),
        ("print({false: 1}[true])", "Key not found: true"),
        ('print({"b": 1}["a"])', "Key not found: a"),
        ("print(failed(2.0).unwrap())", "unwrap called on Err: 2.0"),
        ('print(failed((2.0, "a")).expect("no"))', 'no: (2.0, "a")'),
        ("print(failed([2.0]) |> result_unwrap)", "unwrap called on Err: [2.0]"),
        ('print(["s"].map(failed).map(result_unwrap))', "unwrap called on Err: s"),
        ("print(math_sin(inf))", "math_sin: argument must be finite"),
        ("print(math_cos(-inf))", "math_cos: argument must be finite"),
        (
            'print(regex_find_all(pattern: "a{2}+", text: "aa"))',
            "regex_find_all: '{2}+' is not supported, because Python and "
            "JavaScript may read it differently; a quantifier cannot follow another",
        ),
        (
            'print(regex_find_all("[0-9]+-[0-9]+", "2024-05"))',
            "regex_find_all: '-' after '[0-9]+' is not supported, because matching "
            "could take too long; a repeated part must end the pattern or its "
            "group, unless it and the next part are different plain characters, "
            "as in 'a*b'",
        ),
    ],
)
def test_errors_match_on_every_backend(statement: str, message: str) -> None:
    for backend, (_output, error) in _outputs(_program([statement])).items():
        assert error == message, backend


@needs_node
def test_int_arithmetic_builtins_still_refuse_an_unsafe_result() -> None:
    code = compile_to_js(_program(["print(add(9007199254740991, 1))"]))
    process = run_node_code(code, args=["--cap", "print"])
    assert "Addition result exceeds JavaScript safe integer range" in process.stderr


@needs_node
def test_javascript_reads_only_valid_utf8_text(tmp_path) -> None:
    good, bad = tmp_path / "good.txt", tmp_path / "bad.txt"
    good.write_bytes("\ufeffa\r\nb\rc\U0001f600".encode())
    bad.write_bytes(b"ok\n\xff\xfe\nx")
    script = (
        JS_RUNTIME_PRELUDE
        + "\n_requireCap = () => {};\nprocess.stdout.write(JSON.stringify("
        + json.dumps([str(good), str(bad)])
        + ".map(fs_read_text)));\n"
    )
    process = run_node_code(script)
    assert process.returncode == 0, process.stderr
    assert json.loads(process.stdout) == [
        {"_tag": "Ok", "value": "\ufeffa\nb\nc\U0001f600"},
        {"_tag": "Err", "error": "fs_read_text: invalid UTF-8 encoding"},
    ]


JSON_ERRORS = [
    ("", "Expecting value: line 1 column 1 (char 0)"),
    ("x", "Expecting value: line 1 column 1 (char 0)"),
    ("tru", "Expecting value: line 1 column 1 (char 0)"),
    ("[1,,2]", "Expecting value: line 1 column 4 (char 3)"),
    ('"\U0001f600" x', "Extra data: line 1 column 5 (char 4)"),
    ("[1,\n 2 3]", "Expecting ',' delimiter: line 2 column 4 (char 7)"),
    ('{"a" 1}', "Expecting ':' delimiter: line 1 column 6 (char 5)"),
    (
        "{a: 1}",
        "Expecting property name enclosed in double quotes: line 1 column 2 (char 1)",
    ),
    (
        "[1, ]",
        "Illegal trailing comma before end of array: line 1 column 3 (char 2)",
    ),
    (
        '{"a": 1 ,\n}',
        "Illegal trailing comma before end of object: line 1 column 9 (char 8)",
    ),
    ('["abc', "Unterminated string starting at: line 1 column 2 (char 1)"),
    ('"a\tb"', "Invalid control character at: line 1 column 3 (char 2)"),
    (r'"\x"', "Invalid \\escape: line 1 column 2 (char 1)"),
    (r'"\u12"', "Invalid \\uXXXX escape: line 1 column 3 (char 2)"),
    ("[NaN]", "Invalid JSON constant: NaN"),
    ("-Infinity", "Invalid JSON constant: -Infinity"),
    ("[1e999, 2", "Expecting ',' delimiter: line 1 column 10 (char 9)"),
    ("[1e999]", "json_parse: non-finite JSON number"),
    ("[" * 129, "json_parse: input nested too deeply (max 128)"),
]


def test_json_parse_errors_on_the_python_runtimes() -> None:
    for text, message in JSON_ERRORS:
        assert builtins.builtin_json_parse(text).fields["error"] == message, text
        assert runtime.json_parse(text).error == message, text


@needs_node
def test_json_parse_errors_on_javascript() -> None:
    texts = json.dumps([text for text, _ in JSON_ERRORS])
    process = run_node_code(
        f"{JS_RUNTIME_PRELUDE}\nprocess.stdout.write("
        f"JSON.stringify({texts}.map((text) => json_parse(text).error)));\n"
    )
    assert process.returncode == 0, process.stderr
    assert json.loads(process.stdout) == [message for _, message in JSON_ERRORS]


@pytest.mark.parametrize(
    ("pattern", "matches"),
    [
        ("[[a]", ["[", "a"]),
        ("[^[a]", ["-", "&", "z", "~", "|"]),
        ("[x&&z]", ["&", "z"]),
        ("[x~~||]", ["~", "|"]),
        ("[+--]", ["-"]),
        ("[a-c--z]", ["[", "a", "-", "z"]),
        (r"[x\-\]-a]", ["a", "-"]),
    ],
)
def test_regex_classes_match_without_a_python_warning(pattern, matches) -> None:
    text = "[a-&z~|"
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        re.purge()
        assert builtins.builtin_regex_find_all(pattern, text) == matches
        assert runtime._compile_regex(pattern).findall(text) == matches


def test_python_versions_agree_on_a_second_quantifier() -> None:
    """`a{2}+` is possessive from Python 3.11 and an error before it."""
    for pattern in ("a{2}+", "a{2}*", "a{2}??", "a{2}{3}"):
        assert builtins._unsupported_regex_construct(pattern), pattern
        assert runtime._unsupported_regex_construct(pattern), pattern
    for pattern in ("a{2}", "a{2}?", "a{2}b", "a{2}[+]"):
        assert not builtins._unsupported_regex_construct(pattern), pattern
        assert not runtime._unsupported_regex_construct(pattern), pattern


DIFFERS = "is not supported, because Python and JavaScript may read it differently"
TOO_SLOW = "is not supported, because matching could take too long"
EMPTY_ALTERNATIVE = (
    "'|' directly after '(' or '|', directly before ')' or '|', or at an end of the "
    "pattern is not supported, because an alternative may not be empty"
)
FOLLOWED = (
    f"{TOO_SLOW}; a repeated part must end the pattern or its group, unless it and "
    "the next part are different plain characters, as in 'a*b'"
)
REGEX_REFUSALS = [
    ("end$", f"'$' {DIFFERS}; write '\\$' for the character itself"),
    ("a.*b", f"'.' {DIFFERS}; write '\\.' for the character itself"),
    (
        r"\d+",
        f"'\\d' {DIFFERS}; escape only \\ . ^ $ | ? * + ( ) [ ] {{ }} and write a "
        "character class such as [0-9] for a set of characters",
    ),
    (
        r"[\w]",
        f"'\\w' in a character class {DIFFERS}; only \\ ^ - ] can be escaped there",
    ),
    ("\\\U0001f600", f"'\\\U0001f600' {DIFFERS}; escape only"),
    ("a\\", "a '\\' at the end of the pattern escapes nothing"),
    ("[^]a]", f"'[^]' {DIFFERS}; write '\\]' for a ']' in a character class"),
    ("[a", "'[' has no closing ']'; write '\\[' for the character itself"),
    (
        "a{x}",
        "'{' must start a count such as {2}, {2,} or {2,5} of at most 10000; "
        "write '\\{' for the character itself",
    ),
    ("a++", f"'++' {DIFFERS}; a quantifier cannot follow another"),
    ("x*{2}", f"'*{{' {DIFFERS}; a quantifier cannot follow another"),
    # Python and JavaScript word these errors differently.
    ("*a", "'*' has nothing before it to repeat; write '\\*' for the character itself"),
    ("(+?)", "'+?' has nothing before it to repeat; write '\\+' for the character"),
    ("^{2}", "'{2}' has nothing before it to repeat; write '\\{' for the character"),
    ("(a", "'(' has no closing ')'; write '\\(' for the character itself"),
    ("a)", "')' has no opening '('; write '\\)' for the character itself"),
    (
        "[^a-c\U0001f600-a]",
        "'\U0001f600-a' in a character class is not supported, because the range runs "
        "backwards",
    ),
    (r"[\]-A]", r"'\]-A' in a character class is not supported, because the range"),
    ("(?:a)", f"'(?' {DIFFERS}; only plain groups '(...)' are supported"),
    ("a()", "'()' is not supported, because an empty group matches nothing"),
    ("(a|)", EMPTY_ALTERNATIVE),
    (r"(a)\1", f"the backreference '\\1' {TOO_SLOW}"),
    ("((a+)b){2}", f"repeating '((a+)b)', which has a quantifier inside, {TOO_SLOW}"),
    ("(a|(b)){2,}", f"repeating '(a|(b))', which has '|' inside, {TOO_SLOW}"),
    ("[a-z]*?[0-9]{2}", f"'[0-9]{{2}}' after '[a-z]*?' {FOLLOWED}"),
    ("x(\U0001f600+\U0001f600)", f"'\U0001f600' after '\U0001f600+' {FOLLOWED}"),
    (
        "a+b?",
        f"more than one variable quantifier (*, +, ?, {{m,}} or {{m,n}}) {TOO_SLOW}",
    ),
    ("(a|b)(c|d)", f"'|' in more than one place {TOO_SLOW}"),
    ("^(a|b)", f"'|' together with '^' or a quantifier {TOO_SLOW}"),
]
# What the reference lists as accepted; `[|+]` and `\\|` are plain characters.
REGEX_ACCEPTED = [
    *(
        "[0-9]+",
        "[0-9]{4}-[0-9]{2}",
        "a|b",
        "(cat|dog) food",
        "[^,]+",
        r"\.",
        "a*b",
        "([a-z]+)@",
        "a*b[0-9]",
    ),
    *(
        "^[a-z]+",
        "a+[;]",
        "[--a]",
        "ab*?c",
        "(ab){2}",
        "[a-z]{2,5}",
        r"[|+]|\|",
        r"[\]\^\-]",
        r"\\k<x>",
    ),
]


def test_python_runtimes_name_the_refused_regex_construct() -> None:
    for validate in (
        builtins._validate_regex_pattern,
        runtime._validate_regex_pattern,
    ):
        for pattern, message in REGEX_REFUSALS:
            with pytest.raises(Exception) as error:
                validate(pattern, "regex_match")
            text = str(error.value).removeprefix("Runtime Error: ")
            assert text.startswith(f"regex_match: {message}"), pattern
        for pattern in REGEX_ACCEPTED:
            validate(pattern, "regex_match")


@needs_node
def test_javascript_names_the_refused_regex_construct() -> None:
    patterns = json.dumps([pattern for pattern, _ in REGEX_REFUSALS] + REGEX_ACCEPTED)
    process = run_node_code(
        f"{JS_RUNTIME_PRELUDE}\nprocess.stdout.write(JSON.stringify({patterns}.map("
        "(pattern) => { try { _validateRegexPattern(pattern, 'regex_match'); "
        "return null; } catch (error) { return error.message; } })));\n"
    )
    assert process.returncode == 0, process.stderr
    messages = json.loads(process.stdout)
    for (pattern, message), found in zip(REGEX_REFUSALS, messages):
        assert found.startswith(f"regex_match: {message}"), pattern
    assert messages[len(REGEX_REFUSALS) :] == [None] * len(REGEX_ACCEPTED)


EQUALITY_TYPES = """
type Cell = Empty | Wall | Num(n: Int)
type Tree[T] = Leaf | Node(left: Tree[T], value: T)
type Board = Board(cells: List[Cell], seen: Map[String, Set[Int]])
type Weights = Weights(cells: List[Cell], by_name: Map[String, Tree[Float]])
"""


@pytest.mark.parametrize(
    ("type_name", "can_hold_nan"),
    [
        ("Cell", False),
        ("Board", False),
        ("Tree[Cell]", False),
        ("(Int, List[Option[String]])", False),
        ("Tree[Float]", True),
        ("Weights", True),
        ("Option[Weights]", True),
        ("Result[Int, Float]", True),
        ("Tree[JsonValue]", True),
    ],
)
def test_equality_looks_for_a_nan_only_where_a_float_can_be(
    type_name: str, can_hold_nan: bool
) -> None:
    """The search visits every part of two equal values."""
    source = (
        f'{EQUALITY_TYPES}\n@untested("compares")\n'
        f"func same(a: {type_name}, b: {type_name}) -> Bool\n"
        "    return a == b\nend func\n"
    )
    assert ("_geno_equal(a, b)" in compile_to_python(source)) is can_hold_nan
    assert ("return _valuesEqual(a, b, true)" in compile_to_js(source)) is (
        not can_hold_nan
    )


@needs_node
def test_a_value_that_holds_a_nan_does_not_equal_itself() -> None:
    source = f"""{EQUALITY_TYPES}
func main() -> Unit with io
    let inf = 1.0e308 * 10.0
    let tree = Node(left: Leaf, value: inf - inf)
    let weights = Weights(cells: [Wall], by_name: {{"a": tree}})
    print((tree == tree, weights == weights, [weights] != [weights]))
    let board = Board(cells: [Wall, Num(1)], seen: {{"a": set_from_list([1])}})
    print((board == board, board != board, board == board with (cells: [Wall])))
end func
"""
    expected = ("(false, false, true)\n(true, false, false)\n", "")
    assert _outputs(source) == dict.fromkeys(
        ("interpreter", "python", "javascript"), expected
    )
