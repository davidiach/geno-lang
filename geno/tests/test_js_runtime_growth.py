"""Compiled JavaScript does not pay for a whole collection per operation.

Each test counts the runtime's own steps, so a slow or shared machine cannot
fail it: the count for ``2 * n`` operations must stay close to twice the count
for ``n``, where the whole-collection cost would make it four times or more.
"""

import json
import random

import pytest

from geno.js_compiler import compile_to_js
from geno.tests._script_runner import run_node_code
from geno.tests.test_backend_parity import (
    HAS_NODE,
    _compiled_js_output,
    _interpreter_output,
)
from geno.tests.test_js_compiler import run_js_runtime_script

pytestmark = pytest.mark.skipif(not HAS_NODE, reason="Node.js not available")

NO_LIMIT = 10_000_000


def _steps(script: str) -> list[int]:
    """What *script* logs as JSON, run after the whole JavaScript runtime."""
    output = run_js_runtime_script(script, max_collection_size=NO_LIMIT)
    return [int(count) for count in json.loads(output)]


# Each builds and reads a map of `n` keys made by `key(i)`.
MAP_PROGRAMS = {
    "Map": """
        let map = new _GENO_MAP();
        for (let i = 0; i < n; i++) {
            map = map_insert(map, key(i), map_get_or(map, key(i), 0) + 1);
        }
        for (let i = 0; i < n; i += 2) map = map_remove(map, key(i));
        return [map.size, map_contains_key(map, key(0)), map_contains_key(map, key(1))];
    """,
    "MutableMap": """
        const map = mutable_map_new();
        for (let i = 0; i < n; i++) {
            mutable_map_set(map, key(i), 0);
            _safe_index_set(map, key(i), 1);
        }
        for (let i = 0; i < n; i += 2) mutable_map_delete(map, key(i));
        return [mutable_map_size(map), mutable_map_contains(map, key(0)), mutable_map_contains(map, key(1))];
    """,
    "map_from_list": """
        const pairs = [];
        for (let i = 0; i < n; i++) pairs.push([key(i), i]);
        const map = map_from_list(pairs);
        const same = map_merge(map, map_from_entries(pairs));
        return [map.size / 2, !_valuesEqual(map, same), map_contains_key(map, key(1))];
    """,
}


@pytest.mark.parametrize("program", MAP_PROGRAMS)
@pytest.mark.parametrize(
    "key",
    [
        "i",
        '"k" + i',
        "[i, i % 7]",
        '_withGenoFormatter({ _tag: "Pos", x: i % 7, y: i }, () => "")',
        "Some([i, null])",
        "bytes_from_utf8(String(i))",
    ],
    ids=["Int", "String", "tuple", "record", "Option", "Bytes"],
)
def test_map_operations_do_not_compare_every_key(program: str, key: str) -> None:
    counts = _steps(
        f"""
        let steps = 0;
        const compare = _valuesEqual;
        _valuesEqual = (...args) => {{ steps += 1; return compare(...args); }};
        const write = _setKey;
        _setKey = (...args) => {{ steps += 1; return write(...args); }};
        const key = i => {key};
        function run(n) {{{MAP_PROGRAMS[program]}}}
        const counts = [];
        for (const n of [200, 400]) {{
            steps = 0;
            const [size, first, second] = run(n);
            if (size !== n / 2 || first || !second) throw new Error("wrong map");
            counts.push(steps);
        }}
        console.log(JSON.stringify(counts));
        """
    )
    assert counts[1] <= 2.5 * counts[0] + 10
    assert counts[1] <= 400 * 12


