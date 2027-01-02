"""A trait method call runs the impl of the trait and the type it was checked with.

The trait and its impls are those of the calling module: neither can be
imported (spec 6.10), so other modules may use the same names.
"""

from __future__ import annotations

import json

import pytest

from geno.api import check
from geno.diagnostics import ErrorCode
from geno.parser import parse
from geno.tests.test_backend_parity import (
    HAS_NODE,
    _compiled_js_output,
    _compiled_js_project_output,
    _compiled_python_output,
    _compiled_python_project_output,
    _interpreter_output,
    _interpreter_project_output,
)
from geno.typechecker import TypeChecker


def _outputs(program: str | dict[str, str]) -> dict[str, str]:
    """What *program*, one file or a project with a Main, prints on each backend."""
    if isinstance(program, str):
        outputs = {
            "interpreter": _interpreter_output(program),
            "python": _compiled_python_output(program),
        }
        if HAS_NODE:
            outputs["javascript"] = _compiled_js_output(program)
        return outputs
    modules = dict(program)
    main = modules.pop("Main")
    outputs = {
        "interpreter": _interpreter_project_output(main, modules),
        "python": _compiled_python_project_output(main, modules),
    }
    if HAS_NODE:
        outputs["javascript"] = _compiled_js_project_output(main, modules)
    return outputs


# Main and Lib each have a trait `Tr`. C implements only Lib's.
SAME_TRAIT_LIB = """export type C = C(a: Int)
trait Tr
    func go(self) -> Int
end trait
impl Tr for C
    func go(self) -> Int
        example C(1) -> 1
        return self.a
    end func
end impl
export @untested("t")
func run_it[T: Tr](c: T) -> Int
    return c.go()
end func
"""
SAME_TRAIT_MAIN = """import Lib
type D = D(a: Int)
trait Tr
    func go(self) -> Int
end trait
impl Tr for D
    func go(self) -> Int
        example D(1) -> 10
        return self.a * 10
    end func
end impl
func main() -> Unit
    let c = C(1)
    let f: (C) -> Int = Lib.run_it
    print(Lib.run_it(c))
    print(f(c))
    print([c].map(Lib.run_it))
    c |> Lib.run_it |> print
    print(D(2).go())
end func
"""

