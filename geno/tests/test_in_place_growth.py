"""``xs = xs + [e]`` and its like add to the collection when nothing else holds it.

The value semantics stay: a list or map that something else may hold is copied
first, as the interpreter always does, which makes it the reference here.
"""

from __future__ import annotations

import re
import sys

import pytest

from geno.compiler import compile_to_python
from geno.js_compiler import compile_to_js
from geno.mutation_ownership import _builtin_uses
from geno.tests._script_runner import run_node_code, run_python_code
from geno.tests.test_backend_parity import (
    HAS_NODE,
    _compiled_js_output,
    _compiled_python_output,
    _interpreter_output,
)

BACKENDS = [
    _interpreter_output,
    _compiled_python_output,
    pytest.param(
        _compiled_js_output,
        marks=pytest.mark.skipif(not HAS_NODE, reason="Node.js not available"),
    ),
]

# An assignment that changes the collection, for a list and for a map.
LIST_FORMS = {
    "xs = append(xs, 2)": "[1, 2]",
    "xs = xs.append(2)": "[1, 2]",
    "xs = xs + [2]": "[1, 2]",
    "xs += [2]": "[1, 2]",
    "xs = concat(xs, [2])": "[1, 2]",
    "xs = xs.concat([2])": "[1, 2]",
    "xs += [2, 3]": "[1, 2, 3]",
    "xs = xs + xs.reverse()": "[1, 1]",
    "xs += []": "[1]",
}
MAP_FORMS = {
    'm = m.insert("b", 2)': '{"a": 1, "b": 2}',
    'm = map_insert(map: m, key: "b", value: 2)': '{"a": 1, "b": 2}',
    'm = m.insert("a", m["a"] + 1)': '{"a": 2}',
}
FORMS = [("xs: List[Int] = [1]", form, grown) for form, grown in LIST_FORMS.items()]
FORMS += [
    ('m: Map[String, Int] = {"a": 1}', form, grown) for form, grown in MAP_FORMS.items()
]


def _numbered(text: str, number: int) -> str:
    """*text* with its own variables: a name declared twice is not analysed."""
    return re.sub(r"\b(xs|m|rows|turns|old|read|kept|slots)\b", rf"\g<1>{number}", text)


HELPERS = """
@untested("growing")
func same[T](value: T) -> T
    return value
end func
"""


def _growths(source: str) -> list[int]:
    """How many changes in place compiled Python and JavaScript make."""
    python = compile_to_python(source)
    javascript = compile_to_js(source)
    assert isinstance(python, str) and isinstance(javascript, str)
    python_main = re.findall(r"^def main\(.*?(?=^\S)", python, re.M | re.S)[-1]
    js_main = re.findall(r"^function main\(.*?^}", javascript, re.M | re.S)[-1]
    grows = r"^ *\w+\.(?:append|extend)\(|^ *\w+\[\w+\] = "
    js_grows = r"^ *(?:for \(.*\) )?\w+\.push\(|^ *_mapSet\("
    return [
        len(re.findall(grows, python_main, re.M)),
        len(re.findall(js_grows, js_main, re.M)),
    ]


def _main(body: str, types: str = HELPERS) -> str:
    return f"{types}\nfunc main() -> Unit with io, mutation\n{body}\nend func\n"


@pytest.mark.parametrize("backend", BACKENDS)
def test_every_form_adds_to_the_collection(backend):
    body, expected = "", ""
    for number, (declared, form, grown) in enumerate(FORMS):
        name = declared.split(":")[0]
        body += _numbered(
            f"""
    var {declared}
    {form}
    print({name})
""",
            number,
        )
        expected += f"{grown}\n"
    source = _main(body)
    assert backend(source) == expected
    assert _growths(source) == [len(FORMS)] * 2


# Each statement makes something else hold the value of the variable.
KEPT_BY = {
    "a binding": "let old = {0}",
    "a variable": "var old = {0}",
    "a list": "let kept = [{0}]\n    let old = kept[0]",
    "a tuple": "let (old, _one) = ({0}, 1)",
    "an Option": "let old = Some({0}).unwrap()",
    "a function": "let old = same({0})",
    "a closure's result": "let read = fn() -> {0}\n    let old = read()",
    "a branch": "let old = if true then {0} else {0} end if",
    "a pattern": "let old = match {0} with | whole -> whole end match",
    "an Array": "let slots = array_from_list([{0}])\n    let old = slots[0]",
}