MAP_KEYS = """
type Cell = Cell(row: Int, name: String)
type Shape = Dot | Box(at: (Int, Float), inner: Option[Cell])

func main() -> Unit with io
    var cells: Map[Cell, Int] = {}
    var seen: MutableMap[(Float, Option[String]), Int] = mutable_map_new()
    var cursor = Cell(0, "a")
    for i in range(0, 12) do
        cursor.row = i
        cells = cells.insert(cursor, i)
        seen[(int_to_float(i) / 2.0, Some("a"))] = i
        seen[(int_to_float(i) / 2.0, None)] = -i
    end for
    cursor.row = 3
    print((cells.get(cursor), cells.get(Cell(3, "b")), cells.get(Cell(12, "a"))))
    cells = cells.insert(Cell(3, "a"), 33).remove(Cell(4, "a")).remove(Cell(99, "a"))
    print(cells)
    print((seen.get((0.5, Some("a"))), seen.get((0.5, Some("None"))), seen.get((0.5, None))))
    seen[(0.5, None)] = 100
    mutable_map_delete(seen, (1.0, None))
    print(seen)
    print(seen.get((-0.0, None)))

    let big = 1.0e308 * 10.0
    let shapes: Map[Shape, String] = map_from_list([
        (Dot, "dot"), (Box((1, 0.0), None), "zero"), (Box((1, big), None), "inf"),
        (Box((1, -big), None), "-inf"), (Box((1, 1.5), Some(Cell(1, "x"))), "cell"),
        (Box((1, 1.5), Some(Cell(1, "y"))), "y"), (Box((1, 1.0), None), "one"),
        (Box((2, 1.0), None), "two"), (Box((2, 2.0), None), "three")
    ])
    print(shapes.get(Dot))
    print((shapes.get(Box((1, -0.0), None)), shapes.get(Box((1, big), None)), shapes.get(Box((1, -big), None))))
    print((shapes.get(Box((1, 1.5), Some(Cell(1, "y")))), shapes.get(Box((1, 1.5), None))))
    print(shapes.insert(Box((1, 1.0), None), "uno") == shapes)
    print(shapes.insert(Box((1, 1.0), None), "one") == shapes)

    let units: Map[Unit, Int] = {(): 1}
    print((units.get(()), units.insert(nothing(), 2)))
    let texts: Map[(String, String), Int] = map_from_list(
        range(0, 10).map(fn(i: Int) -> ((string_repeat(text: "\\"", count: i), ",\\\\"), i))
    )
    print((texts.get(("\\"\\"", ",\\\\")), texts.get(("", "\\"\\",\\\\"))))
end func

@untested("prints nothing")
func nothing() -> Unit
    let _unused = 1
end func
"""


def test_maps_with_compound_keys_agree_with_the_interpreter() -> None:
    assert _compiled_js_output(MAP_KEYS) == _interpreter_output(MAP_KEYS)


def test_a_key_that_no_text_describes_is_still_found() -> None:
    # The checker refuses such keys; unchecked code can build them.
    output = run_js_runtime_script(
        """
        const nan = NaN;
        const shared = [nan, 1];
        const act = () => 1;
        const keys = [shared, [act, 1], [new GenoVec([1]), 1], [new _GENO_MAP([[1, 2]]), 1]];
        let map = new _GENO_MAP();
        for (let i = 0; i < 10; i++) map = map_insert(map, [i, 1], i);
        for (const key of keys) map = map_insert(map, key, "opaque");
        let deep = null;
        for (let i = 0; i < 200000; i++) deep = [deep];
        console.log(map.size, map_get_or(map, deep, "missing"));
        console.log(keys.map(key => map_get_or(map, key, "missing")).join());
        console.log([
            [nan, 1], [() => 1, 1], [new GenoVec([1]), 1], [new GenoVec([2]), 1],
            [new _GENO_MAP([[1, 2]]), 1], [new _GENO_MAP([[1, 3]]), 1], [3, 1],
        ].map(key => map_get_or(map, key, "missing")).join());
        map = map_remove(map, [new GenoVec([1]), 1]);
        console.log(map.size, map_contains_key(map, [new GenoVec([1]), 1]), map_get_or(map, [9, 1], ""));
        """,
        max_collection_size=NO_LIMIT,
    )
    assert output.splitlines() == [
        "14 missing",
        "opaque,opaque,opaque,opaque",
        "missing,missing,opaque,missing,opaque,missing,3",
        "13 false 9",
    ]