DISPATCH = [
    pytest.param(
        """trait A
    func go(self: Self) -> Int
end trait
type X = X(a: Int)
impl A for X
    func go(self: X) -> Int
        example X(1) -> 1
        return self.a
    end func
end impl
func main() -> Unit
    print(go)
    print(to_string([go]))
end func
""",
        "<function>\n[<function>]\n",
        id="method_displays_as_a_function",
    ),
    pytest.param(
        """trait A
    func name(self) -> String
end trait
trait B
    func name(self) -> Int
end trait
type X = X(a: Int)
impl A for X
    func name(self) -> String
        example X(1) -> "x"
        return "x"
    end func
end impl
impl B for X
    func name(self) -> Int
        example X(1) -> 2
        return 2
    end func
end impl
@untested("t")
func fb[T: B](t: T) -> Int
    return t.name()
end func
func main() -> Unit
    print(fb(X(1)) + 1)
end func
""",
        "3\n",
        id="bound_names_the_second_trait",
    ),
    pytest.param(
        """trait A
    func name(self) -> String
end trait
trait B
    func name(self) -> Int
end trait
type X = X(a: Int)
type Y = Y(a: Int)
impl B for Y
    func name(self) -> Int
        example Y(1) -> 5
        return 5
    end func
end impl
impl B for X
    func name(self) -> Int
        example X(1) -> 2
        return 2
    end func
end impl
impl A for X
    func name(self) -> String
        example X(1) -> "x"
        return "x"
    end func
end impl
@untested("t")
func fa[T: A](t: T) -> String
    return name(t)
end func
@untested("t")
func fb[T: B](t: T) -> Int
    let name = t.name()
    return name
end func
func main() -> Unit
    print(fa(X(1)))
    print(fb(X(1)) + 1)
    print(X(1).name())
    print(Y(1).name())
end func
""",
        "x\n3\nx\n5\n",
        id="each_bound_runs_its_own_trait",
    ),
    pytest.param(
        """trait A
    func fmt(self, pre: String, post: String) -> String
end trait
trait B
    func fmt(self, left: Int, right: Int) -> Int
end trait
type X = X(s: String)
impl A for X
    func fmt(self, p: String, q: String) -> String
        example (X("a"), "[", "]") -> "[a]"
        return p + self.s + q
    end func
end impl
impl B for X
    func fmt(self, left: Int, right: Int) -> Int
        example (X("a"), 1, 2) -> 3
        return left + right
    end func
end impl
@untested("t")
func fb[T: B](t: T) -> Int
    return t.fmt(right: 1, left: 2)
end func
func main() -> Unit
    print(X("a").fmt(post: "]", pre: "["))
    print(fb(X("a")))
end func
""",
        "[a]\n3\n",
        id="named_arguments_of_each_trait",
    ),
    pytest.param(
        """trait A
    func go(self) -> Int
end trait
type X = X(a: Int)
impl A for X
    func go(self) -> Int
        example X(1) -> 1
        return self.a
    end func
end impl
@untested("t")
func app(go: (X) -> Int) -> Int
    return go(X(5))
end func
func main() -> Unit
    print(app(fn(x: X) -> 99))
end func
""",
        "99\n",
        id="parameter_named_like_a_method",
    ),
    pytest.param(
        """trait A
    func scale(self, amount: Int) -> Int
end trait
type X = X(a: Int)
impl A for X
    func scale(self, n: Int) -> Int
        example (X(1), 2) -> 2
        return self.a * n
    end func
end impl
func main() -> Unit
    print(X(3).scale(amount: 3))
    print(scale(amount: 3, self: X(3)))
end func
""",
        "9\n9\n",
        id="impl_renames_a_parameter",
    ),
    pytest.param(
        """trait A
    func sub(self, a: Int, b: Int) -> Int
end trait
type X = X(a: Int)
type Y = Y(a: Int)
impl A for X
    func sub(self, a: Int, b: Int) -> Int
        example (X(1), 3, 1) -> 2
        return a - b
    end func
end impl
impl A for Y
    func sub(self, b: Int, a: Int) -> Int
        example (Y(1), 3, 1) -> -2
        return a - b
    end func
end impl
func main() -> Unit
    print(X(1).sub(a: 10, b: 1))
    print(Y(1).sub(a: 10, b: 1))
end func
""",
        "9\n-9\n",
        id="impl_swaps_parameter_names",
    ),
    pytest.param(
        {
            "Lib": """export type C = C(a: Int)
trait Tr
    func go(self) -> Int
end trait
impl Tr for C
    func go(self) -> Int
        example C(1) -> 1
        return self.a
    end func
end impl
export func use_it(c: C) -> Int
    example C(1) -> 1
    return c.go()
end func
""",
            "Main": """import Lib
type D = D(a: Int)
@untested("t")
func go(d: D) -> Int
    return d.a * 100
end func
func main() -> Unit
    print(use_it(C(2)))
    print(go(D(2)))
end func
""",
        },
        "2\n200\n",
        id="private_trait_and_an_importers_function",
    ),
    pytest.param(
        {
            "A": """type C = MkC(x: Int)
trait Tr
    func go(self) -> Int
end trait
impl Tr for C
    func go(self) -> Int
        example MkC(1) -> 1
        return self.x
    end func
end impl
export func h(x: Int) -> Int
    example 1 -> 1
    return go(MkC(x))
end func
""",
            "B": """type C = MkC2(x: Int)
trait Tr
    func go(self) -> Int
end trait
impl Tr for C
    func go(self) -> Int
        example MkC2(1) -> 100
        return self.x * 100
    end func
end impl
export func k(x: Int) -> Int
    example 1 -> 100
    return MkC2(x).go()
end func
""",
            "Main": """import A
import B
func main() -> Unit
    print(h(7))
    print(k(8))
end func
""",
        },
        "7\n800\n",
        id="same_private_trait_and_type",
    ),
    pytest.param(
        {
            "A": """type C = MkC(x: Int)
trait Tr
    func go(self) -> Int
end trait
impl Tr for C
    func go(self) -> Int
        example MkC(1) -> 1
        return self.x
    end func
end impl
export func h(x: Int) -> Int
    example 1 -> 1
    return go(MkC(x))
end func
""",
            "B": """type C = MkC(x: Int)
trait Tr
    func go(self) -> Int
end trait
impl Tr for C
    func go(self) -> Int
        example MkC(1) -> 100
        return self.x * 100
    end func
end impl
export func k(x: Int) -> Int
    example 1 -> 100
    return MkC(x).go()
end func
""",
            "Main": """import A
import B
type C = MkC(x: Int)
trait Tr
    func go(self) -> Int
end trait
impl Tr for C
    func go(self) -> Int
        example MkC(1) -> 2
        return self.x + 1
    end func
end impl
func main() -> Unit
    print(h(7))
    print(k(8))
    print(MkC(8).go())
end func
""",
        },
        "7\n800\n9\n",
        id="same_constructor_names",
    ),
    pytest.param(
        {
            "Lib": """export type C = C(a: Int)
trait Tr
    func go(self) -> Int
end trait
impl Tr for C
    func go(self) -> Int
        example C(1) -> 1
        return self.a
    end func
end impl
export @untested("t")
func run_it[T: Tr](c: T) -> Int
    return c.go()
end func
export @untested("t")
func own() -> Int
    return run_it(C(1))
end func
""",
            "Main": """import Lib
type D = D(a: Int)
trait Tr
    func go(self) -> Int
end trait
impl Tr for D
    func go(self) -> Int
        example D(1) -> 10
        return self.a * 10
    end func
end impl
func main() -> Unit
    print(own())
    print(run_it(D(4)))
end func
""",
        },
        "1\n40\n",
        id="imported_bound_met_by_the_importer",
    ),
    pytest.param(
        {
            "Lib": SAME_TRAIT_LIB,
            "Other": SAME_TRAIT_LIB.partition("export @untested")[0]
            .replace("C", "E")
            .replace("-> 1", "-> 5")
            .replace("self.a", "self.a * 5"),
            "Main": """import Lib
import Other
func main() -> Unit
    print(run_it(E(3)))
end func
""",
        },
        "15\n",
        id="imported_bound_met_by_a_third_module",
    ),
    pytest.param(
        {"Lib": SAME_TRAIT_LIB, "Main": SAME_TRAIT_MAIN},
        "1\n1\n[1]\n1\n20\n",
        id="imported_bound_met_by_its_own_module",
    ),
    pytest.param(
        {
            "Lib": SAME_TRAIT_LIB,
            "Facade": "export import Lib\n",
            "Main": SAME_TRAIT_MAIN.replace("Lib", "Facade"),
        },
        "1\n1\n[1]\n1\n20\n",
        id="reexported_bound_met_by_its_own_module",
    ),
    pytest.param(
        {
            "Lib": SAME_TRAIT_LIB,
            "Main": SAME_TRAIT_MAIN.replace(
                "    print(D(2).go())\n",
                "    print(mine(D(2)))\n    print(mine(c))\n    print(c.go())\n",
            )
            + """impl Tr for C
    func go(self) -> Int
        example C(1) -> 100
        return self.a * 100
    end func
end impl
@untested("t")
func mine[T: Tr](c: T) -> Int
    return c.go()
end func
""",
        },
        "1\n1\n[1]\n1\n20\n100\n100\n",
        id="each_module_runs_its_own_impl",
    ),
    pytest.param(
        {
            "Lib": """export func go(x: Int) -> Int
    example 1 -> 100
    return x * 100
end func
""",
            "Main": """import Lib
type D = D(a: Int)
trait Tr
    func go(self) -> Int
end trait
impl Tr for D
    func go(self) -> Int
        example D(1) -> 1
        return self.a
    end func
end impl
func main() -> Unit
    print(D(3).go())
    print(go(4))
end func
""",
        },
        "3\n400\n",
        id="imported_function_named_like_a_method",
    ),
    pytest.param(
        {
            "Lib": """export type C = MkC(x: Int)
trait Tr
    func go(self) -> Int
end trait
impl Tr for C
    func go(self) -> Int
        example MkC(1) -> 1
        return self.x
    end func
end impl
export func lib_go(c: C) -> Int
    example MkC(1) -> 1
    return c.go()
end func
""",
            "Main": """import Lib
trait Tr
    func go(self) -> Int
end trait
impl Tr for C
    func go(self) -> Int
        example MkC(1) -> 10
        return self.x * 10
    end func
end impl
func main() -> Unit
    print(lib_go(MkC(1)))
    print(MkC(1).go())
end func
""",
        },
        "1\n10\n",
        id="two_modules_implement_for_one_type",
    ),
    pytest.param(
        """type Shape = Circle(r: Int) | Sq
type Circle = MkC(x: Int)
trait A
    func nm(self) -> String
end trait
impl A for Circle
    func nm(self) -> String
        example MkC(1) -> "circle"
        return "circle"
    end func
end impl
@untested("t")
func f[T: A](t: T) -> String
    return t.nm()
end func
func main() -> Unit
    print(MkC(1).nm())
    print(nm(MkC(1)))
    print(f(MkC(1)))
end func
""",
        "circle\ncircle\ncircle\n",
        id="type_named_like_a_constructor",
    ),
]

