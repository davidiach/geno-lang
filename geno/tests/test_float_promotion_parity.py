"""A value typed Float is a Float on every backend (#137)."""

from __future__ import annotations

import pytest

from geno.api import RunConfig, run
from geno.float_promotion import float_shape, promotion_shape
from geno.tests.test_backend_parity import (
    HAS_NODE,
    _assert_expected_backend_outputs,
    _compiled_js_output,
    _compiled_python_output,
    _interpreter_output,
)
from geno.types import (
    FloatType,
    IntType,
    ListType,
    OptionType,
    ResultType,
    StringType,
    TupleType,
)

SOURCE = """
func mk(n: Int) -> Option[Float]
    example 1 -> Some(1.0)
    return Some(n)
end func

func ok(n: Int) -> Result[Float, String]
    example 1 -> Ok(1.0)
    return Ok(n)
end func

func pair(n: Int) -> (Float, Int)
    example 1 -> (1.0, 1)
    return (n, n)
end func

func main() -> Unit
    let direct: List[Float] = [7]
    let ints: List[Int] = [7]
    let aliased: List[Float] = ints
    var nested: List[List[Float]] = [ints]
    nested = [ints, ints]
    let f: (Int) -> Float = fn(x: Int) -> x
    let g: Float = f(7)
    print(direct)
    print(aliased)
    print(nested)
    print(f(7))
    print(g)
    print(direct == aliased)
    print(mk(4))
    print(ok(5))
    print(pair(6))
    for x: Float in [1, 2] do
        print(x)
    end for
    for y: Float in ints do
        print(y)
    end for
    print(max(3, 2.5))
    print(max(2.5, 3))
    print(max(3, 4))
    print(math_max(3, 2.5))
    print(math_min(2, 2.5))
    return ()
end func
"""

EXPECTED = (
    "[7.0]\n[7.0]\n[[7.0], [7.0]]\n7.0\n7.0\ntrue\n"
    "Some(value: 4.0)\nOk(value: 5.0)\n(6.0, 6)\n"
    "1.0\n2.0\n7.0\n3.0\n3.0\n4\n3.0\n2.0\n"
)


@pytest.mark.skipif(not HAS_NODE, reason="Node.js not available")
def test_float_typed_values_print_as_floats_on_every_backend() -> None:
    _assert_expected_backend_outputs(
        label="Int in a Float slot",
        context=SOURCE,
        expected=EXPECTED,
        interp_out=_interpreter_output(SOURCE),
        py_out=_compiled_python_output(SOURCE),
        js_out=_compiled_js_output(SOURCE),
    )


@pytest.mark.parametrize(
    ("expected", "shape"),
    [
        (IntType(), None),
        (FloatType(), "F"),
        (ListType(IntType()), None),
        (ListType(ListType(FloatType())), ("L", ("L", "F"))),
        (OptionType(FloatType()), ("O", "F")),
        (ResultType(StringType(), FloatType()), ("R", None, "F")),
        (TupleType((FloatType(), IntType())), ("T", ("F", None))),
    ],
)
def test_float_shape(expected, shape) -> None:
    assert float_shape(expected) == shape


BOUNDARY_SOURCE = """
func show(xs: List[Float]) -> String
    example [1.0] -> "[1.0]"
    return to_string(xs)
end func

func half(x: Float) -> String
    example 1.0 -> "1.0"
    return to_string(x)
end func

func named3(a: Float, b: Int, c: Float = 2) -> String
    example 1.0, 1, 2.0 -> "1.0 1 2.0"
    return to_string(a) + " " + to_string(b) + " " + to_string(c)
end func

func main() -> Unit
    let ints: List[Int] = [7]
    print(show(ints))
    let n: Int = 3
    print(half(n))
    print(named3(a: n, b: n))
    print(named3(c: n, b: n, a: n))
    let f: (Int) -> Float = fn(x: Int) do
        return x
    end fn
    print(f(7))
    let p: (Int, Int) = (7, 8)
    let (x, y): (Float, Int) = p
    print(x)
end func
"""

