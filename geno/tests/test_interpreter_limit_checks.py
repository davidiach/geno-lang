"""The interpreter checks a value as it is made or grown, and only then.

It used to walk every collection a call was given or returned, so a loop over
a collection cost its size at each call. These tests hold both halves: nothing
over a limit can be made, and a call does not walk what it is passed.
"""

from __future__ import annotations

import pytest

import geno
from geno.interpreter import Interpreter, RuntimeLimitError
from geno.parser import parse
from geno.sandbox import SandboxConfig
from geno.values import ArrayValue, BuiltinFunction, ConstructorValue, VecValue

SIZE_LIMIT = 20
BITS_LIMIT = 64

# Each program ends within its steps if nothing stops it, holding the value
# the message names. `grow` programs reach the limit inside another value.
OVER_THE_LIMIT = {
    "string +": ('var s = "ab"', "s = s + s", "String size exceeds limit (32 > 20)"),
    "string in a record": (
        'var b = Box("ab", [])',
        "b.text = b.text + b.text",
        "String size exceeds limit (32 > 20)",
    ),
    "f-string": (
        'var s = "abcd"',
        's = f"{s}{s}"',
        "String size exceeds limit (32 > 20)",
    ),
    "string builtin": (
        'var s = "ab"',
        's = s.replace("a", "aaab")',
        "String size exceeds limit",
    ),
    "text of a value": (
        "var xs: List[Int] = [1000]\n    var s = [to_string(0)]",
        "xs = xs + [1000]\n        s = [to_string(xs)]",
        "String size exceeds limit",
    ),
    "append": ("var xs = [0]", "xs = xs.append(i)", "List size exceeds limit"),
    "list +": ("var xs = [0]", "xs = xs + xs", "List size exceeds limit (32 > 20)"),
    "list in a record": (
        'var b = Box("", [0])',
        "b.items = b.items + b.items",
        "List size exceeds limit (32 > 20)",
    ),
    "list in a list": (
        "var xs = [[0]]",
        "xs = [xs[0] + xs[0]]",
        "List size exceeds limit (32 > 20)",
    ),
    "list in a tuple": (
        "var t = (0, [0])",
        "t = (i, t.1 + t.1)",
        "List size exceeds limit (32 > 20)",
    ),
    "list in an option": (
        "var t = Some([0])",
        "t = Some(unwrap(t) + unwrap(t))",
        "List size exceeds limit (32 > 20)",
    ),
    "list in an array": (
        "var a = array_new(2, [0])",
        "a[1] = a[1] + a[1]",
        "List size exceeds limit (32 > 20)",
    ),
    "list a callback makes": (
        "var xs = [[0]]",
        "xs = xs.map(fn(x: List[Int]) -> x + x)",
        "List size exceeds limit (32 > 20)",
    ),
    "list a fold makes": (
        "var xs = [0]",
        "xs = [1].fold(xs, fn(a: List[Int], x: Int) -> a + a)",
        "List size exceeds limit (32 > 20)",
    ),
    "flat_map": (
        "var xs = [0]",
        "xs = xs.flat_map(fn(x: Int) -> [x, x])",
        "List size exceeds limit",
    ),
    "groups": (
        "var xs = [0]\n    var gs = xs.group_by(fn(x: Int) -> 0)",
        "xs = xs + xs\n        gs = xs.group_by(fn(x: Int) -> 0)",
        "List size exceeds limit (32 > 20)",
    ),
    "comprehension": (
        "var xs = [0]",
        "xs = [x for x in range(0, xs.length() * 2)]",
        "List size exceeds limit",
    ),
    "map": (
        "var m: Map[Int, Int] = {}",
        "m = m.insert(i, i)",
        "Map size exceeds limit (21 > 20)",
    ),
    "map in a map": (
        "var m: Map[Int, Map[Int, Int]] = {0: {}}",
        "m = {0: m[0].insert(i, i)}",
        "Map size exceeds limit (21 > 20)",
    ),
    "vec in a record": (
        "let v: Vec[Int] = vec_new()\n    let t = (0, v)",
        "vec_push(t.1, i)",
        "Vec size exceeds limit (21 > 20)",
    ),
    "set in an option": (
        "let s: Set[Int] = set_new()\n    let t = Some(s)",
        "set_add(unwrap(t), i)",
        "Set size exceeds limit (21 > 20)",
    ),
    "mutable map by index": (
        "var m: MutableMap[Int, Int] = mutable_map_new()",
        "m[i] = i",
        "MutableMap size exceeds limit (21 > 20)",
    ),
    "array": (
        "var n = 1\n    var a = array_new(n, 0)",
        "n = n * 2\n        a = array_new(n, 0)",
        "Array size exceeds limit (32 > 20)",
    ),
    "integer": ("var n = 3", "n = n * n", "Integer exceeds maximum size"),
    "integer in a list": (
        "var xs = [3]",
        "xs = [xs[0] * xs[0]]",
        "Integer exceeds maximum size",
    ),
    "integer a builtin makes": (
        "var xs = [3]",
        "xs = [multiply(xs[0], xs[0])]",
        "Integer exceeds maximum size",
    ),
    "integer JSON holds": (
        'var j = json_parse("1")',
        'j = json_parse(f"{i}{i}{i}{i}{i}{i}{i}{i}{i}{i}")',
        "Integer exceeds maximum size (",
    ),
    "complement": (
        "var n = 9223372036854775807\n    n = n * 2 + 1",
        "n = ~n",
        "Integer exceeds maximum size (65 bits)",
    ),
}

