"""A field write changes the value of one variable, and copies nothing else.

Bindings, arguments and literals share the values they are given. The copies
that keep a write from showing elsewhere are marked by
``geno.written_variables``: one level, where a written variable takes a value
and where a read of one keeps it.
"""

from dataclasses import replace
from typing import Any

import pytest

from geno import interpreter as interpreter_module
from geno.api import RunConfig, run
from geno.compiler import compile_to_python
from geno.copy_elision import CopyElisionPlan
from geno.interpreter import Interpreter
from geno.mutation_ownership import _builtin_uses
from geno.parser import parse
from geno.repl import REPL
from geno.tests.test_backend_parity import (
    HAS_NODE,
    _compiled_js_output,
    _compiled_python_output,
    _interpreter_output,
)
from geno.values import ConstructorValue

BACKENDS = [
    _interpreter_output,
    _compiled_python_output,
    pytest.param(
        _compiled_js_output,
        marks=pytest.mark.skipif(not HAS_NODE, reason="Node.js not available"),
    ),
]

TYPES = """
type P = P(x: Int, y: Int)
type W = W(p: P, n: Int)
type Shelf = Shelf(ps: List[P], n: Int)
type Node = Node(v: Int, left: Option[Node])
type Root = Root(node: Node)
type Made = Made(p: P = P(5, 6))

@untested("aliasing")
func keep(a: P) -> List[P]
    return [a]
end func

@untested("aliasing")
func same[T](value: T) -> T
    return value
end func

@untested("aliasing")
func first_of(ps: List[P]) -> P
    return ps[0]
end func
"""