BOUNDARY_EXPECTED = "[7.0]\n3.0\n3.0 3 2.0\n3.0 3 3.0\n7.0\n7.0\n"


@pytest.mark.skipif(not HAS_NODE, reason="Node.js not available")
def test_arguments_block_lambdas_and_destructuring_promote() -> None:
    """Float parameters (positional, named, default), block-lambda returns
    and tuple destructuring widen an existing Int value."""
    _assert_expected_backend_outputs(
        label="Float boundaries",
        context=BOUNDARY_SOURCE,
        expected=BOUNDARY_EXPECTED,
        interp_out=_interpreter_output(BOUNDARY_SOURCE),
        py_out=_compiled_python_output(BOUNDARY_SOURCE),
        js_out=_compiled_js_output(BOUNDARY_SOURCE),
    )


@pytest.mark.parametrize(
    ("expected", "actual", "shape"),
    [
        (ListType(FloatType()), ListType(FloatType()), None),
        (ListType(FloatType()), ListType(IntType()), ("L", "F")),
        (
            TupleType([FloatType(), FloatType()]),
            TupleType([FloatType(), IntType()]),
            ("T", (None, "F")),
        ),
        (OptionType(FloatType()), None, ("O", "F")),
    ],
)
def test_promotion_shape_skips_values_already_float(expected, actual, shape) -> None:
    assert promotion_shape(expected, actual) == shape


def test_float_argument_is_not_rewrapped() -> None:
    from geno.compiler import compile_to_python

    code = compile_to_python(
        "func total(xs: List[Float]) -> Float\n"
        "    example [1.0] -> 1.0\n"
        "    return xs[0]\n"
        "end func\n"
        "\n"
        "func main() -> Unit\n"
        "    let fs: List[Float] = [1.5]\n"
        "    let ns: List[Int] = [2]\n"
        "    print(total(fs))\n"
        "    print(total(ns))\n"
        "end func\n"
    )
    assert "total(fs)" in code
    assert "total(_promote_float_shape(ns, ('L', 'F')))" in code