def test_an_indexed_map_still_meets_the_collection_limit() -> None:
    output = run_js_runtime_script(
        """
        let map = new _GENO_MAP();
        const mutable = mutable_map_new();
        for (let i = 0; i < 12; i++) {
            map = map_insert(map, [i, 1], i);
            mutable_map_set(mutable, [i, 1], i);
        }
        map = map_insert(map, [5, 1], "again");
        mutable_map_set(mutable, [5, 1], "again");
        for (const grow of [
            () => map_insert(map, [12, 1], 0),
            () => mutable_map_set(mutable, [12, 1], 0),
            () => _safe_index_set(mutable, [12, 1], 0),
            () => map_from_list([...map, [[12, 1], 0]]),
        ]) {
            try { grow(); console.log("grew"); } catch (error) { console.log(error.message); }
        }
        """,
        max_collection_size=12,
    )
    assert output.splitlines() == [
        "Map size exceeds limit (13 > 12)",
        "MutableMap size exceeds limit (13 > 12)",
        "MutableMap size exceeds limit (13 > 12)",
        "Map size exceeds limit (13 > 12)",
    ]


# Counts the code units that the runtime reads: one for charCodeAt, the whole
# text for a search, a regular expression or an iteration.
COUNT_CODE_UNITS = """
let codeUnitsRead = 0;
const readUnit = String.prototype.charCodeAt;
String.prototype.charCodeAt = function (i) { codeUnitsRead += 1; return readUnit.call(this, i); };
const iterate = String.prototype[Symbol.iterator];
String.prototype[Symbol.iterator] = function () { codeUnitsRead += this.length; return iterate.call(this); };
const matches = RegExp.prototype.test;
RegExp.prototype.test = function (text) { codeUnitsRead += text.length; return matches.call(this, text); };
process.on("exit", () => console.error(codeUnitsRead));
"""

TEXT_PROGRAMS = {
    "index": """
    let text = string_repeat(text: "ab, cd,CHAR", count: COUNT)
    let other = string_repeat(text: "CHAR-", count: COUNT)
    var hits = 0
    var i = 0
    while i < length(text) do
        if text[i] == other[i % other.length()] or text[i] == "a" then
            hits += 1
        end if
        i += 1
    end while
    print(hits)
    """,
    "slice": """
    let text = string_repeat(text: "ab, cd,CHAR", count: COUNT)
    var hits = 0
    for i in range(0, length(text) - 2) do
        if text[i:i + 2] == "ab" or text.substring(i, i + 1) == "CHAR" then
            hits += 1
        end if
        if string_char_at(text, i) == "c" and length(text[i - 1:i + 99]) > 1 then
            hits += 1
        end if
    end for
    print(hits)
    """,
    "build": """
    var plus = ""
    var compound = "x"
    var template = ""
    for i in range(0, COUNT) do
        plus = plus + "CHAR"
        compound += "CHAR,"
        template = f"{template}{i % 10}CHAR"
        if plus.length() > compound.length() or template[i] == "x" then
            print("unreachable")
        end if
    end for
    print((plus.length(), compound[COUNT], template[-1], template.length()))
    """,
    "compare": """
    let texts = range(0, COUNT).map(fn(i: Int) -> f"{i % 10}CHAR" + string_repeat(text: "z", count: COUNT))
    var smaller = 0
    for i in range(1, COUNT) do
        if texts[i - 1] < texts[i] then
            smaller += 1
        end if
    end for
    print((smaller, texts[3] >= "3", "CHAR" > "z"))
    """,
}


