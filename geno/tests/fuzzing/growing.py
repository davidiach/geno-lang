"""Random programs that build lists and maps, and keep them on the way.

Each program grows lists of numbers, lists of lists, lists of records and maps
with every form the compilers can turn into a change in place. In between it
keeps the collection in bindings, literals, closures, Arrays and functions, or
iterates over it. It prints every variable as it goes, so a change in place
that shows through another variable changes the output.
"""

import random

HELPERS = """\
type Box = Box(xs: List[Int], rows: List[List[Int]])
type P = P(x: Int)

@untested("growing")
func same[T](value: T) -> T
    return value
end func

@untested("growing")
func longer(xs: List[Int]) -> List[Int]
    var ys = xs
    ys = ys + [7]
    return ys
end func

@untested("growing")
func keep(slots: Array[List[Int]], xs: List[Int]) -> Int with mutation
    var kept = slots
    kept[0] = xs
    return length(xs)
end func
"""

SPELLING = {
    "L": "List[Int]",
    "R": "List[List[Int]]",
    "Q": "List[P]",
    "M": "Map[String, Int]",
    "N": "Map[String, List[Int]]",
}
START = {"L": "[1]", "R": "[[1]]", "Q": "[P(1)]", "M": '{"a": 1}', "N": '{"a": [1]}'}
# What a collection of each type holds, and the key a map takes.
ELEMENT = {"L": "I", "R": "L", "Q": "P", "M": "I", "N": "L"}
READS = {
    "I": [
        "length(<L>)",
        "length(<R>)",
        "sum(<L>)",
        "<L>.first().unwrap_or(0)",
        "<L>.fold(0, fn(a, b) -> a + b)",
        "(if <I> in <L> then 1 else 2 end if)",
        "(match <L>.get(1) with | Some(v) -> v | None -> 0 end match)",
        "(match <L> with | [h, ...t] -> h + length(t) | _ -> 0 end match)",
        "map_size(<M>)",
        '<M>.get("a").unwrap_or(5)',
        'map_get_or(map: <M>, key: "b", default: <I>)',
        "length(to_string(<M>))",
        "keep(slots, <L>)",
        "<Q>.last().unwrap_or(P(3)).x",
    ],
    "L": [
        "[<I>]",
        "[<I>, <I>]",
        "(<L> + [<I>])",
        "<L>.reverse()",
        "list_drop(<L>, 1)",
        "<L>.map(fn(z) -> z + 1)",
        "[z for z in <L>]",
        "longer(<L>)",
        "same(<L>)",
        "slots[0]",
        "<R>.first().unwrap_or([])",
        '<N>.get("a").unwrap_or(<L>)',
        "<M>.values()",
        "(if <I> > 3 then <L> else <L> end if)",
    ],
    "R": ["[<L>]", "[<L>, <L>]", "same(<R>)", "<N>.values()", "Box(<L>, <R>).rows"],
    "Q": ["[P(<I>)]", "same(<Q>)", "<Q>.reverse()", "<Q>[0:2]"],
    "M": ['{"b": <I>}', "same(<M>)", '<M>.remove("b")', '<M>.insert("c", <I>)'],
    "N": ['{"b": <L>}', "same(<N>)", '<N>.insert("c", <L>)'],
    "P": ["P(<I>)", "<Q>.first().unwrap_or(P(4))"],
}
ADDS_ONE = [
    "{0} = {0} + [<E>]",
    "{0} += [<E>]",
    "{0} = concat({0}, [<E>])",
    "{0} = append({0}, <E>)",
    "{0} = {0}.append(<E>)",
]
ADDS_MANY = ["{0} += [<E>, <E>]", "{0} = {0} + <C>", "{0} = {0}.concat(<C>)"]
INSERTS = [
    "{0} = {0}.insert({1}, <E>)",
    "{0} = map_insert(map: {0}, key: {1}, value: <E>)",
]


