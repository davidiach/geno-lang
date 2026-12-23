"""Values print the same on JS, whose numbers and arrays carry no Geno type.

A JavaScript number does not say whether it is an Int or a Float, nor an array
whether it is a List or a tuple, so the backend formats by static type (#141).
"""

from __future__ import annotations

import pytest

from geno.tests.test_backend_parity import (
    HAS_NODE,
    _assert_expected_backend_outputs,
    _compiled_js_output,
    _compiled_python_output,
    _interpreter_output,
)

SOURCE = """
type Node = Node(v: Float, kids: List[Node], t: (Float, Int))

func main() -> Unit
    print(JsonFloat(5.0))
    print(JsonObject([("a", JsonFloat(2.0)), ("b", JsonArray([JsonFloat(-0.0), JsonString("s"), JsonInt(3), JsonBool(true), JsonNull]))]))
    print(json_parse("[1.0, {\\"k\\": 2.5}]"))
    print(to_string(Some(JsonFloat(1.0))))
    print(f"{JsonFloat(4.0)}")
    print([JsonFloat(3.0)])
    let leaf = Node(2.0, [], (1.0, 2))
    let t = Node(1.0, [leaf], (3.0, 4))
    print(t)
    print(t with (v: 9.0))
    let copied = [t]
    print(copied[0])
    print(HttpResponse(200, "ok", [("a", "b")]))
    print(HttpRequest("GET", "/x", "q=1", [("h", "v")], "body"))
    return ()
end func
"""


@pytest.mark.skipif(not HAS_NODE, reason="Node.js not available")
def test_builtin_and_copied_values_print_identically() -> None:
    interp = _interpreter_output(SOURCE)
    _assert_expected_backend_outputs(
        label="JS formatting of built-in and copied values",
        context=SOURCE,
        expected=interp,
        interp_out=interp,
        py_out=_compiled_python_output(SOURCE),
        js_out=_compiled_js_output(SOURCE),
    )
    assert "JsonFloat(value: 5.0)" in interp
    assert "JsonFloat(value: -0.0)" in interp
    assert 'headers: [("a", "b")]' in interp


_SHOW = """@untested("t")
func show[T](x: T) -> String
    return to_string(x)
end func
"""

