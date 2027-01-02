"""Random programs whose parts get their types from the place they stand in.

Each value has a declared type, and a Float in it may be written as an Int. The
generator knows what the value prints, so a backend that leaves an Int, or a
checker that refuses the program or gives it another type, is found.
"""

from __future__ import annotations

import os
import random

import pytest

from geno.tests.test_backend_parity import (
    HAS_NODE,
    _compiled_js_output,
    _compiled_python_output,
    _interpreter_output,
)

PROGRAMS = 1000 if os.environ.get("GENO_FUZZ_DEEP") == "1" else 40

PRELUDE = """type Box[T] = Box(v: T)
type Chain[T] = End | Link(head: T, rest: Chain[T])
type Pair[A, B] = Pair(a: A, b: B)
trait Shape
    func area(self) -> Float
    func scaled(self, by: Float = 2) -> Float
end trait
type Sq = Sq(side: Int)
impl Shape for Sq
    func area(self) -> Float
        example Sq(2) -> 2.0
        return self.side
    end func
    func scaled(self, by: Float) -> Float
        example Sq(2), 1.0 -> 2.0
        return self.side * by
    end func
end impl
func apply[A, B](f: (A) -> B, x: A) -> B
    example fn(x: Int) -> x + 1, 1 -> 2
    return f(x)
end func
"""

# A type is its constructor's name and its arguments; a value is its source text
# and what it prints as part of another value.
Type = tuple
LEAVES: list[Type] = [("Float",), ("Float",), ("Int",), ("String",), ("Bool",)]
SHAPES = [
    *("List", "List", "Option", "Result", "Map", "Tuple", "Box", "Pair", "Chain"),
    *("Array", "Vec", "Set", "Function"),
]
INVARIANT = ("Box", "Pair", "Chain", "Array", "Vec", "Set")