CONSTRUCTOR_NAMED_TYPES = [
    pytest.param(
        """type Wrap = Item(v: Int, w: Int) | Other
type Item = It(v: String)
@untested("t")
func g(w: Wrap) -> Int
    match w with
        | Item(v, _) -> return v
        | Other -> return 0
    end match
end func
@untested("t")
func s(i: Item) -> String
    return i.v
end func
func main() -> Unit
    print(g(Item(3, 4)))
    print(s(It("hi")))
end func
""",
        "3\nhi\n",
        id="one_constructor",
    ),
    pytest.param(
        """type Wrap = Item(v: Int, w: Int) | Other
type Item = It(v: String) | Ju
@untested("t")
func g(w: Wrap) -> Int
    match w with
        | Item(v, _) -> return v
        | Other -> return 0
    end match
end func
func main() -> Unit
    print(g(Item(3, 4)))
end func
""",
        "3\n",
        id="two_constructors",
    ),
    pytest.param(
        """type Item = It(v: String) | Ju
type Wrap = Item(v: Int, w: Int) | Other
@untested("t")
func g(w: Wrap) -> Int
    match w with
        | Item(v, _) -> return v
        | Other -> return 0
    end match
end func
func main() -> Unit
    print(g(Item(3, 4)))
end func
""",
        "3\n",
        id="declared_first",
    ),
    pytest.param(
        {
            "Lib": """export type Wrap = Item(v: Int, w: Int) | Other
""",
            "Main": """import Lib
type Item = It(v: String)
@untested("t")
func g(w: Wrap) -> Int
    match w with
        | Item(v, _) -> return v
        | Other -> return 0
    end match
end func
func main() -> Unit
    print(g(Item(3, 4)))
end func
""",
        },
        "3\n",
        id="imported_constructor",
    ),
]