SLOTS = [
    pytest.param(
        """func main() -> Unit
    let xs = [1, 3]
    print([x / 2 for x: Float in [1, 3]])
    print([x for x: Float in xs])
    let ys: List[List[Float]] = [[x / 2] for x: Float in xs if x > 0]
    print(ys)
end func
""",
        "[0.5, 1.5]\n[1.0, 3.0]\n[[0.5], [1.5]]\n",
        id="comprehension_variable",
    ),
    pytest.param(
        """func main() -> Unit
    for y: Float in array_from_list([1, 3]) do
        print(y / 2)
    end for
    var a = array_from_list([1, 3])
    for y: Float in a do
        let z = y * 2
        a[1] = 100
        print(z)
    end for
end func
""",
        "0.5\n1.5\n2.0\n6.0\n",
        id="loop_over_an_array",
    ),
    pytest.param(
        """func ident(x: Int) -> Int
    example 1 -> 1
    return x
end func
@untested("t")
func ap(f: (Int) -> Float) -> Float
    return f(3) / 2
end func
type H = H(f: (Int) -> Float)
@untested("t")
func pick() -> (Int) -> Float
    return ident
end func
func main() -> Unit
    print(ap(ident))
    let fs: List[(Int) -> Float] = [ident, ident]
    print([f(i + 1) for (i, f) in fs.enumerate()])
    let h = H(ident)
    let g = h.f
    print(g(5) / 2)
    let p = pick()
    print(p(3) / 2)
end func
""",
        "1.5\n[1.0, 2.0]\n2.5\n1.5\n",
        id="function_result",
    ),
    pytest.param(
        """type W[T] = W(xs: List[T])
@untested("t")
func f(w: W[Float]) -> Float
    return w.xs[0] / 2
end func
func main() -> Unit
    let w = W([3])
    print(f(w))
    let v: W[Float] = w
    print(v)
    let vs: List[W[Float]] = [w]
    print(vs)
end func
""",
        "1.5\nW(xs: [3.0])\n[W(xs: [3.0])]\n",
        id="user_type",
    ),
    pytest.param(
        """type L[T] = Cons(head: Option[T], tail: L[T]) | Nil
type Tree[T] = Node(v: Option[T], kids: List[Tree[T]])
type P[A, B] = P(a: A, b: Option[B])
type B[T] = B(p: P[Int, T])
@untested("t")
func build(n: Int, l: L[Int]) -> L[Int]
    if n == 0 then
        return l
    end if
    return build(n - 1, Cons(Some(1), l))
end func
@untested("t")
func total(l: L[Float], acc: Float) -> Float
    return match l with
        | Cons(Some(h), t) -> total(t, acc + h / 2)
        | _ -> acc
    end match
end func
func main() -> Unit
    let a = Cons(Some(3), Cons(Some(1), Nil))
    print(total(a, 0.0))
    print(total(build(2000, Nil), 0.0))
    let t = Node(Some(1), [Node(Some(2), [])])
    let u: Tree[Float] = t
    print(u)
    let b = B(P(1, Some(2)))
    let c: B[Float] = b
    print(c)
end func
""",
        "2.0\n1000.0\nNode(v: Some(value: 1.0), kids: [Node(v: Some(value: 2.0), kids: [])])\nB(p: P(a: 1, b: Some(value: 2.0)))\n",
        id="recursive_user_types",
    ),
    pytest.param(
        """async func a() -> Int
    return 3
end func
@untested("t")
func wrap(x: Async[Float]) -> Async[Float]
    return x
end func
async func twice(f: (Int) -> Async[Float]) -> Float
    return await f(1)
end func
async func inc(x: Int) -> Int
    return x + 1
end func
func main() -> Unit
    let y: Async[Float] = a()
    let z = await y
    print(z / 2)
    let z2 = await y
    print(z2 / 2)
    print((await wrap(a())) / 2)
    print(await twice(inc))
end func
""",
        "1.5\n1.5\n1.5\n2.0\n",
        id="async_result",
    ),
    pytest.param(
        """@untested("t")
func mk(x: Int) -> Result[Int, Int]
    return Err(x)
end func
@untested("t")
func f(x: Int) -> Result[Int, Float]
    let v = mk(x)?
    return Ok(v)
end func
@untested("t")
func show(r: Result[Int, Float]) -> Unit
    match r with
        | Ok(_) -> print("ok")
        | Err(e) -> print(e)
    end match
end func
func main() -> Unit
    show(f(3))
    let g: (Int) -> Result[Int, Float] = fn(x: Int) -> Ok(mk(x)? + 1)
    show(g(3))
    let h = fn(x: Int) do
        let v = mk(x)?
        if v > 100 then
            return Err(0.5)
        end if
        return Ok(v)
    end fn
    show(h(3))
end func
""",
        "3.0\n3.0\n3.0\n",
        id="propagated_error",
    ),
    pytest.param(
        """trait Tr
    func sc(self) -> Float
end trait
type S = S(n: Int)
type F = F(n: Float)
impl Tr for S
    func sc(self: S) -> Int
        example S(1) -> 1
        return self.n
    end func
end impl
impl Tr for F
    func sc(self: F) -> Float
        example F(1.0) -> 1.0
        return self.n
    end func
end impl
@untested("t")
func half[T: Tr](t: T) -> Float
    return t.sc() / 2
end func
@untested("t")
func show[T: Tr](t: T) -> String
    return to_string(t.sc())
end func
@untested("t")
func piped[T: Tr](t: T) -> Float
    let r = t |> sc(_)
    return r / 2
end func
func main() -> Unit
    print(half(S(3)))
    print(show(S(3)))
    print(S(3).sc())
    print(piped(S(3)))
    print(half(F(1.0)))
end func
""",
        "1.5\n3.0\n3\n1.5\n0.5\n",
        id="impl_result_through_a_bound",
    ),
    pytest.param(
        """@untested("t")
func show(x: Float) -> String
    return to_string(x)
end func
@untested("t")
func ident(x: Int) -> Int
    return x
end func
@untested("t")
func half(x: Float) -> Float
    return x / 2
end func
@untested("t")
func add(n: Int, x: Float) -> Float
    return x + n
end func
func main() -> Unit
    print([1, 2].map(show))
    print(5 |> show(_))
    print(5 |> ident(_) |> show())
    let f: (Int) -> String = show
    print([1].map(f))
    print([3] |> fold(_, 0.0, fn(acc: Float, x: Int) -> acc + half(x)))
    print(2 |> add(3, _))
end func
""",
        '["1.0", "2.0"]\n5.0\n5.0\n["1.0"]\n1.5\n5.0\n',
        id="callback_and_pipeline",
    ),
    pytest.param(
        """type W[T] = W(x: List[T])
func main() -> Unit
    let f: (Int) -> List[Float] = fn(x: Int) -> [x]
    print(f(1))
    let g: (Int) -> W[Float] = fn(x: Int) -> W([x])
    print(g(3).x[0] / 2)
    print([1].map(fn(x: Float) -> to_string(x)))
    let w = W([3])
    let k: (Int) -> W[Float] = fn(_n: Int) -> w
    print(k(3).x[0] / 2)
end func
""",
        '[1.0]\n1.5\n["1.0"]\n1.5\n',
        id="lambda_result",
    ),
    pytest.param(
        """type W[T] = W(x: List[T])
type R = R(w: W[Float], o: Option[W[Float]])
@untested("t")
func mkr(w: W[Int]) -> R
    return R(w: w, o: Some(w))
end func
@untested("t")
func ret(w: W[Int]) -> Option[W[Float]]
    return Some(w)
end func
func main() -> Unit
    let w = W([3])
    let r = mkr(w)
    print(r.w.x[0] / 2)
    print(r.o.unwrap_or(W([0.0])).x[0] / 2)
    print(ret(w).unwrap_or(W([0.0])).x[0] / 2)
    let one = W([1])
    let m: Map[String, W[Float]] = {"a": one}
    print(m)
    let t: (W[Float], Int) = (one, 2)
    print(t)
    let r2 = r with (w: w)
    print(r2.w.x[0] / 2)
end func
""",
        '1.5\n1.5\n1.5\n{"a": W(x: [1.0])}\n(W(x: [1.0]), 2)\n1.5\n',
        id="user_type_in_fields_and_literals",
    ),
    pytest.param(
        """type R = R(w: Float, n: Int)
@untested("t")
func f(p: (Float, Int)) -> Unit
    print(p)
end func
func main() -> Unit
    let one = 1
    let three = 3
    let r = R(2.0, 2) with (w: one)
    print(r)
    print((r with (w: three)).w / 2)
    let t: (Float, Int) = (one, 2)
    print(t)
    f((one, 2))
    let u = (one, 2)
    f(u)
end func
""",
        "R(w: 1.0, n: 2)\n1.5\n(1.0, 2)\n(1.0, 2)\n(1.0, 2)\n",
        id="with_update_and_tuple",
    ),
    pytest.param(
        """@untested("t")
func f(xs: List[Float]) -> Unit
    print(xs)
end func
type G = G(xs: List[Float], o: Option[Float])
func main() -> Unit
    let ns = [1, 2]
    f([n for n in ns])
    let g = G([n for n in ns if n < 2], Some(ns[0]))
    print(g.xs)
    print(g.o.unwrap_or(0.5))
end func
""",
        "[1.0, 2.0]\n[1.0]\n1.0\n",
        id="comprehension_argument_and_constructor",
    ),
    pytest.param(
        """func main() -> Unit
    print(clamp(value: 1, min: 0.5, max: 3))
    print(clamp(value: 3, min: 0.5, max: 9) / 2)
    print(clamp(value: 2, min: 1, max: 3))
    print(clamp(value: 0.5, min: 1, max: 3))
    print(clamp(value: 7, min: 1.5, max: 3))
end func
""",
        "1.0\n1.5\n2\n1.0\n3.0\n",
        id="clamp",
    ),
    pytest.param(
        """type Order = Order(total: Float, sizes: List[Float], best: Option[Float])
type Shop = Shop(order: Order, count: Int)
func main() -> Unit with io, mutation
    let i = 7
    let ints = [1, 2]
    var a: Array[Float] = array_new(1, 0.5)
    a[0] = i
    print(a[0] / 2)
    var rows: Array[List[Float]] = array_new(1, [0.5])
    rows[0] = ints
    print(rows)
    var v: Vec[Float] = vec_new()
    v.vec_push(0.5)
    v[0] = i
    print(v)
    var m: MutableMap[Float, Float] = mutable_map_new()
    m[i] = i
    print(m)
    var shop = Shop(order: Order(total: 0.5, sizes: [], best: None), count: 1)
    shop.order.total = i
    shop.order.sizes = ints
    shop.order.best = Some(i)
    shop.count = i
    print(shop.order.total / 2)
    print(shop)
    var pair = (shop.order, 1)
    pair.0.total = 9
    print(pair.0.total / 2)
end func
""",
        "3.5\nArray([[1.0, 2.0]])\nVec([7.0])\nMutableMap({7.0: 7.0})\n3.5\n"
        "Shop(order: Order(total: 7.0, sizes: [1.0, 2.0], best: Some(value: 7.0)), "
        "count: 7)\n4.5\n",
        id="index_and_field_assignment",
    ),
    pytest.param(
        """type Rule = Rule(rate: (Int) -> Float)
func half(x: Float) -> Float
    example 1.0 -> 0.5
    return x / 2
end func
func main() -> Unit
    let double = fn(x: Int) -> x * 2
    let halves: List[(Int) -> Float] = [half]
    let rates: List[(Int) -> Float] = [double]
    print((halves, rates))
    print(f"{Rule(double)}")
    print(to_string(rates[0]) + to_string(rates[0](1)))
end func
""",
        "([<function>], [<function>])\nRule(rate: <function>)\n<function>2.0\n",
        id="function_display",
    ),
]