FORMATTING_PROGRAMS = [
    pytest.param(
        """type L[T] = Nil | Cons(h: T, t: L[T])
func main() -> Unit
    let xs = Cons(1.0, Cons(2.0, Cons(3.0, Nil)))
    print(xs)
    print([xs])
    print(to_string(xs))
    print(Cons((1, 2), Cons((3, 4), Cons((5, 6), Nil))))
end func
""",
        "Cons(h: 1.0, t: Cons(h: 2.0, t: Cons(h: 3.0, t: Nil)))\n"
        "[Cons(h: 1.0, t: Cons(h: 2.0, t: Cons(h: 3.0, t: Nil)))]\n"
        "Cons(h: 1.0, t: Cons(h: 2.0, t: Cons(h: 3.0, t: Nil)))\n"
        "Cons(h: (1, 2), t: Cons(h: (3, 4), t: Cons(h: (5, 6), t: Nil)))\n",
        id="recursive_generic_type",
    ),
    pytest.param(
        _SHOW
        + """type Box[T] = Box(v: T)
@untested("t")
func wrapped[T](x: T) -> String
    return show([(x, x)]) + f" {x}"
end func
func main() -> Unit
    print(show((1, 2)))
    print(show([Some((1, "a"))]))
    print(show({(1, 2): Box((3, 4))}))
    print(wrapped(1))
    let f: ((Int, Int)) -> String = show
    print(f((5, 6)))
end func
""",
        "(1, 2)\n"
        '[Some(value: (1, "a"))]\n'
        "{(1, 2): Box(v: (3, 4))}\n"
        "[(1, 1)] 1\n"
        "(5, 6)\n",
        id="tuple_through_a_type_parameter",
    ),
    pytest.param(
        # Types that differ only where no Float or tuple is share a copy.
        """func show[T](x: T) -> String
    example 1 -> "1"
    return to_string(x)
end func
func pair[A, B](a: A, b: B) -> String
    example 1, 2 -> "(1, 2)"
    return show((a, b))
end func
func main() -> Unit
    print(pair(1, ([1], [2])))
    print(pair(1, (1, "a")))
    print(pair(1, (Some(1), {"k": 1})))
    print(pair(1.0, [1]))
    print(pair(1.0, "a"))
end func
""",
        "(1, ([1], [2]))\n"
        '(1, (1, "a"))\n'
        '(1, (Some(value: 1), {"k": 1}))\n'
        "(1.0, [1])\n"
        '(1.0, "a")\n',
        id="types_that_share_a_copy",
    ),
    pytest.param(
        # Each of the calls in `main` recurs at ever larger types.
        """@untested("t")
func grow[A, B](a: A, b: B, n: Int) -> String
    if n == 0 then
        return f"{a} {b}"
    end if
    return grow(a: b, b: (a, n), n: n - 1)
end func
func main() -> Unit
    print(grow(a: 1, b: "x", n: 3))
    print(grow(a: 1.0, b: [1], n: 3))
    print(grow(a: [1], b: 1.0, n: 3))
end func
""",
        '("x", 2) ((1, 3), 1)\n([1], 2) ((1.0, 3), 1)\n(1.0, 2) (([1], 3), 1)\n',
        id="several_growing_recursions",
    ),
    pytest.param(
        # Each call instantiates itself at a larger type, which names the
        # function's own type parameters again.
        """@untested("t")
func grow[A, B](a: A, b: B, n: Int) -> String
    if n == 0 then
        return f"{a} / {b} / {[a]}"
    end if
    return grow(a: (b, 1.0), b: a, n: n - 1)
end func
@untested("t")
func double[T](x: T, n: Int) -> Int
    if n == 0 then
        return 1
    end if
    return double((x, x), n - 1)
end func
func main() -> Unit
    print(grow(a: 1, b: "x", n: 1))
    print(grow(a: 1, b: "x", n: 3))
    print(double(1.0, 12))
end func
""",
        '("x", 1.0) / 1 / [("x", 1.0)]\n'
        '(("x", 1.0), 1.0) / (1, 1.0) / [(("x", 1.0), 1.0)]\n'
        "1\n",
        id="polymorphic_recursion",
    ),
    pytest.param(
        """type Handler = Handler(show: (Float) -> String)
@untested("t")
func ap[T](f: (T) -> String, x: T) -> String
    return f(x)
end func
@untested("t")
func all[T](xs: List[T]) -> List[String]
    return xs |> map(_, to_string)
end func
@untested("t")
func pick() -> (Float) -> String
    return to_string
end func
func main() -> Unit
    let f: (Float) -> String = to_string
    print(f(1.0))
    let p: (Float) -> Unit with io = print
    p(1.0)
    print([1.0, 10.0] |> map(_, to_string))
    print(all([(1, 2)]))
    print(ap(to_string, 2.0))
    print(ap(json_to_string, [2.0]))
    print(Handler(to_string).show(3.0))
    let table: Map[String, ((Int, Int)) -> String] = {"a": to_string}
    print(table["a"]((1, 2)))
    print(pick()(4.0))
end func
""",
        '1.0\n1.0\n["1.0", "10.0"]\n["(1, 2)"]\n2.0\n[2.0]\n3.0\n(1, 2)\n4.0\n',
        id="formatter_as_a_value",
    ),
    pytest.param(
        """func main() -> Unit
    2.0 |> print
    print(2.0 |> to_string)
    print([2.0] |> map(_, fn(x: Float) -> x * 2.0) |> to_string)
    print((1, 2) |> to_string)
    print(2.0 |> json_to_string)
end func
""",
        "2.0\n2.0\n[4.0]\n(1, 2)\n2.0\n",
        id="formatter_as_a_pipeline_stage",
    ),
    pytest.param(
        """type Tree = Leaf(v: Float) | Node(l: Tree, r: Tree)
type Reading = Reading(at: Float, n: Int)
@untested("t")
func js[T](x: T) -> String
    return json_to_string(x)
end func
func main() -> Unit
    print(json_to_string(Node(Leaf(2.0), Leaf(0.5))))
    print(json_to_string([Some(Reading(3.0, 4))]))
    print(js(Reading(3.0, 4)))
    print(js([(1.0, Reading(3.0, 4))]))
    print(json_to_string(set_from_list([(1, 2.0)])))
end func
""",
        '{"_tag":"Node","l":{"_tag":"Leaf","v":2.0},"r":{"_tag":"Leaf","v":0.5}}\n'
        '[{"_tag":"Reading","at":3.0,"n":4}]\n'
        '{"_tag":"Reading","at":3.0,"n":4}\n'
        '[[1.0,{"_tag":"Reading","at":3.0,"n":4}]]\n'
        '"Set({(1, 2.0)})"\n',
        id="json_float_fields",
    ),
    pytest.param(
        """type S = Dot | Sq(w: Float)
type R = R(name: String)
func main() -> Unit
    print(json_to_string({(1, 2): 1.0, (1, 3): 2.0}))
    print(json_to_string({Dot: 1, Sq(1.0): 2}))
    print(json_to_string({("a'b", true): 1}))
    print(json_to_string({R("x"): 1}))
    print(json_to_string({Some("x"): 1, None: 2}))
    print(json_to_string({((), 1): 1}))
    print(json_to_string({true: 1}))
    print(json_to_string({1.0: 1}))
end func
""",
        '{"(1, 2)":1.0,"(1, 3)":2.0}\n'
        '{"Dot":1,"Sq(w: 1.0)":2}\n'
        '{"(\\"a\'b\\", true)":1}\n'
        '{"R(name: \\"x\\")":1}\n'
        '{"Some(value: \\"x\\")":1,"None":2}\n'
        '{"((), 1)":1}\n'
        '{"True":1}\n'
        '{"1.0":1}\n',
        id="json_map_keys",
    ),
    pytest.param(
        """type Rule = Rule(check: (Int) -> Int)
@untested("t")
func foo(x: Int) -> Int
    return x
end func
func main() -> Unit
    let add_one = fn(x: Int) -> x + 1
    let floor_it: (Float) -> Int = floor
    print(foo)
    print([foo, add_one])
    print(to_string(floor_it))
    print(f"{foo}")
    print(Rule(foo))
    print(json_to_string([foo]))
end func
""",
        "<function>\n[<function>, <function>]\n<function>\n<function>\n"
        'Rule(check: <function>)\n["<function>"]\n',
        id="function_values",
    ),
    pytest.param(
        """type Job = Job(done: Async[Unit], rate: Async[Float])
async func one() -> Int
    return 1
end func
async func half() -> Float
    return 0.5
end func
async func nothing() -> Unit
    return ()
end func
async func later() -> Async[Int]
    return one()
end func
@untested("t")
func show[T](x: T) -> String
    return to_string(x)
end func
async func main() -> Unit
    let a = one()
    print(a)
    print(half())
    print(nothing())
    print([half(), half()])
    print((a, 1.0))
    print(Some(a))
    print(Job(nothing(), half()))
    print(to_string(half()))
    print(show([a]))
    print(f"{a} {half()} {nothing()} {[a]} {Job(nothing(), half())}")
    print(list_map([half()], to_string))
    print(json_to_string({"a": a, "b": half()}))
    print(await a)
    print(a)
    print(await later())
end func
""",
        "<async>\n<async>\n<async>\n[<async>, <async>]\n(<async>, 1.0)\n"
        "Some(value: <async>)\nJob(done: <async>, rate: <async>)\n"
        "<async>\n[<async>]\n"
        "<async> <async> <async> [<async>] Job(done: <async>, rate: <async>)\n"
        '["<async>"]\n{"a":"<async>","b":"<async>"}\n'
        "1\n<async>\n<async>\n",
        id="async_values",
    ),
]


@pytest.mark.skipif(not HAS_NODE, reason="Node.js not available")
@pytest.mark.parametrize(("source", "expected"), FORMATTING_PROGRAMS)
def test_values_print_by_static_type(source: str, expected: str) -> None:
    _assert_expected_backend_outputs(
        label="formatting by static type",
        context=source,
        expected=expected,
        interp_out=_interpreter_output(source),
        py_out=_compiled_python_output(source),
        js_out=_compiled_js_output(source),
    )