class GrowingProgram:
    """Builds the program for one seed."""

    def __init__(self, seed: int) -> None:
        self.random = random.Random(seed)
        self.count = 0
        # Each variable in scope with its type. Only a "var" can grow.
        self.scope: list[tuple[str, str, bool]] = []

    def source(self) -> str:
        built = self._function("func built(n: Int) -> List[Int] with io, mutation", 8)
        main = self._function("func main() -> Unit with io, mutation", 14)
        return "\n".join([HELPERS, '@untested("growing")', *built, "", *main, ""])

    def _function(self, header: str, size: int) -> list[str]:
        self.scope = []
        self.early = self.fresh("early") if "built" in header else None
        lines = ["var slots: Array[List[Int]] = array_new(2, [0])"]
        if self.early is not None:
            lines += [f"var {self.early} = 0"]
        for type_ in self.random.sample(sorted(SPELLING), 3):
            lines += self._declare(type_, START[type_])
        lines += self._block(size, 2)
        if self.early is None:
            lines += ["print(built(0))", "print(built(1))", *self._shown()]
        else:
            lines += [f"return {self._value('L', 2)}"]
        return [header, *_indented(lines), "end func"]

    def fresh(self, prefix: str) -> str:
        self.count += 1
        return f"{prefix}{self.count}"

    def _shown(self) -> list[str]:
        return [f"print({name})" for name, _, _ in self.scope[-6:]] + ["print(slots)"]

    def _named(self, *types: str) -> list[tuple[str, str]]:
        return [(name, type_) for name, type_, _ in self.scope if type_ in types]

    def _declare(self, type_: str, value: str) -> list[str]:
        keyword = self.random.choice(["var", "var", "let"])
        name = self.fresh("x")
        self.scope.append((name, type_, keyword == "var"))
        return [f"{keyword} {name}: {SPELLING[type_]} = {value}"]

    def _value(self, type_: str, depth: int = 2) -> str:
        """An expression of *type_*, often one that reads a variable."""
        held = [name for name, _ in self._named(type_)]
        if held and (depth == 0 or self.random.random() < 0.4):
            return self.random.choice(held)
        if depth == 0:
            return {"I": str(self.random.randrange(9)), "P": "P(2)", **START}[type_]
        return self._filled(self.random.choice(READS[type_]), depth - 1)

    def _filled(self, form: str, depth: int) -> str:
        """*form* with each ``<T>`` replaced by a value of that type."""
        before, *rest = form.replace("<", "\0<").split("\0")
        parts = [before]
        for piece in rest:
            if piece[2:3] == ">":
                parts += [self._value(piece[1], depth), piece[3:]]
            else:
                parts.append(piece)
        return "".join(parts)

    def _block(self, size: int, depth: int) -> list[str]:
        kinds = [self._grow] * 6 + [self._bind, self._bind, self._assign]
        kinds += [self._write, self._loop, self._loop, self._branch]
        lines: list[str] = []
        outer = list(self.scope)
        for _ in range(size):
            lines += self.random.choice(kinds)(depth)
            if self.random.random() < (0.4 if depth == 2 else 0.15):
                lines += self._shown()
        if depth < 2:
            self.scope = outer
        return lines

    def _grow(self, depth: int, only: str | None = None) -> list[str]:
        targets = [
            (name, type_)
            for name, type_, grows in self.scope
            if grows and only in (None, name)
        ]
        if not targets:
            return []
        name, type_ = self.random.choice(targets)
        if type_ in "MN":
            form = self.random.choice(INSERTS)
            key = self.random.choice(['"a"', '"b"', "to_string(<I>)"])
            form, size = form.format(name, key), f"map_size({name})"
        else:
            form = self.random.choice(ADDS_ONE * 2 + ADDS_MANY).format(name)
            size = f"length({name})"
        form = form.replace("<E>", f"<{ELEMENT[type_]}>").replace("<C>", f"<{type_}>")
        line = self._filled(form, 2)
        # Loops and doubling would otherwise make the output very long.
        return [f"if {size} < 9 then", f"    {line}", "end if"]

    def _bind(self, depth: int) -> list[str]:
        """Keep what a variable holds: in another one, a literal or a closure."""
        kind = self.random.randrange(7)
        if kind == 0:
            name, read = self.fresh("f"), self.fresh("x")
            value = self._value("L", self.random.randrange(2))
            self.scope += [(f"{name}()", "L", False), (read, "L", False)]
            return [f"let {name} = fn() -> {value}", f"let {read} = {name}()"]
        if kind == 1:
            name = self.fresh("t")
            line = f"let {name} = ({self._value('L')}, {self._value('R')})"
            self.scope += [(f"{name}.0", "L", False), (f"{name}.1", "R", False)]
            return [line]
        if kind == 2:
            name = self.fresh("g")
            variables = [n for n, type_, grows in self.scope if type_ == "L" and grows]
            if variables:
                target = self.random.choice(variables)
                return [
                    f"let {name} = fn() do",
                    f"    {target} = {target} + [8]",
                    "    return 1",
                    "end fn",
                    f"print({name}())",
                ]
        if kind == 3:
            value = self._value("L", self.random.randrange(3))
            return [f"slots[{self.random.randrange(2)}] = {value}"]
        if kind == 6:
            lists = self._named("L")
            name = self.random.choice(lists)[0] if lists else "[3]"
            keeps = [n for n, type_, grows in self.scope if type_ == "R" and grows]
            return [f"{n} += [{name}]" for n in keeps[:1]] + self._grow(depth, name)
        type_ = self.random.choice(sorted(SPELLING))
        value = START[type_] if kind == 4 else self._value(type_)
        return self._declare(type_, value)

    def _assign(self, depth: int) -> list[str]:
        targets = [(name, type_) for name, type_, grows in self.scope if grows]
        if not targets:
            return []
        name, type_ = self.random.choice(targets)
        return [f"{name} = {self._value(type_)}"]

    def _write(self, depth: int) -> list[str]:
        """Write a field of a record that a list holds."""
        targets = [name for name, type_, grows in self.scope if type_ == "Q" and grows]
        if not targets:
            return []
        name = self.random.choice(targets)
        return [
            f"if length({name}) > 0 then",
            f"    {name}[length({name}) - 1].x = {self._value('I')}",
            "end if",
        ]

    def _loop(self, depth: int) -> list[str]:
        if depth == 0:
            return []
        item = self.fresh("i")
        iterable, pattern, bound = self.random.choice(
            [
                ("[1, 2]", item, [(item, "I")]),
                ("<L>", item, [(item, "I")]),
                ("<R>", item, [(item, "L")]),
                ("<L>.enumerate()", f"({item}, {item}v)", [(item, "I")]),
                ("zip(<L>, <R>)", f"({item}, {item}v)", [(f"{item}v", "L")]),
                ("<M>.entries()", f"(_, {item})", [(item, "I")]),
                ("<N>.values()", item, [(item, "L")]),
                ("<L>.slice(0, 3)", item, [(item, "I")]),
                ("<R>.list_flatten()", item, [(item, "I")]),
            ]
        )
        iterable = self._filled(iterable, 0)
        outer = list(self.scope)
        self.scope += [(name, type_, False) for name, type_ in bound]
        body = self._block(3, depth - 1)
        if self.random.random() < 0.5:
            body += self._grow(depth, iterable.split(".")[0])
        if self.random.random() < 0.3:
            leave = self.random.choice(["break", "continue"])
            body += [f"if {self._value('I')} > 4 then", f"    {leave}", "end if"]
            body += self._grow(depth)
        if self.early is not None and self.random.random() < 0.5:
            body += [
                f"{self.early} += 1",
                f"if {self.early} > 2 + n then",
                f"    return {self._value('L')}",
                "end if",
                *self._grow(depth),
            ]
        self.scope = outer
        return [f"for {pattern} in {iterable} do", *_indented(body), "end for"]

    def _branch(self, depth: int) -> list[str]:
        if depth == 0:
            return []
        then, other = self._block(2, depth - 1), self._block(2, depth - 1)
        return [
            f"if {self._value('I')} > 3 then",
            *_indented(then or ["print(1)"]),
            "else",
            *_indented(other or ["print(2)"]),
            "end if",
        ]


def _indented(lines: list[str]) -> list[str]:
    return [f"    {line}" for line in lines]