# Each program with what it prints, and what every binding copying its value
# deeply would print too.
PROGRAMS = {
    "every-place-that-keeps-a-record": (
        """
    var p = P(1, 1)
    let ys = [p]
    let w = W(p, 1)
    let t = (p, 2)
    let m = {"a": p}
    let u = w with (p: p)
    let f = fn() -> p
    let q = p
    let k = keep(p)
    let o = if p.x == 1 then p else P(0, 0) end if
    let v = p |> same
    p.x = 9
    print(f"{ys} {w} {t} {m} {u} {q} {k} {o} {v} {f()}")
""",
        "[P(x: 1, y: 1)] W(p: P(x: 1, y: 1), n: 1) (P(x: 1, y: 1), 2) "
        '{"a": P(x: 1, y: 1)} W(p: P(x: 1, y: 1), n: 1) P(x: 1, y: 1) '
        "[P(x: 1, y: 1)] P(x: 1, y: 1) P(x: 1, y: 1) P(x: 9, y: 1)\n",
    ),
    "a-part-is-not-the-place-it-came-from": (
        """
    var w = W(P(1, 1), 2)
    let inner = w.p
    w.p.x = 7
    let again = w.p
    w.p.x = 8
    print(f"{inner} {again} {w}")
""",
        "P(x: 1, y: 1) P(x: 7, y: 1) W(p: P(x: 8, y: 1), n: 2)\n",
    ),
    "a-written-variable-owns-what-it-is-given": (
        """
    let first = P(1, 1)
    let ps = [first]
    var a = first
    var b = ps[0]
    var c = first_of(ps)
    var d = same(first)
    var (e, n) = (first, 2)
    var W(g, k) = W(first, 3)
    var h = P(0, 0)
    h = first
    a.x = 10
    b.x = 20
    c.x = 30
    d.x = 40
    e.x = n
    g.x = k
    h.x = 50
    var made = Made()
    made.p.x = 60
    print(f"{first} {ps} {Made()}")
    print(f"{a.x} {b.x} {c.x} {d.x} {e.x} {g.x} {h.x}")
""",
        "P(x: 1, y: 1) [P(x: 1, y: 1)] Made(p: P(x: 5, y: 6))\n10 20 30 40 2 3 50\n",
    ),
    "a-value-that-holds-the-part-it-is-stored-in": (
        """
    var r = Root(Node(1, None))
    r.node.left = Some(r.node)
    r.node.left = Some(r.node)
    print(r)
    var n = Node(1, None)
    n.left = Some(n)
    print(n)
""",
        "Root(node: Node(v: 1, left: Some(value: Node(v: 1, left: "
        "Some(value: Node(v: 1, left: None))))))\n"
        "Node(v: 1, left: Some(value: Node(v: 1, left: None)))\n",
    ),
    "code-run-for-the-value-keeps-the-part": (
        """
    var w = W(P(1, 1), 2)
    var kept = P(0, 0)
    let save = fn(a: P) do
        kept = a
        return 5
    end fn
    w.p.x = save(w.p)
    print(f"{kept} {w}")
    w.p.x = save(w.p) + w.p.x
    print(f"{kept} {w}")
""",
        "P(x: 1, y: 1) W(p: P(x: 5, y: 1), n: 2)\n"
        "P(x: 5, y: 1) W(p: P(x: 10, y: 1), n: 2)\n",
    ),
    "code-run-for-an-index-keeps-the-list": (
        """
    var s = Shelf([P(1, 1), P(2, 2)], 0)
    var kept: List[P] = []
    let pick = fn() do
        kept = s.ps
        return 1
    end fn
    s.ps[pick()].x = 9
    print(f"{kept} {s.ps}")
""",
        "[P(x: 1, y: 1), P(x: 2, y: 2)] [P(x: 1, y: 1), P(x: 9, y: 2)]\n",
    ),
    "code-run-for-the-value-writes-the-same-part": (
        """
    var s = Shelf([P(1, 1)], 0)
    let take = fn() do
        s.ps[0].y = 9
        return 5
    end fn
    s.ps[0].x = take()
    print(s)
""",
        "Shelf(ps: [P(x: 5, y: 9)], n: 0)\n",
    ),
    "code-run-for-the-value-replaces-the-record": (
        """
    var p = P(1, 1)
    var w = W(p, 0)
    let replace = fn() do
        p = P(2, 2)
        w = W(P(3, 3), 0)
        return 5
    end fn
    let old = p
    p.x = replace()
    print(f"{p} {old}")
    w.p.x = replace()
    print(w)
""",
        "P(x: 5, y: 2) P(x: 1, y: 1)\nW(p: P(x: 5, y: 3), n: 0)\n",
    ),
    "a-literal-keeps-the-value-it-read": (
        """
    var p = P(1, 1)
    let bump = fn() do
        p.x = p.x + 1
        return p.x
    end fn
    print(f"{[p, P(bump(), 0)]} {W(p, bump())} {(p, bump())}")
    for q in [p, P(0, 0)] do
        p.x = 50
        print(q)
    end for
""",
        "[P(x: 1, y: 1), P(x: 2, y: 0)] W(p: P(x: 2, y: 1), n: 3) "
        "(P(x: 3, y: 1), 4)\nP(x: 4, y: 1)\nP(x: 0, y: 0)\n",
    ),
    "a-name-for-the-whole-record-shows-writes": (
        """
    var p = P(1, 1)
    match p with
        | q ->
            let before = q
            let all = [q]
            p.x = 9
            print(f"{q} {before} {all}")
    end match
""",
        "P(x: 9, y: 1) P(x: 1, y: 1) [P(x: 1, y: 1)]\n",
    ),
    "a-captured-variable-is-copied-when-returned": (
        """
    let make = fn() do
        var p = P(1, 1)
        let bump = fn() do
            p.x = p.x + 1
            return p
        end fn
        return (p, bump)
    end fn
    let (p, bump) = make()
    let one = bump()
    let two = bump()
    print(f"{p} {one} {two}")
""",
        "P(x: 1, y: 1) P(x: 2, y: 1) P(x: 3, y: 1)\n",
    ),
    "a-loop-over-a-written-list-sees-its-slots": (
        """
    var ps = [P(1, 1), P(2, 2), P(3, 3)]
    for p in ps do
        ps[2].x = 30
        ps[0].x = 10
        print(p.x)
    end for
    print([p.x for p in ps])
""",
        "1\n2\n30\n[10, 2, 30]\n",
    ),
    "a-tuple-keeps-its-parts": (
        """
    var t = (P(1, 1), 2)
    let u = t
    let held = [t]
    t.0.x = 5
    let v = t
    t.0.x = 6
    print(f"{t} {u} {v} {held}")
""",
        "(P(x: 6, y: 1), 2) (P(x: 1, y: 1), 2) (P(x: 5, y: 1), 2) "
        "[(P(x: 1, y: 1), 2)]\n",
    ),
    "a-collection-that-changes-in-place-keeps-its-own": (
        """
    var p = P(1, 1)
    let v: Vec[P] = vec_new()
    v.push(p)
    let m: MutableMap[String, P] = mutable_map_new()
    m.set("a", p)
    var a = array_new(2, p)
    a[0] = p
    a.set(1, p)
    let s: Set[P] = set_new()
    s.add(p)
    let slot = a[0]
    p.x = 9
    a[0].y = 8
    print(f"{v.get(0)} {m.get("a")} {a} {s.contains(P(1, 1))} {slot}")
""",
        "P(x: 1, y: 1) Some(value: P(x: 1, y: 1)) "
        "Array([P(x: 1, y: 8), P(x: 1, y: 1)]) true P(x: 1, y: 1)\n",
    ),
    "a-builtin-that-only-looks-takes-no-copy": (
        """
    var ps = [P(1, 1), P(2, 2)]
    let more = ps.append(P(3, 3))
    let back = ps.reverse()
    let both = ps + ps
    ps[0].x = 9
    print(f"{ps.length()} {more[0]} {back[1]} {both[2]} {ps[0]}")
""",
        "2 P(x: 1, y: 1) P(x: 1, y: 1) P(x: 1, y: 1) P(x: 9, y: 1)\n",
    ),
    "a-write-through-a-call-result": (
        """
    let first = P(1, 1)
    let ps = [first]
    let w = W(first, 1)
    ps.head().x = 7
    print(f"{first} {ps} {w}")
""",
        "P(x: 1, y: 1) [P(x: 7, y: 1)] W(p: P(x: 1, y: 1), n: 1)\n",
    ),
}