@pytest.mark.parametrize(
    "char", ["e", "\u4e2d", "\U0001f600"], ids=["ascii", "bmp", "astral"]
)
@pytest.mark.parametrize("program", TEXT_PROGRAMS)
def test_string_operations_do_not_read_the_whole_text(program: str, char: str) -> None:
    def source(count: int) -> str:
        body = TEXT_PROGRAMS[program].replace("CHAR", char)
        return f"func main() -> Unit with io{body.replace('COUNT', str(count))}\nend func\n"

    def code_units_read(count: int) -> int:
        result = run_node_code(
            COUNT_CODE_UNITS + compile_to_js(source(count)), args=["--cap", "print"]
        )
        assert result.returncode == 0, result.stderr
        return int(result.stderr)

    assert _compiled_js_output(source(40)) == _interpreter_output(source(40))
    smaller = code_units_read(400)
    assert code_units_read(800) <= 2.5 * smaller


def test_string_operations_agree_with_python_on_code_points() -> None:
    """Long and short texts, with pairs, lone surrogates and neither."""
    rng = random.Random(20270102)
    lone = "\ud800", "\udc00", "\udfff"
    alphabets = (
        "ab",
        "a\xe9\uffff",
        "a\U0001f600\uffff",
        "ab\U00010000",
        ("a", "\U0001f600", *lone),
    )

    def text(size: int) -> str:
        made = "".join(rng.choices(rng.choice(alphabets), k=size))
        # Keep clear of the pair that two lone halves would make in JavaScript.
        for low in lone[1:]:
            made = made.replace("\ud800" + low, "\ud800a")
        return made

    script = ["const results = [], texts = [];"]
    expected: list[object] = []

    def check(javascript: str, python: object) -> None:
        script.append(f"results.push({javascript});")
        expected.append(python)

    texts = [text(rng.choice((0, 1, 5, 63, 64, 65, 200, 1000))) for _ in range(60)]
    for index, value in enumerate(texts):
        script.append(f"texts.push({json.dumps(value)});")
        size = len(value)
        check(f"length(texts[{index}])", size)
        for _ in range(12):
            start, stop = (rng.randint(-size - 3, size + 3) for _ in range(2))
            check(f"_genoSlice(texts[{index}], {start}, {stop})", value[start:stop])
            check(f"_genoSlice(texts[{index}], undefined, {stop})", value[:stop])
            check(f"_genoSlice(texts[{index}], {start}, undefined)", value[start:])
            check(
                f"substring(texts[{index}], {start}, {stop})",
                value[max(0, start) : min(size, stop)],
            )
            check(
                f"string_char_at(texts[{index}], {start})",
                value[start] if 0 <= start < size else "",
            )
            if -size <= start < size:
                check(f"_safe_index(texts[{index}], {start})", value[start])
            needle = value[start : start + 2]
            if needle:
                check(
                    f"_stringIndexOf(texts[{index}], {json.dumps(needle)})",
                    value.find(needle),
                )
                check(
                    f"_stringLastIndexOf(texts[{index}], {json.dumps(needle)})",
                    value.rfind(needle),
                )
            other = rng.choice(texts[: index + 1])
            near = value[: max(start, 0)] + text(rng.choice((0, 1, 2)))
            near = near.encode("utf-16", "surrogatepass").decode(
                "utf-16", "surrogatepass"
            )
            for left, right in ((value, other), (value, near), (near, value)):
                check(
                    f"Math.sign(_compareOrderedValues({json.dumps(left)}, {json.dumps(right)}))",
                    (left > right) - (left < right),
                )
        built = ""
        script.append("{ let built = '', template = '';")
        for _ in range(40):
            part = text(rng.choice((1, 3, 90)))
            if built[-1:] == "\ud800" and part[0] in lone:
                part = "a" + part
            built += part
            script.append(f"built = _safe_add(built, {json.dumps(part)});")
            script.append(
                "{ const builder = new _GenoFString(); builder.append(template);"
            )
            script.append(
                f"builder.append({json.dumps(part)}); template = builder.finish(); }}"
            )
            at = rng.randrange(len(built))
            check("length(built)", len(built))
            check(f"_safe_index(built, {at})", built[at])
            check(f"_genoSlice(template, {at}, {at + 70})", built[at : at + 70])
        check("built === template", True)
        script.append("}")
    script.append("console.log(JSON.stringify(results));")
    output = run_js_runtime_script("\n".join(script), max_collection_size=NO_LIMIT)
    assert json.loads(output) == expected