# No type implements Priced in Lib. `length`, `sort` and `starts_with` are also
# builtins, which every other call there still means.
NO_IMPL_TRAIT = """trait Priced
    func price(self) -> Int
    func length(self) -> Int
    func sort(self, by: Int) -> Int
    func starts_with(self, text: String) -> String
end trait
"""
NO_IMPL_LIB = f"""{NO_IMPL_TRAIT}
export @untested("no implementation here yet")
func total[T: Priced](xs: List[T]) -> Int
    var n = 0
    for x in xs do
        let again = fn(y: T) -> y.price() + price(y)
        n += price(x) + x.price() + (x |> price) + (x |> price()) + again(x)
        n += length(x) + x.length() + length(self: x) + (x |> length())
        n += sort(x, 2) + x.sort(2) + (x |> sort(2))
    end for
    return n + length([1, 2]) + xs.length() + length([3, 1].sort())
end func
export @untested("no implementation here yet")
func label[T: Priced](x: T) -> String
    return starts_with(x, "a") + x.starts_with("b") + f"{{starts_with("ab", "a")}}"
end func
"""
NO_IMPL_MAIN = f"""import Lib
{NO_IMPL_TRAIT}type Cup = Cup(cents: Int)
impl Priced for Cup
    func price(self) -> Int
        example Cup(3) -> 3
        return self.cents
    end func
    func length(self) -> Int
        example Cup(3) -> 30
        return self.cents * 10
    end func
    func sort(self, by: Int) -> Int
        example Cup(3), 2 -> 600
        return self.cents * by * 100
    end func
    func starts_with(self, text: String) -> String
        example Cup(3), "a" -> "<a>"
        return f"<{{text}}>"
    end func
end impl
func main() -> Unit
    print(Lib.total([Cup(1)]))
    print(Lib.label(Cup(1)))
end func
"""