def _program(body: str) -> str:
    return f"{TYPES}\nfunc main() -> Unit with io, mutation{body}end func\n"


@pytest.fixture(params=["shared", "copied"])
def sharing(request, monkeypatch):
    """Run a program as written, and with every binding copying deeply."""
    if request.param == "copied":
        analyze = CopyElisionPlan.__dict__["analyze"].__func__

        def copying(cls, programs):
            return replace(analyze(cls, programs), writes_change_one_variable=False)

        monkeypatch.setattr(CopyElisionPlan, "analyze", classmethod(copying))


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("name", PROGRAMS)
def test_a_write_changes_one_variable(name, backend, sharing):
    body, expected = PROGRAMS[name]
    assert backend(_program(body)) == expected


# Expressions that read ``xs``, ``p``, ``r`` or ``m`` before ``w()`` or a like
# lambda writes it, with what they give.
OPERANDS = {
    "xs + bump()": "[P(x: 1), P(x: 2), P(x: 11)]",
    "xs + [P(w())]": "[P(x: 1), P(x: 2), P(x: 11)]",
    "concat(xs, bump())": "[P(x: 1), P(x: 2), P(x: 11)]",
    "xs.append(P(w()))": "[P(x: 1), P(x: 2), P(x: 11)]",
    "xs |> concat(bump())": "[P(x: 1), P(x: 2), P(x: 11)]",
    "xs |> both(bump())": "([P(x: 1), P(x: 2)], [P(x: 11)])",
    "zip(xs, bump())": "[(P(x: 1), P(x: 11))]",
    "xs == [P(w()), P(2)]": "false",
    "xs != [P(w()), P(2)]": "true",
    "p == P(wp())": "false",
    "P(1) == p and wp() == 2 and p == P(2)": "true",
    "p in [P(wp()), P(1)]": "true",
    "P(w()) in xs": "true",
    'f"{p} {wp()} {p} {xs} {w()}"': "P(x: 1) 2 P(x: 2) [P(x: 1), P(x: 2)] 11",
    "xs[w() - 11]": "P(x: 1)",
    "xs[w() - 11].x": "1",
    "xs[w() - 11:]": "[P(x: 1), P(x: 2)]",
    "xs[0:w() - 9]": "[P(x: 1), P(x: 2)]",
    "[w(), w()][w() - 31:]": "[11, 21]",
    "range(xs[0].x, w() - 7)": "[1, 2, 3]",
    "xs.get(w() - 11)": "Some(value: P(x: 1))",
    'm[if wm() == 7 then "a" else "b" end if]': "P(x: 1)",
    'm.insert("b", P(wm()))': '{"a": P(x: 1), "b": P(x: 7)}',
    "r with (k: wr())": "R(p: P(x: 1), k: 2, n: 1)",
    "r with (k: 5, n: wr())": "R(p: P(x: 1), k: 5, n: 2)",
    "[z.x for z in xs if w() > 0]": "[1, 2]",
    "[z.x + w() * 0 for z in xs]": "[1, 2]",
    "if p == P(wp()) then 1 else 0 end if": "0",
    "match p with | P(x) when wp() < 0 -> 0 | P(x) -> x end match": "1",
    "match xs with | [a, b] when w() < 0 -> 0 | [a, b] -> a.x | _ -> 9 end match": "1",
    "(p, wp(), p)": "(P(x: 1), 2, P(x: 2))",
    "R(p, wp(), 0)": "R(p: P(x: 1), k: 2, n: 0)",
    "both(a: xs, b: bump())": "([P(x: 1), P(x: 2)], [P(x: 11)])",
    "both(b: bump(), a: xs)": "([P(x: 11), P(x: 12)], [P(x: 11)])",
}