@pytest.mark.parametrize("backend", BACKENDS)
def test_what_something_else_holds_does_not_grow(backend):
    body, expected = "", ""
    for keeps in KEPT_BY.values():
        for declared, form, grown in FORMS:
            name, start = declared.split(":")[0], declared.split("= ")[1]
            body += _numbered(
                f"""
    var {declared}
    {keeps.format(name)}
    {form}
    print(f"{{old}} {{{name}}}")
""",
                len(body),
            )
            expected += f"{start} {grown}\n"
    assert backend(_main(body)) == expected


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize(
    ("declared", "form"), [pytest.param(*form[:2], id=form[1]) for form in FORMS]
)
def test_a_value_kept_later_in_a_loop_does_not_grow(backend, declared, form):
    name, start = declared.split(":")[0], declared.split("= ")[1]
    source = _main(f"""
    var {declared}
    var kept = [{name}]
    for i in range(0, 3) do
        for _turn in [0] do
            {form}
        end for
        kept += [{name}]
        kept = kept.append({name})
    end for
    print(kept[0])
    print(kept[1] == kept[2])
    print([length(to_string(held)) for held in kept])
""")
    printed = backend(source)
    assert printed.startswith(f"{start}\ntrue\n")
    assert printed == _interpreter_output(source)
    assert _growths(source) == [2, 2]  # only ``kept`` itself


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_loop_reads_the_list_it_started_with(backend):
    source = _main("""
    var xs = [1, 2]
    for x in xs do
        xs += [x + 10]
    end for
    print(xs)
    var ys = [1, 2]
    for (i, y) in ys.enumerate() do
        ys = ys + [y * i]
    end for
    print(ys)
    var m = {"a": 1, "b": 2}
    for (key, value) in m.entries() do
        m = m.insert(key + key, value)
    end for
    print(m)
""")
    assert backend(source) == (
        '[1, 2, 11, 12]\n[1, 2, 0, 2]\n{"a": 1, "b": 2, "aa": 1, "bb": 2}\n'
    )


@pytest.mark.parametrize("backend", BACKENDS)
def test_reading_a_collection_does_not_stop_it_growing(backend):
    """The usual loops: count words, collect unique values, stop early."""
    source = _main(
        """
    let words = ["b", "a", "b", "c", "b"]
    let empty: Map[String, Int] = {}
    var counts: Map[String, Int] = {}
    var unique_words: List[String] = []
    var groups: Map[Int, List[String]] = {}
    for word in words do
        counts = counts.insert(word, counts.get(word).unwrap_or(0) + 1)
        match counts.get(word) with
            | Some(1) -> unique_words += [word]
            | _ -> print(f"{word} again: {counts}")
        end match
        if not (word in unique_words) then
            unique_words = unique_words + [word]
        end if
        let size = map_get_or(map: groups, key: 0, default: []).length()
        groups = groups.insert(size % 2, [word])
    end for
    print(f"{unique_words} {unique_words.last()} {counts == empty} {groups}")
    print(until(3))
    print(until(1))
""",
        """
@untested("growing")
func until(stop: Int) -> List[Int]
    var xs: List[Int] = []
    for i in range(0, 5) do
        if i == stop then return xs end if
        xs += [i]
    end for
    return xs
end func
""",
    )
    assert backend(source) == (
        'b again: {"b": 2, "a": 1}\nb again: {"b": 3, "a": 1, "c": 1}\n'
        '["b", "a", "c"] Some(value: "c") false {0: ["b"], 1: ["b"]}\n'
        "[0, 1, 2]\n[0]\n"
    )
    assert _growths(source) == [4, 4]
    python, javascript = compile_to_python(source), compile_to_js(source)
    assert "xs.extend(" in python and "xs.push(" in javascript


@pytest.mark.parametrize("backend", BACKENDS)
def test_records_in_a_collection_keep_their_values(backend):
    source = _main(
        """
    var p = P(1)
    var xs: List[P] = []
    var m: Map[String, P] = {}
    for i in range(0, 2) do
        xs += [p]
        m = m.insert(to_string(i), p)
        p.x += 1
        xs[0].x += 10
        m["0"].x += 100
    end for
    print(f"{p} {xs} {m}")
""",
        "type P = P(x: Int)",
    )
    assert backend(source) == (
        'P(x: 3) [P(x: 21), P(x: 2)] {"0": P(x: 201), "1": P(x: 2)}\n'
    )
    assert _growths(source) == [2, 2]