class _Programs:
    def __init__(self, seed: int) -> None:
        self.random = random.Random(seed)
        # How every Float is written in the argument of a generic function that
        # cannot mix the spellings.
        self.floats: str | None = None

    def type(self, depth: int) -> Type:
        shape = self.random.choice(SHAPES)
        if depth == 0:
            return self.random.choice(LEAVES)
        if shape == "Set":
            return ("Set", self.random.choice(LEAVES[:4]))
        count = {"Tuple": self.random.randint(2, 3), "Pair": 2}.get(shape, 1)
        return (shape, *(self.type(depth - 1) for _ in range(count)))

    def written(self, type_: Type) -> str:
        arguments = ", ".join(map(self.written, type_[1:]))
        return {
            "Tuple": f"({arguments})",
            "Map": f"Map[String, {arguments}]",
            "Result": f"Result[{arguments}, String]",
            "Function": f"(Int) -> {arguments}",
        }.get(type_[0], f"{type_[0]}[{arguments}]" if arguments else type_[0])

    def values(self, type_: Type, most: int = 3) -> list[tuple[str, str]]:
        return [self.value(type_) for _ in range(self.random.randint(0, most))]

    def value(self, type_: Type) -> tuple[str, str]:
        if self.random.random() < 0.8:
            return self.made(type_)
        taken, other = self.made(type_), self.made(type_)
        return self.random.choice(
            [
                (f"(if 1 > 0 then {taken[0]} else {other[0]} end if)", taken[1]),
                (f"(if 0 > 1 then {other[0]} else {taken[0]} end if)", taken[1]),
                (
                    f"(match 1 with | 0 -> {other[0]} | _ -> {taken[0]} end match)",
                    taken[1],
                ),
            ]
        )

    def made(self, type_: Type) -> tuple[str, str]:
        outer = self.floats
        invariant = any(name in str(type_[1:]) for name in INVARIANT)
        if outer is None and invariant and type_[0] in ("Array", "Vec", "Set"):
            # `array_new(2, Link(1, Link(2.5, End)))` is refused: its argument is
            # a mismatch before the expected type is used (spec 7.8).
            self.floats = self.random.choice(["", ".0"])
        try:
            return self.parts(type_)
        finally:
            self.floats = outer

    def parts(self, type_: Type) -> tuple[str, str]:
        pick, number = self.random.choice, self.random.randint(1, 9)
        shape, parts = type_[0], type_[1:]
        if shape == "Int":
            text = "x" * number
            return pick([str(number), f'apply(length, "{text}")']), str(number)
        if shape == "Float" and self.floats is not None:
            return f"{number}{self.floats}", f"{number}.0"
        if shape == "Float":
            forms = [str(number), str(number), f"{number}.0"]
            forms += [f"apply(area, Sq({number}))", f"Sq({number}).scaled(1)"]
            return pick(
                [(form, f"{number}.0") for form in forms] + [("Sq(3).scaled()", "6.0")]
            )
        if shape == "String":
            return pick([('"ab"', '"ab"'), ('apply(reverse, "ba")', '"ab"')])
        if shape == "Bool":
            return pick([("true", "true"), ('apply(is_empty, "a")', "false")])
        if shape in ("List", "Vec"):
            if shape == "List" and parts == (("Int",),) and number > 6:
                return '["a", "bcd"].map(length)', "[1, 3]"
            if shape == "List" and parts == (("Float",),) and number > 6:
                return "[Sq(2), Sq(3)].map(area)", "[2.0, 3.0]"
            items = self.values(parts[0])
            text = f"[{', '.join(item[0] for item in items)}]"
            shown = f"[{', '.join(item[1] for item in items)}]"
            if shape == "List":
                return text, shown
            forms = [f"vec_from_list({text})", f"({text} |> vec_from_list)"]
            return pick(forms), f"Vec({shown})"
        if shape == "Map":
            entries = list(zip("xyz", self.values(parts[0])))
            text = ", ".join(f'"{key}": {value[0]}' for key, value in entries)
            shown = ", ".join(f'"{key}": {value[1]}' for key, value in entries)
            return f"{{{text}}}", f"{{{shown}}}"
        if shape == "Chain":
            text = shown = "End"
            for item in self.values(parts[0]):
                text = f"Link({item[0]}, {text})"
                shown = f"Link(head: {item[1]}, rest: {shown})"
            return text, shown
        first, shown = self.value(parts[0])
        if shape == "Option":
            return pick([("None", "None"), (f"Some({first})", f"Some(value: {shown})")])
        if shape == "Result":
            error = ('Err("e")', 'Err(error: "e")')
            return pick([error, (f"Ok({first})", f"Ok(value: {shown})")])
        if shape == "Box":
            return f"Box({first})", f"Box(v: {shown})"
        if shape == "Array":
            return f"array_new(2, {first})", f"Array([{shown}, {shown}])"
        if shape == "Set":
            first, shown = self.made(parts[0])
            return f"set_from_list([{first}])", f"Set({{{shown}}})"
        if shape == "Function":
            body = pick([f"{first}", f"do return {first} end fn"])
            return f"fn(n) {'' if body[:2] == 'do' else '-> '}{body}", shown
        items = [(first, shown), *map(self.value, parts[1:])]
        text, shown = (", ".join(item[part] for item in items) for part in (0, 1))
        if shape == "Tuple":
            return f"({text})", f"({shown})"
        (left, left_shown), (right, right_shown) = items
        forms = [f"Pair({left}, {right})", f"Pair(b: {right}, a: {left})"]
        return pick(forms), f"Pair(a: {left_shown}, b: {right_shown})"

    def program(self) -> tuple[str, str]:
        """A program, and what it prints."""
        definitions, body, printed = [], [], []
        for index in range(4):
            type_ = self.type(self.random.randint(1, 3))
            while "Function" in str(type_[1:]):
                type_ = self.type(self.random.randint(1, 3))
            (text, shown), name = self.value(type_), self.written(type_)
            other = self.value(type_)[0]
            place = self.random.randint(0, 6)
            function = f'@untested("x")\nfunc f{index}'
            read = f"v{index}"
            if place == 0:
                definitions.append(f"{function}() -> {name}\n    return {text}\n")
                read = f"f{index}()"
            elif place == 1:
                definitions.append(f"{function}(x: {name}) -> {name}\n    return x\n")
                read = f"f{index}({text})"
            elif place == 2:
                head = f"{function}(x: {name} = {text}) -> {name}"
                definitions.append(f"{head}\n    return x\n")
                read = f"f{index}()"
            elif place == 3:
                body += [f"var v{index}: {name} = {other}", f"v{index} = {text}"]
            elif place == 4:
                body.append(f"let v{index}: List[{name}] = [{other}, {text}]")
                read = f"v{index}[1]"
            elif place == 5:
                body.append(f"let (n{index}, v{index}): (Int, {name}) = (1, {text})")
            else:
                body.append(f"let v{index}: {name} = {text}")
            body.append(f"print([{read}{'(1)' if type_[0] == 'Function' else ''}])")
            printed.append(f"[{shown}]\n")
        source = PRELUDE + "".join(f"{text}end func\n" for text in definitions)
        source += "func main() -> Unit with io, mutation\n"
        source += "".join(f"    {line}\n" for line in body) + "end func\n"
        return source, "".join(printed)


@pytest.mark.parametrize("seed", range(PROGRAMS))
def test_a_value_has_the_type_of_its_place_on_every_backend(seed: int) -> None:
    source, expected = _Programs(seed).program()
    backends = [_interpreter_output, _compiled_python_output]
    if HAS_NODE:
        backends.append(_compiled_js_output)
    for backend in backends:
        assert backend(source) == expected, source