@pytest.mark.parametrize("backend", BACKENDS)
def test_an_operand_keeps_what_it_read(backend):
    source = """
type P = P(x: Int)
type R = R(p: P, k: Int, n: Int)

@untested("operands")
func both(a: List[P], b: List[P]) -> (List[P], List[P])
    return (a, b)
end func
"""
    for number, form in enumerate(OPERANDS):
        source += f"""
@untested("operands")
func operand_{number}() -> String
    var xs = [P(1), P(2)]
    var p = P(1)
    var m = {{"a": P(1)}}
    var r = R(P(1), 1, 1)
    let w = fn() do
        xs[0].x += 10
        xs[1].x += 10
        return xs[0].x
    end fn
    let bump = fn() -> [P(w())]
    let wp = fn() do
        p.x += 1
        return p.x
    end fn
    let wm = fn() do
        m["a"].x += 1
        return 7
    end fn
    let wr = fn() do
        r.k += 1
        r.p.x += 1
        r.n += 1
        return r.k
    end fn
    return to_string({form})
end func
"""
    calls = "".join(
        f"    print(operand_{number}())\n" for number in range(len(OPERANDS))
    )
    source += f"\nfunc main() -> Unit with io, mutation\n{calls}end func\n"
    printed = dict(zip(OPERANDS, backend(source).splitlines(), strict=True))
    assert printed == OPERANDS


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_stored_key_is_the_one_that_was_read(backend):
    body = """
    var p = P(1, 1)
    let write = fn() do
        p.x += 1
        return p.x
    end fn
    var m: MutableMap[P, Int] = mutable_map_new()
    m[p] = write()
    var ps = [P(1, 1)]
    let write_first = fn() do
        ps[0].x += 1
        return 0
    end fn
    ps[write_first()].y = 5
    print(f"{m} {p} {ps}")
"""
    assert backend(_program(body)) == (
        "MutableMap({P(x: 1, y: 1): 2}) P(x: 2, y: 1) [P(x: 2, y: 5)]\n"
    )


def _main_code(source: str) -> str:
    code = compile_to_python(source)
    assert isinstance(code, str)
    return code[code.rindex("def main(") :]


def test_only_a_write_through_a_call_result_copies_deeply():
    for name, (body, _) in PROGRAMS.items():
        deep = "_geno_deepcopy(" in _main_code(_program(body))
        assert deep is (name == "a-write-through-a-call-result"), name