@pytest.mark.parametrize("backend", BACKENDS)
def test_ints_added_to_floats_are_widened(backend):
    source = _main("""
    var xs: List[Float] = []
    var m: Map[String, Float] = {}
    for i in range(0, 2) do
        xs = xs + [i]
        xs += [3]
        xs = xs.append(i)
        m = m.insert(to_string(i), i)
    end for
    print(f"{xs} {m}")
""")
    assert backend(source) == ('[0.0, 3.0, 0.0, 1.0, 3.0, 1.0] {"0": 0.0, "1": 1.0}\n')
    assert _growths(source) == [4, 4]


# A call of every builtin that is given a List or Map. ``xs`` and ``m`` grow
# after each one, so a builtin that kept or returned its argument, or read it
# later, would change its result.
TAKES = {
    "all": "all(xs, fn(x) -> x > 0)",
    "append": "xs.append(3)",
    "array_from_list": "array_from_list(xs)",
    "bytes_from_list": "bytes_from_list(xs)",
    "concat": "concat(xs, xs)",
    "contains": "contains(xs, 9)",
    "count": "count(xs, fn(x) -> x > 0)",
    "enumerate": "enumerate(xs)",
    "filter": "filter(xs, fn(x) -> true)",
    "flat_map": "flat_map(xs, fn(x) -> [x])",
    "float_sum": "float_sum(fs)",
    "fold": "fold(list: xs, initial: [0], reducer: fn(a, x) -> [x])",
    "head": "head(rows)",
    "is_empty": "is_empty(xs)",
    "join": 'join(ws, "-")',
    "length": "length(xs)",
    "list_all": "list_all(xs, fn(x) -> x > 0)",
    "list_any": "list_any(xs, fn(x) -> x > 0)",
    "list_chunk": "list_chunk(xs, 99)",
    "list_drop": "list_drop(xs, 0)",
    "list_enumerate": "list_enumerate(xs)",
    "list_filter": "list_filter(xs, fn(x) -> true)",
    "list_find": "list_find(rows, fn(r) -> true)",
    "list_find_index": "list_find_index(xs, fn(x) -> true)",
    "list_first": "list_first(rows)",
    "list_flatten": "list_flatten(rows)",
    "list_fold_right": "list_fold_right(list: xs, init: [0], f: fn(x, a) -> [x])",
    "list_get": "list_get(rows, 0)",
    "list_group_by": "list_group_by(xs, fn(x) -> 1)",
    "list_index_of": "list_index_of(xs, 1)",
    "list_intersperse": "list_intersperse(list: xs, separator: 0)",
    "list_last": "list_last(rows)",
    "list_length": "list_length(xs)",
    "list_map": "list_map(xs, fn(x) -> x)",
    "list_max": "list_max(xs)",
    "list_min": "list_min(xs)",
    "list_take": "list_take(xs, 99)",
    "list_zip": "list_zip(xs, xs)",
    "map": "map(xs, fn(x) -> x)",
    "map_contains_key": "map_contains_key(m, 9)",
    "map_entries": "map_entries(m)",
    "map_filter_map": "map_filter_map(m, fn(k, v) -> true)",
    "map_from_entries": "map_from_entries(zip(xs, xs))",
    "map_from_list": "map_from_list(zip(xs, xs))",
    "map_get": "map_get(m, 1)",
    "map_get_or": "map_get_or(map: m, key: 1, default: 2)",
    "map_insert": "map_insert(map: m, key: 1, value: 1)",
    "map_is_empty": "map_is_empty(m)",
    "map_keys": "map_keys(m)",
    "map_map_values": "map_map_values(m, fn(v) -> v)",
    "map_merge": "map_merge(m, m)",
    "map_remove": "map_remove(m, 99)",
    "map_size": "map_size(m)",
    "map_values": "map_values(m)",
    "reverse": "reverse(xs)",
    "set_at": "set_at(list: xs, index: 0, value: 1)",
    "set_from_list": "set_from_list(xs)",
    "slice": "slice(list: xs, start: 0, stop: 99)",
    "sort": "sort(xs, fn(x, y) -> x - y)",
    "sort_by": "sort_by(xs, fn(x) -> x)",
    "string_join": 'string_join(ws, "-")',
    "sum": "sum(xs)",
    "tail": "tail(xs)",
    "take_while": "take_while(xs, fn(x) -> true)",
    "unique": "unique(xs)",
    "vec_from_list": "vec_from_list(xs)",
    "zip": "zip(xs, xs)",
}
# These pass the list to the host, or write it into a text.
OTHERS = {"format", "http_request", "http_respond", "spawn", "spawn_with_input"}