def test_a_bound_permits_calls_of_a_trait_nothing_implements_yet() -> None:
    empty = NO_IMPL_LIB.replace("export ", "") + (
        "func main() -> Unit\n    print(total([]))\nend func\n"
    )
    outputs = _outputs(empty)
    assert outputs == dict.fromkeys(outputs, "4\n")
    outputs = _outputs({"Lib": NO_IMPL_LIB, "Main": NO_IMPL_MAIN})
    assert outputs == dict.fromkeys(outputs, "651\n<a><b>true\n")


@pytest.mark.parametrize(
    ("statement", "message"),
    [
        ("print(price(5))", "Undefined function: price"),
        ("print(5 |> price())", "Undefined variable: price"),
        ("let f = price", "Undefined variable: price"),
    ],
)
def test_a_method_nothing_implements_is_undefined_without_the_bound(
    statement: str, message: str
) -> None:
    source = f"{NO_IMPL_TRAIT}func main() -> Unit\n    {statement}\nend func\n"
    (error,) = check(source).diagnostics
    assert error.message.startswith(message)


@pytest.mark.parametrize(("program", "expected"), DISPATCH)
def test_trait_call_runs_the_checked_impl(
    program: str | dict[str, str], expected: str
) -> None:
    outputs = _outputs(program)
    assert outputs == dict.fromkeys(outputs, expected)


@pytest.mark.parametrize(("program", "expected"), CONSTRUCTOR_NAMED_TYPES)
def test_type_named_like_another_types_constructor(
    program: str | dict[str, str], expected: str
) -> None:
    outputs = _outputs(program)
    assert outputs == dict.fromkeys(outputs, expected)


def test_the_embedding_api_accepts_an_imported_bound_met_by_its_own_module() -> None:
    TypeChecker().check_program(
        parse(SAME_TRAIT_MAIN), modules={"Lib": parse(SAME_TRAIT_LIB)}
    )


_OWN_IMPL = """type D = D(a: Int)
trait Tr
    func go(self) -> Int
end trait
impl Tr for D
    func go(self) -> Int
        example D(1) -> 1
        return self.a
    end func
end impl
"""
_TEXT_IMPL = (
    _OWN_IMPL.replace("(self) -> Int", "(self) -> String")
    .replace("-> 1", '-> "d"')
    .replace("self.a", '"d"')
)
_FORWARD = """@untested("t")
func forward[T{bound}](x: T) -> Int
    return run_it(x)
end func
"""


@pytest.mark.parametrize(
    ("definitions", "argument", "hint"),
    [
        pytest.param("", "run_it(5)", "of 'run_it'", id="no_trait_here"),
        pytest.param("", 'Lib.run_it("a")', "of 'run_it'", id="qualified_call"),
        pytest.param("", "[[1]].map(run_it)", "of 'run_it'", id="function_value"),
        pytest.param(
            "type D = D(a: Int)\n",
            "run_it(D(1))",
            "add `impl Tr for D`, after repeating trait Tr of module Lib",
            id="type_without_impl",
        ),
        pytest.param(
            _TEXT_IMPL, "run_it(D(1))", "has other methods", id="other_result_type"
        ),
        pytest.param(
            _OWN_IMPL.replace("(self)", "(self, by: Int)").replace(
                "example D(1)", "example (D(1), 1)"
            ),
            "run_it(D(1))",
            "has other methods",
            id="other_parameters",
        ),
        pytest.param(
            _OWN_IMPL.replace("go", "run"),
            "run_it(D(1))",
            "has other methods",
            id="other_method",
        ),
        pytest.param(
            _FORWARD.format(bound=""),
            "forward(C(1))",
            "[T: Tr]",
            id="unbounded_parameter",
        ),
        pytest.param(
            _TEXT_IMPL + _FORWARD.format(bound=": Tr"),
            "forward(D(1))",
            "has other methods",
            id="parameter_bound_by_another_trait",
        ),
    ],
)
def test_an_imported_bound_needs_an_impl_with_its_traits_methods(
    definitions: str, argument: str, hint: str
) -> None:
    source = f"import Lib\n{definitions}func main() -> Unit\n    print({argument})\nend func\n"
    (error,) = check(source, modules={"Lib": SAME_TRAIT_LIB}).diagnostics
    assert error.code is ErrorCode.TYPE_UNSATISFIED_BOUND
    assert "does not satisfy the bound 'Tr'" in error.message
    assert hint in error.message


