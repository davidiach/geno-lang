"""Compiled JavaScript does not pay for a whole collection per operation.

Each test counts the runtime's own steps, so a slow or shared machine cannot
fail it: the count for ``2 * n`` operations must stay close to twice the count
for ``n``, where the whole-collection cost would make it four times or more.
"""

import json

import pytest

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