def test_every_builtin_that_takes_a_collection_is_listed():
    taking = {name for name, use in _builtin_uses().items() if use.collections}
    assert taking == set(TAKES) | OTHERS


@pytest.mark.parametrize("backend", BACKENDS)
def test_no_builtin_holds_the_collection_it_is_given(backend):
    grow = """
    xs += [0]
    m = m.insert(1, 0)
    m = m.insert(99, 0)
    fs += [1.0]
    ws += ["w"]
    rows += [[5]]
"""
    body = """
    var xs = [1, 2]
    var m = {1: 1}
    var fs = [1.0]
    var ws = ["v"]
    var rows = [[1], [2]]
"""
    for name, call in TAKES.items():
        body += f"""
    let r_{name} = {call}
    let t_{name} = to_string(r_{name})
{grow}    if t_{name} != to_string(r_{name}) then
        print("{name}")
    end if
"""
    source = _main(body)
    assert backend(source) == ""
    assert _growths(source) == [6 * len(TAKES)] * 2


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_loop_over_what_a_builtin_returns_ends(backend):
    """What it returns is complete before the collection grows."""
    lists = [
        name
        for name, use in _builtin_uses().items()
        if name in TAKES and use.makes_new and not name.startswith("map_")
    ]
    lists += ["map_entries", "map_keys", "map_values"]
    body = ""
    for number, name in enumerate(lists):
        body += _numbered(
            f"""
    var xs = [1, 2]
    var m = {{1: 1, 2: 2}}
    var rows = [[1], [2]]
    var turns = 0
    for _turn in {TAKES[name]} do
        xs += [turns]
        m = m.insert(turns + 10, turns)
        rows += [[turns]]
        turns += 1
        if turns > 20 then break end if
    end for
    print(f"{name} {{turns <= 20}} {{length(xs)}}")
""",
            number,
        )
    source = _main(body)
    printed = backend(source)
    assert "false" not in printed
    assert printed == _interpreter_output(source)
    assert _growths(source) == [3 * len(lists)] * 2


@pytest.mark.parametrize(
    ("declared", "form", "message"),
    [
        ("xs = [1, 2]", "xs = xs + [3]", "List size exceeds limit (3 > 2)"),
        ("xs = [1]", "xs += [2, 3]", "List size exceeds limit (3 > 2)"),
        ("xs = [1, 2]", "xs = concat(xs, [3])", "List size exceeds limit (3 > 2)"),
        ("xs = [1, 2]", "xs = xs + [1 / 0]", "Division by zero"),
        ("m = {1: 1, 2: 2}", "m = m.insert(3, 3)", "Map size exceeds limit (3 > 2)"),
        ("m = {1: 1, 2: 2}", "m = m.insert(3, 1 / 0)", "Division by zero"),
        ("m = {1: 1, 2: 2}", "m = m.insert(1 / 0, 3)", "Division by zero"),
        ("m = {1: 1, 2: 2}", "m = m.insert(2, 3)", None),
    ],
)
def test_the_size_is_checked_after_the_operands(declared, form, message):
    source = f"func main() -> Unit\n    var {declared}\n    {form}\nend func\n"
    assert _growths(source) == [1, 1]
    limit = "GENO_MAX_COLLECTION_SIZE = 2"
    results = [
        run_python_code(
            f"_{limit}\n{compile_to_python(source)}", python_executable=sys.executable
        )
    ]
    if HAS_NODE:
        results.append(run_node_code(f"globalThis.__{limit};\n{compile_to_js(source)}"))
    for result in results:
        if message is None:
            assert result.returncode == 0, result.stderr
            continue
        assert result.returncode == 1
        assert message in result.stderr
        assert ":3:" in result.stderr  # the line of the assignment