# A new List or Map for each builtin that returns one made from its arguments.
# The result is bound without a copy and then written, so a builtin that gave
# an argument back would show here.
MADE_BY = {
    "append": "xs.append(P(3, 3))",
    "concat": "concat(xs, [])",
    "filter": "filter(xs, fn(p) -> true)",
    "flat_map": "flat_map(xs, fn(p) -> [p])",
    "list_drop": "list_drop(xs, 0)",
    "list_filter": "list_filter(xs, fn(p) -> true)",
    "list_flatten": "list_flatten([xs])",
    "list_intersperse": "list_intersperse(list: xs, separator: P(3, 3))",
    "list_map": "list_map(xs, fn(p) -> p)",
    "list_take": "list_take(xs, 99)",
    "map": "map(xs, fn(p) -> p)",
    "map_filter_map": "map_filter_map(m, fn(k, p) -> true)",
    "map_from_entries": "map_from_entries(m.entries())",
    "map_from_list": "map_from_list(m.entries())",
    "map_insert": "map_insert(map: m, key: 0, value: m[0])",
    "map_map_values": "map_map_values(m, fn(p) -> p)",
    "map_merge": "map_merge(m, {})",
    "map_remove": "map_remove(m, 99)",
    "map_values": "map_values(m)",
    "reverse": "reverse([xs[1], xs[0]])",
    "set_at": "set_at(list: xs, index: 0, value: xs[0])",
    "slice": "slice(list: xs, start: 0, stop: 99)",
    "sort": "sort(xs, fn(p, q) -> p.x - q.x)",
    "sort_by": "sort_by(xs, fn(p) -> p.x)",
    "tail": "tail([xs[0]] + xs)",
    "take_while": "take_while(xs, fn(p) -> true)",
    "unique": "unique(xs)",
}
# These return a list of lists, of tuples or of keys, never the argument.
MADE_OF_OTHER_PARTS = {
    "enumerate",
    "list_chunk",
    "list_enumerate",
    "list_group_by",
    "list_zip",
    "map_entries",
    "map_keys",
    "zip",
}


def test_every_builtin_that_makes_a_collection_from_others_is_listed():
    uses = _builtin_uses()
    made = {name for name, use in uses.items() if use.makes_new and use.borrowed}
    assert made == set(MADE_BY) | MADE_OF_OTHER_PARTS


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_builtin_never_returns_its_argument(backend):
    body = """
    let xs = [P(1, 1), P(2, 2)]
    let m = {0: xs[0], 1: xs[1]}
"""
    for name, call in MADE_BY.items():
        body += f"""
    var r_{name} = {call}
    r_{name}[0].x = 99
    print(f"{name} {{r_{name}[0].x}} {{xs}} {{m}}")
"""
    kept = "[P(x: 1, y: 1), P(x: 2, y: 2)] {0: P(x: 1, y: 1), 1: P(x: 2, y: 2)}"
    source = _program(body)
    assert backend(source) == "".join(f"{name} 99 {kept}\n" for name in MADE_BY)
    main = _main_code(source)
    assert "_geno_unshared_part(" not in main and "_geno_deepcopy(" not in main


@pytest.mark.parametrize("backend", BACKENDS)
def test_an_element_a_builtin_returns_keeps_its_value(backend):
    source = _program("""
    var xs = [P(1, 1)]
    var m = {0: P(2, 2)}
    let read = [xs.first(), xs.get(0), list_find(xs, fn(p) -> true), m.get(0)]
    let (a, b) = (head(xs), map_get_or(map: m, key: 0, default: P(0, 0)))
    xs[0].x = 9
    m[0].x = 9
    print(f"{read.map(fn(o) -> o.unwrap().x)} {a.x} {b.x} {xs[0].x} {m[0].x}")
""")
    assert backend(source) == "[1, 1, 1, 2] 1 2 9 9\n"
    assert "_geno_unshared_part(" not in _main_code(source)


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_builtin_that_stores_a_value_keeps_its_own(backend):
    body = """
    var p = P(1, 1)
    let a = array_new(2, P(0, 0))
    a.fill(p)
    let v: Vec[P] = vec_from_list([P(0, 0)])
    v.set(0, p)
    let m: MutableMap[P, P] = mutable_map_new()
    m.set(p, p)
    p.x = 9
    print(f"{a} {v.get(0)} {m.get(P(1, 1))}")
"""
    assert backend(_program(body)) == (
        "Array([P(x: 1, y: 1), P(x: 1, y: 1)]) P(x: 1, y: 1) "
        "Some(value: P(x: 1, y: 1))\n"
    )