def test_a_parameter_with_the_same_bound_passes_to_an_imported_function() -> None:
    program = {
        "Lib": SAME_TRAIT_LIB,
        "Main": f"import Lib\n{_OWN_IMPL}{_FORWARD.format(bound=': Tr')}"
        "func main() -> Unit\n    print(forward(D(7)))\nend func\n",
    }
    outputs = _outputs(program)
    assert outputs == dict.fromkeys(outputs, "7\n")


GENERIC_TARGET = """type Stack[T] = Stack(items: List[T])
trait Container
    func size({trait_param}) -> Int
end trait
impl Container for Stack
    func size({impl_param}) -> Int
        example Stack([1]) -> 1
        return s.items.length()
    end func
end impl
func main() -> Unit
    print(size(Stack([1, 2])))
    print(Stack([1]).size())
end func
"""


@pytest.mark.parametrize(
    "impl_param", ["self", "s: Stack", "s: Stack[Int]", "s: Self", "s: Int"]
)
def test_a_trait_with_self_cannot_be_implemented_for_a_generic_type(
    impl_param: str,
) -> None:
    source = GENERIC_TARGET.format(trait_param="self", impl_param=impl_param)
    (error,) = check(source).diagnostics
    assert error.message.startswith(
        "Trait 'Container' cannot be implemented for 'Stack', a generic type: "
        "method 'size' uses Self"
    )
    assert error.message.endswith("as in func stack_size[T](self: Stack[T])")
    assert error.location is not None and error.location.line == 5


def test_the_function_advised_for_a_generic_type_works_beside_the_trait() -> None:
    # `func size[T](self: Stack[T])` would conflict with the trait of `Box`.
    source = """trait Container
    func size(self) -> Int
end trait
type Box = Box(n: Int)
impl Container for Box
    func size(self) -> Int
        example Box(1) -> 1
        return self.n
    end func
end impl
type Stack[T] = Stack(items: List[T])
func stack_size[T](self: Stack[T]) -> Int
    example Stack([1]) -> 1
    return self.items.length()
end func
func main() -> Unit
    print(Box(4).size())
    print(Stack(["a", "b"]).stack_size())
    print(Stack([1]) |> stack_size)
end func
"""
    outputs = _outputs(source)
    assert outputs == dict.fromkeys(outputs, "4\n2\n1\n")


def test_a_trait_of_one_instance_is_implemented_for_a_generic_type() -> None:
    param = "s: Stack[Int]"
    outputs = _outputs(GENERIC_TARGET.format(trait_param=param, impl_param=param))
    assert outputs == dict.fromkeys(outputs, "2\n1\n")