def test_a_text_over_the_limit_is_measured_in_code_points() -> None:
    output = run_js_runtime_script(
        """
        const face = String.fromCodePoint(0x1f600);
        console.log(length(_safe_add(face.repeat(50), face.repeat(50))));
        const builder = new _GenoFString();
        builder.append(face.repeat(100));
        for (const grow of [
            () => _safe_add(face.repeat(50), face.repeat(51)),
            () => _safe_add(face.repeat(100), "ab"),
            () => builder.append("ab"),
            () => _checkCollectionSize([face.repeat(101)]),
        ]) {
            try { grow(); console.log("grew"); } catch (error) { console.log(error.message); }
        }
        """,
        max_collection_size=100,
    )
    assert output.splitlines() == [
        "100",
        "String size exceeds limit (101 > 100)",
        "String size exceeds limit (102 > 100)",
        "String size exceeds limit (102 > 100)",
        "String size exceeds limit (101 > 100)",
    ]


INT_LOOP = """
func main() -> Unit with io
    var total = 7
    for i in range(1, 500) do
        total = (total * 31 + i ** 2 - i / 3) % 1000003
        total = ((total << 3) ^ (total >> 2) & 65535) + ~i - (-i)
        if total < 0 then
            total = -total
        end if
    end for
    print((total, length("abc"), bit_or(total, 1)))
end func
"""


def test_int_arithmetic_within_the_safe_range_needs_no_bigint() -> None:
    result = run_node_code(
        """
        let conversions = 0;
        const convert = globalThis.BigInt;
        globalThis.BigInt = value => { conversions += 1; return convert(value); };
        const log2 = Math.log2;
        Math.log2 = value => { conversions += 1; return log2(value); };
        process.on("exit", () => console.error(conversions));
        """
        + compile_to_js(INT_LOOP),
        args=["--cap", "print"],
    )
    assert result.stdout == _interpreter_output(INT_LOOP)
    # The runtime converts its two range bounds when it starts.
    assert int(result.stderr) <= 2