STORE = """
type P = P(x: Int, y: Int)
type Store = Store(items: List[P], done: List[P], n: Int)

@untested("growth")
func step(s: Store, i: Int) -> Store
    var t = s
    t.items = t.items.append(P(i, i))
    t.n = t.n + 1
    return t
end func

func main() -> Int
    var s = Store([], [], 0)
    var all: List[P] = []
    var i = 0
    while i < N do
        var p = P(i, i)
        p.x = p.x + 1
        all = append(all, p)
        s = step(s, i)
        i = i + 1
    end while
    return s.n + length(s.items) + length(all)
end func
"""


def test_building_a_store_copies_no_more_for_a_longer_one(monkeypatch):
    """Every binding copied all that the value held, so a program with one
    field write took quadratic time in the records it kept."""
    parts = []
    unshared = interpreter_module._unshared_part

    def counting(value):
        parts.append(value)
        return unshared(value)

    def no_deep_copy(value, memo=None):
        raise AssertionError("copied a whole value")

    monkeypatch.setattr(interpreter_module, "_unshared_part", counting)
    monkeypatch.setattr(interpreter_module, "copy_value", no_deep_copy)
    steps = 200
    result = run(STORE.replace("N", str(steps)), config=RunConfig(max_steps=None))
    assert result.ok and result.value_raw == 3 * steps
    assert len(parts) <= 6 * steps
    assert all(type(part) is not list for part in parts)


def test_a_compiled_store_copies_records_only():
    source = STORE.replace("N", "200")
    code = compile_to_python(source)
    assert "_geno_deepcopy(" not in code[code.index("def step(") :]
    namespace: dict[str, Any] = {"__name__": __name__}
    exec(compile(code, "<generated>", "exec"), namespace)
    parts = []
    unshared = namespace["_geno_unshared_part"]

    def counting(value):
        parts.append(type(value).__name__)
        return unshared(value)

    namespace["_geno_unshared_part"] = counting
    assert namespace["main"]() == 600
    assert len(parts) <= 6 * 200
    assert set(parts) <= {"P", "Store"}


def test_a_host_callback_cannot_change_what_the_program_shares():
    listed = ["a"]

    def request(method, url, headers, body):
        headers.append(("changed", "by the host"))
        listed.append("b")
        return ConstructorValue("Err", {"error": "offline"})

    source = """
func main() -> String with fs, http
    let headers = [("k", "v")]
    let same = headers
    let names = fs_list_dir(".").unwrap()
    let sent = http_request(method: "GET", url: "u", headers: headers, body: "")
    return f"{headers} {same} {names}"
end func
"""
    result = run(
        source,
        config=RunConfig(
            capabilities={"fs", "http"},
            host_callbacks={
                "http_request": request,
                "fs_list_dir": lambda _: ConstructorValue("Ok", {"value": listed}),
            },
        ),
    )
    assert result.ok, result.diagnostics
    assert listed == ["a", "b"]
    assert result.value_raw == '[("k", "v")] [("k", "v")] ["a"]'


def test_a_host_call_shares_neither_its_arguments_nor_its_result():
    program = parse("""
func hold(xs: List[Int]) -> () -> List[Int]
    let ys = xs
    return fn() -> ys
end func
""")
    interpreter = Interpreter(check_examples=False)
    interpreter.run(program)
    passed = [1, 2]
    held = interpreter.call_function(interpreter.global_env.lookup("hold"), [passed])
    passed.append(3)
    given = interpreter.call_function(held, [])
    given.append(4)
    assert interpreter.call_function(held, []) == [1, 2]


def test_the_repl_copies_for_a_function_of_an_earlier_input(capsys):
    """Each input is analyzed alone, and a later one has no write of its own."""
    repl = REPL()
    repl._execute("type P = P(x: Int)")
    repl._execute("""\
func change(ps: List[P]) -> Int
    example [P(1)] -> 7
    ps.head().x = 7
    return ps[0].x
end func""")
    repl._execute("""\
func changed_copy(p: P) -> Int
    example P(1) -> 1
    let same = [p]
    let seven = change(same)
    return p.x
end func""")
    repl._execute("changed_copy(P(3))")
    assert capsys.readouterr().out.endswith("=> 3\n")