DEFAULTS = """func seven() -> Int
    example -> 7
    return 7
end func
trait Shape
    func tag(self, by: Int = 2, scale: Float = 1, name: String = f"n{seven()}") -> String
    func count(self, other: Option[Self] = None, more: List[Self] = []) -> Int
end trait
type P = P(x: Int)
type Q = Q(x: Int) | R
impl Shape for P
    func tag(self, by: Int = 2, scale: Float = 1, name: String = f"n{seven()}") -> String
        example P(1), 2, 1.0, "a" -> "a 3 1.0"
        example P(1) -> "n7 3 1.0"
        return f"{name} {self.x + by} {scale}"
    end func
    func count(self, other: Option[P], more: List[P]) -> Int
        example P(1) -> 0
        return length(more)
    end func
end impl
impl Shape for Q
    func tag(self, amount: Int, scale: Float, name: String) -> String
        example R, 2, 1.0, "a" -> "Q 2 1.0 a"
        return f"Q {amount} {scale} {name}"
    end func
    func count(self, other: Option[Q], more: List[Q]) -> Int
        example R -> 1
        return length(more) + 1
    end func
end impl
func all[T: Shape](x: T) -> List[String]
    example R -> ["Q 2 1.0 n7", "Q 4 1.0 n7", "Q 2 1.0 z", "Q 2 2.0 n7"]
    return [x.tag(), tag(x, 4), x.tag(name: "z"), tag(self: x, scale: 2)]
end func
func main() -> Unit with io
    print([P(1).tag(), P(1).tag(3), tag(P(1)), R.tag()])
    print([R |> tag, R |> tag(5), P(4) |> tag()])
    print(all(P(1)))
    print([P(1).tag(name: "k"), P(1).tag(scale: 3, name: "k", by: 9)])
    print([P(1).count(), P(1).count(more: [P(1)]), R.count(), count(R, more: [R])])
end func
"""


def test_a_trait_gives_the_parameters_of_its_methods_default_values() -> None:
    outputs = _outputs(DEFAULTS)
    expected = [
        ["n7 3 1.0", "n7 4 1.0", "n7 3 1.0", "Q 2 1.0 n7"],
        ["Q 2 1.0 n7", "Q 5 1.0 n7", "n7 6 1.0"],
        ["n7 3 1.0", "n7 5 1.0", "z 3 1.0", "n7 3 2.0"],
        ["k 3 1.0", "k 10 3.0"],
        [0, 1, 1, 2],
    ]
    lines = "".join(f"{json.dumps(line)}\n" for line in expected)
    assert outputs == dict.fromkeys(outputs, lines)


UNUSABLE = """trait Show
    func display(self, pad: Int{trait_default}) -> String
    func area(self{self_default}) -> Int
end trait
type P = P(x: Int)
impl Show for P
    func {display}(self, pad: Int{impl_default}) -> String
        example P(1), 1 -> "1"
        return "1"
    end func
    func area(self) -> Int
        example P(1) -> 1
        return 1
    end func
    {extra}
end impl
"""
EXTRA = (
    "func side(self) -> Int\n        example P(1) -> 1\n        return 1\n    end func"
)


@pytest.mark.parametrize(
    ("change", "message", "line"),
    [
        (
            {"display": "dispaly"},
            "Trait 'Show' has no method 'dispaly', so no call could run this one. "
            "Did you mean 'display'?",
            7,
        ),
        (
            {"extra": EXTRA},
            "Trait 'Show' has no method 'side', so no call could run this one. "
            "Declare it in the trait, or write it as a function outside the impl",
            15,
        ),
        (
            {"impl_default": " = 1"},
            "Trait 'Show' declares no default value for 'pad' of method 'display', "
            "so no call can leave it out: write the default value there",
            7,
        ),
        (
            {"trait_default": " = 2", "impl_default": " = 1"},
            "Trait 'Show' declares another default value for 'pad' of method "
            "'display', and calls use that one: leave this one out",
            7,
        ),
        (
            {"trait_default": ' = "x"'},
            "Default value type mismatch for 'pad': expected Int, got String",
            2,
        ),
        (
            {"self_default": ": Self = P(1)"},
            "Parameter 'self' of trait method 'area' cannot have a default value: a "
            "call picks the implementation by it",
            3,
        ),
    ],
)
def test_a_trait_or_impl_that_no_call_could_use_is_refused(
    change: dict[str, str], message: str, line: int
) -> None:
    parts = dict.fromkeys(
        ("trait_default", "self_default", "impl_default", "extra"), ""
    )
    source = UNUSABLE.format(**{"display": "display", **parts, **change})
    error = check(source).diagnostics[0]
    assert (error.message, error.location and error.location.line) == (message, line)
    assert bool(error.fixes) == ("Did you mean" in message)


def test_a_misnamed_method_is_one_error_with_a_fix() -> None:
    parts = dict.fromkeys(
        ("trait_default", "self_default", "impl_default", "extra"), ""
    )
    (error,) = check(UNUSABLE.format(display="dispaly", **parts)).diagnostics
    (fix,) = error.fixes
    assert [edit.text for edit in fix.edits] == ["display"]