SAFE = 2**53 - 1
INT_EDGES = [
    *(0, 1, 2, 3, 5, 7, 30, 31, 32, 33, 52, 53, 54, 1000, 94906265, 94906266),
    *(2**31 - 1, 2**31, 2**32, 2**32 + 1, 2**52, SAFE // 3, SAFE - 1, SAFE),
]


def _int_outcome(name: str, left: int, right: int) -> object:
    """What compiled JavaScript gives for the exact result Python computes."""
    if name in ("div", "mod") and right == 0:
        return "Division by zero"
    if name in ("lshift", "rshift") and right < 0:
        return "Negative shift count"
    if name in ("lshift", "rshift") and right > 33219:
        side = name[0].replace("l", "Left").replace("r", "Right")
        return f"{side} shift amount too large ({right} bits)"
    if name == "power" and abs(left) > 1 and right > 33219:
        return f"Exponent too large ({right} bits)"
    label, compute = {
        "add": ("Addition", lambda: left + right),
        "sub": ("Subtraction", lambda: left - right),
        "mul": ("Multiplication", lambda: left * right),
        "div": ("Integer division", lambda: _truncated(left, right)),
        "mod": ("Modulo", lambda: left - right * _truncated(left, right)),
        "power": (
            "Exponentiation",
            lambda: left ** (right % 2 if left == -1 else right),
        ),
        "lshift": ("Left shift", lambda: left << right),
        "rshift": ("Right shift", lambda: left >> right),
        "bitor": ("Bitwise or", lambda: left | right),
        "bitand": ("Bitwise and", lambda: left & right),
        "bitxor": ("Bitwise xor", lambda: left ^ right),
    }[name]
    result = compute()
    if abs(result) > SAFE:
        return f"{label} result exceeds JavaScript safe integer range"
    return result


def _truncated(left: int, right: int) -> int:
    quotient = abs(left) // abs(right)
    return quotient if (left < 0) == (right < 0) else -quotient


@pytest.mark.parametrize(
    "name",
    ["add", "sub", "mul", "div", "mod", "power"]
    + ["lshift", "rshift", "bitor", "bitand", "bitxor"],
)
def test_int_arithmetic_is_exact_or_an_overflow_error(name: str) -> None:
    rng = random.Random(name)
    signed = [sign * edge for edge in INT_EDGES for sign in (1, -1)]
    pairs = [(left, right) for left in signed for right in signed]
    for _ in range(3000):
        bits = rng.choice((8, 27, 32, 53)), rng.choice((3, 8, 27, 32, 53))
        left, right = (rng.randint(-(2**n) + 1, 2**n - 1) for n in bits)
        pairs.append((left, right))
        # A quotient that lies next to a whole number.
        if right:
            pairs += [
                (near, right)
                for near in (left // right * right + off for off in (-1, 0, 1))
                if abs(near) <= SAFE
            ]
    if name == "power":
        # A negative exponent gives a Float.
        pairs = [(left, right) for left, right in pairs if right >= 0]
    output = run_js_runtime_script(
        f"""
        console.log(JSON.stringify({json.dumps(pairs)}.map(([left, right]) => {{
            try {{
                const result = _safe_{name}(left, right);
                return Object.is(result, -0) ? "-0" : result;
            }} catch (error) {{ return error.message; }}
        }})));
        """,
        max_collection_size=NO_LIMIT,
    )
    assert json.loads(output) == [_int_outcome(name, *pair) for pair in pairs]


def test_int_arithmetic_has_no_negative_zero_and_leaves_floats_alone() -> None:
    output = run_js_runtime_script(
        """
        const show = value => Object.is(value, -0) ? "-0" : String(value);
        console.log([
            _safe_add(-0, -0), _safe_sub(-0, 0), _safe_mul(-3, 0), _safe_div(-1, 2),
            _safe_mod(-4, 2), _safe_neg(0), _safe_power(-0, 3), _safe_lshift(-0, 2),
            _safe_bitor(-0, -0), _safe_rshift(-0, 1), _safe_bitnot(-1),
        ].map(show).join());
        console.log([
            _safe_add(0.5, 1), _safe_add(0.1, 0.2), _safe_sub(1, 0.5), _safe_mul(-0.5, 0.0),
            _safe_div(1, 0.5), _safe_mod(5.5, 2), _safe_neg(0.5), _safe_neg(Infinity),
            _safe_add(NaN, 1), _safe_power(2, 0.5), _safe_power(2, -1),
        ].map(show).join());
        for (const run of [
            () => _safe_add(2 ** 53, 1), () => _safe_mul(1e300, 2), () => _safe_neg(2 ** 53),
            () => _safe_bitnot(Number.MAX_SAFE_INTEGER), () => _safe_bitand(0.5, 1),
        ]) {
            try { console.log(run()); } catch (error) { console.log(error.message); }
        }
        """,
        max_collection_size=NO_LIMIT,
    )
    assert output.splitlines() == [
        "0,0,0,0,0,0,0,0,0,0,0",
        "1.5,0.30000000000000004,0.5,-0,2,1.5,-0.5,-Infinity,NaN,1.4142135623730951,0.5",
        "Addition operand exceeds JavaScript safe integer range",
        "Multiplication operand exceeds JavaScript safe integer range",
        "Negation operand exceeds JavaScript safe integer range",
        "Bitwise not result exceeds JavaScript safe integer range",
        "Bitwise and operand exceeds JavaScript safe integer range",
    ]