@pytest.mark.parametrize(("source", "expected"), SLOTS)
def test_int_is_widened_wherever_the_type_says_float(
    source: str, expected: str
) -> None:
    """A division shows the value: an unwidened Int divides as an Int."""
    outputs = {
        "interpreter": _interpreter_output(source),
        "python": _compiled_python_output(source),
    }
    if HAS_NODE:
        outputs["javascript"] = _compiled_js_output(source)
    assert outputs == dict.fromkeys(outputs, expected)


@pytest.mark.parametrize(
    "use",
    [
        "let x: Float = n",
        "print(half(n))",
        "print(Box(n))",
        "box.v = n",
        "cells[0] = n",
        "print(Box(0.5) with (v: n))",
        "let xs: List[Float] = [n]",
    ],
)
def test_int_too_large_to_widen_is_a_located_runtime_error(use: str) -> None:
    """The interpreter let Python's OverflowError through to its caller."""
    source = f"""type Box = Box(v: Float)
func half(x: Float) -> Float
    example 1.0 -> 0.5
    return x / 2
end func
func main() -> Unit with io, mutation
    let n = 10 ** 400
    var box = Box(0.5)
    var cells: Array[Float] = array_new(1, 0.5)
    {use}
end func
"""
    result = run(source, RunConfig(capabilities={"print"}))
    assert not result.ok
    [diagnostic] = result.diagnostics
    assert diagnostic.message == "int too large to convert to float"
    assert diagnostic.location is not None
    assert diagnostic.location.line == 10


def test_promotion_shape_of_recursive_user_type() -> None:
    from geno.types import UserType

    def tree(argument):
        return UserType("Tree", (argument,))

    def variants(type_):
        (argument,) = type_.type_args
        return {
            "Node": [("v", OptionType(argument)), ("kids", ListType(type_))],
            "Leaf": [],
        }

    fields = (("v", ("O", "F")), ("kids", ("L", ("@", 0))))
    assert promotion_shape(tree(FloatType()), tree(IntType()), variants) == (
        "U",
        {"Node": fields},
    )
    assert promotion_shape(tree(IntType()), tree(IntType()), variants) is None