VALUES = """trait Shape
    func area(self) -> Float
    func log(self) -> Unit
end trait
trait Other
    func area(self) -> Float
end trait
type Sq = Sq(s: Float)
type Ci = Ci(r: Int) | Dot
type Ot = Ot(x: Int)
impl Shape for Sq
    func area(self) -> Float
        example Sq(2.0) -> 4.0
        return self.s * self.s
    end func
    func log(self) -> Unit with io
        example Sq(1.0) -> ()
        print(f"log {self.s}")
    end func
end impl
impl Shape for Ci
    func area(self) -> Int
        example Dot -> 0
        match self with
            | Ci(r) -> return 3 * r
            | Dot -> return 0
        end match
    end func
    func log(self) -> Unit
        example Dot -> ()
        return ()
    end func
end impl
impl Other for Ot
    func area(self) -> Float
        example Ot(1) -> 1.0
        return self.x
    end func
end impl
func areas[T: Shape](xs: List[T]) -> List[Float]
    example [Ci(1)] -> [3.0]
    return xs.map(area)
end func
func sorted[T: Shape](xs: List[T]) -> List[T]
    example [Ci(2), Ci(1)] -> [Ci(1), Ci(2)]
    return xs.sort_by(area)
end func
@untested("gives a function")
func picked[T: Shape](x: T) -> (T) -> Float
    return area
end func
func apply[A, B](f: (A) -> B, x: A) -> B
    example fn(x: Int) -> x + 1, 1 -> 2
    return f(x)
end func
func run[A](f: (A) -> Unit with io, x: A) -> Unit with io
    example fn(x: Int) -> (), 1 -> ()
    f(x)
end func
func shadowed(x: Ot) -> List[String]
    example Ot(1) -> ["local"]
    let area = fn(x: Ot) -> "local"
    return [x].map(area)
end func
func main() -> Unit with io
    print([Sq(1.0), Sq(2.5)].map(area))
    print([Ci(1), Dot] |> map(area))
    print([Ot(1)].map(area))
    print(areas([Ci(2)]))
    print(areas([Sq(2.0)]))
    print(sorted([Ci(3), Dot, Ci(1)]))
    print(picked(Ci(2))(Ci(4)))
    let f: (Sq) -> Float = area
    let g: (Ci) -> Float = area
    print((f(Sq(3.0)), g(Ci(3))))
    print((apply(area, Sq(1.5)), apply(area, Ci(5))))
    let fs: List[(Ci) -> Float] = [area, fn(c) -> 1]
    print(fs.map(fn(h) -> h(Ci(1))))
    print([Some(Ci(1)), None].map(fn(o) -> o.map(area)))
    run(log, Sq(1.0))
    run(log, Dot)
    print(shadowed(Ot(1)))
end func
"""


def test_a_trait_method_is_a_function_of_the_type_its_place_expects() -> None:
    outputs = _outputs(VALUES)
    assert outputs == dict.fromkeys(
        outputs,
        "[1.0, 6.25]\n[3, 0]\n[1.0]\n[6.0]\n[4.0]\n[Dot, Ci(r: 1), Ci(r: 3)]\n12.0\n"
        '(9.0, 9.0)\n(2.25, 15)\n[3.0, 1.0]\n[Some(value: 3), None]\nlog 1.0\n["local"]\n',
    )


@pytest.mark.parametrize(
    ("statement", "message"),
    [
        (
            "let f: (Ot) -> Unit = log",
            "declared type (Ot) -> Unit, but the value has type (Self) -> Unit",
        ),
        (
            "let f: (Sq) -> Int = area",
            "declared type (Sq) -> Int, but the value has type (Sq) -> Float",
        ),
        ("print([Sq(1.0)].map(log))", "got (Sq) -> Unit with io"),
    ],
)
def test_a_trait_method_as_a_value_has_the_type_of_its_impl(
    statement: str, message: str
) -> None:
    source = VALUES.replace('let area = fn(x: Ot) -> "local"', statement)
    assert message in check(source).diagnostics[0].message