PROGRAM = """
type Box = Box(text: String, items: List[Int])

@untested("stopped by a limit")
func main() -> Unit
    {SETUP}
    var i = 10
    while i < 50 do
        {STEP}
        i = i + 1
    end while
end func
"""


@pytest.fixture
def every_value_is_within_the_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    """Walk what the interpreter only looks at the size of, and expect nothing."""
    check_size = Interpreter._check_value_size

    def checked(self, value, location):
        check_size(self, value, location)
        try:
            self._check_collection_limits([value], location)
        except RuntimeLimitError as error:
            raise AssertionError(f"a value over a limit was made: {error}") from error

    monkeypatch.setattr(Interpreter, "_check_value_size", checked)


@pytest.mark.parametrize("case", OVER_THE_LIMIT)
@pytest.mark.usefixtures("every_value_is_within_the_limits")
def test_nothing_over_a_limit_can_be_made(case: str) -> None:
    setup, step, message = OVER_THE_LIMIT[case]
    result = geno.run(
        PROGRAM.replace("{SETUP}", setup).replace("{STEP}", step),
        config=geno.RunConfig(
            capabilities={"print"},
            max_collection_size=SIZE_LIMIT,
            max_integer_bits=BITS_LIMIT,
        ),
    )

    assert not result.ok
    assert message in result.diagnostics[0].message


def _interpreter(source: str, size_limit: int = 5) -> Interpreter:
    interpreter = Interpreter(
        check_examples=False,
        sandbox_config=SandboxConfig(max_collection_size=size_limit),
    )
    interpreter.run(parse(source), execute_main=False)
    return interpreter


TAKES_A_BOX = """
type Box = Box(items: List[List[Int]])

func keep(box: Box) -> Int
    return 0
end func

func kept(boxes: Array[Box]) -> Int
    let made = json_parse("{}")
    return 0
end func
"""


def test_what_a_host_passes_is_walked() -> None:
    interpreter = _interpreter(TAKES_A_BOX)
    box = ConstructorValue("Box", {"items": [[0] * 6]})

    with pytest.raises(RuntimeLimitError, match="List size exceeds limit"):
        interpreter.call_function(interpreter.global_env.lookup("keep"), [box])


def test_what_a_host_function_returns_or_changes_is_walked() -> None:
    interpreter = _interpreter(TAKES_A_BOX)
    boxes = ArrayValue([ConstructorValue("Box", {"items": []})])

    def returns(_text):
        return ConstructorValue("Ok", {"value": [[0] * 6]})

    def changes(_text):
        boxes[0] = ConstructorValue("Box", {"items": [[0] * 6]})
        return ()

    for host in (returns, lambda _text: {"a": [[0] * 6]}):
        interpreter._builtin_functions["json_parse"] = BuiltinFunction(
            "json_parse", host, 1, ["text"]
        )
        interpreter.global_env.bind(
            "json_parse", interpreter._builtin_functions["json_parse"]
        )
        interpreter._prelude_bindings["json_parse"] = interpreter._builtin_functions[
            "json_parse"
        ]
        with pytest.raises(RuntimeLimitError, match="List size exceeds limit"):
            interpreter.call_function(interpreter.global_env.lookup("kept"), [boxes])

    with pytest.raises(RuntimeLimitError, match="List size exceeds limit"):
        interpreter._call_function(
            BuiltinFunction("host", changes, 1, ["boxes"]), [boxes], trusted=True
        )


LOOPS = """
type Item = Item(id: Int, name: String)

func pick(items: List[Item], i: Int) -> Item
    example [Item(1, "a")], 0 -> Item(1, "a")
    return items[i]
end func

func main() -> Int
    let items = [Item(i, "x") for i in range(0, {N})]
    let seen: Set[Int] = set_from_list(range(0, {N}))
    var index: MutableMap[Int, Int] = mutable_map_new()
    var total = 0
    var i = 0
    while i < items.length() do
        index[i] = i
        if i in seen then
            total = total + pick(items, i).id + mutable_map_size(index)
        end if
        i = i + 1
    end while
    return total
end func
"""


def test_a_call_does_not_walk_a_collection_the_program_made(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    walked = 0
    walk = Interpreter._check_collection_limits

    def counting(self, roots, location):
        nonlocal walked
        walked += sum(len(root) for root in roots if isinstance(root, (list, VecValue)))
        walk(self, roots, location)

    monkeypatch.setattr(Interpreter, "_check_collection_limits", counting)
    n = 300
    result = geno.run(LOOPS.replace("{N}", str(n)))

    assert result.ok
    assert result.value_raw == n * (n - 1) // 2 + n * (n + 1) // 2
    # `range`'s own results; a call per item would walk n * n items.
    assert walked <= 10 * n
