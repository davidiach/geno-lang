"""Random programs whose values are shared, kept and then written.

Each program binds records, nested and recursive records, lists, maps, tuples,
Options and Arrays of records, keeps them in closures, literals, loop and
pattern variables, and writes their fields through ``var`` bindings. It also calls
lambdas that write a captured variable between two operands of an expression.
It prints every variable after every write, so a write that shows through a
variable that should have kept its value changes the output.
"""

import random
from collections.abc import Callable
from dataclasses import dataclass

TYPES = """\
type P = P(x: Int, t: List[Int])
type R = R(p: P, k: Int)
type W = W(r: R, ps: List[P], m: Map[String, P], tp: (P, R), a: Array[P], o: Option[P])
type N = N(v: Int, p: P, kids: List[N], one: Option[N])

@untested("aliasing")
func same[T](value: T) -> T
    return value
end func

@untested("aliasing")
func held(p: P) -> () -> P
    return fn() -> p
end func

@untested("aliasing")
func changed(p: P) -> P
    var q = p
    q.x += 5000
    return q
end func

@untested("aliasing")
func change_slot(a: Array[P], p: P) -> Unit with mutation
    var slots = a
    slots[0] = p
    slots[1].x = p.x + 1
end func
"""

SPELLING = {
    "LP": "List[P]",
    "LN": "List[N]",
    "MP": "Map[String, P]",
    "TP": "(P, R)",
    "AP": "Array[P]",
    "OP": "Option[P]",
    "ON": "Option[N]",
}
FIELDS = {
    "P": {"x": "Int"},
    "R": {"p": "P", "k": "Int"},
    "W": {"r": "R", "ps": "LP", "m": "MP", "tp": "TP", "a": "AP", "o": "OP"},
    "N": {"v": "Int", "p": "P", "kids": "LN", "one": "ON"},
}
# What one step of a field write's path reaches in a container.
STEPS = {
    "LP": [("[0]", "P")],
    "LN": [("[0]", "N")],
    "MP": [('["a"]', "P")],
    "AP": [("[0]", "P"), ("[1]", "P")],
    "TP": [(".0", "P"), (".1", "R")],
}
# Where a lambda writes an Int below a variable of each type.
WRITTEN = {
    "P": ".x",
    "R": ".p.x",
    "W": ".ps[0].x",
    "N": ".p.x",
    "LP": "[0].x",
    "LN": "[0].v",
    "MP": '["a"].x',
}
BOUND_TYPES = ["P", "P", "P", "R", "R", "W", "N", "N", "LP", "LN", "MP", "TP", "AP"]


@dataclass(frozen=True)
class Name:
    """A name in scope: what it holds and how it was bound.

    A "keeper" is a lambda that stores its argument, and a "writer" one that
    writes a field of a variable it captures.
    """

    text: str
    type: str
    kind: str  # "var", "let", "keeper" or "writer"


class AliasingProgram:
    """Builds the program for one seed.

    Two places show later writes, as the language says: a pattern variable that
    names all that a ``var`` holds, and a ``for`` loop over a ``var``. Without
    *live* the program has neither, so every value it reads stays as it was.
    """

    def __init__(self, seed: int, live: bool = True) -> None:
        self.random = random.Random(seed)
        self.live = live
        self.count = 0

    def source(self) -> str:
        helper = self.block([Name("a", "W", "let"), Name("b", "P", "let")], 5, 1)
        scope: list[Name] = []
        body = self.block(scope, 14, 2)
        call = f"print(kept({self.value('W', scope)}, {self.value('P', scope)}))"
        return "\n".join(
            [
                TYPES,
                '@untested("aliasing")',
                "func kept(a: W, b: P) -> P with io, mutation",
                *_indented(helper),
                "    return b",
                "end func",
                "",
                "func main() -> Unit with io, mutation",
                *_indented([*body, call, *self.prints(scope)]),
                "end func",
                "",
            ]
        )

    def fresh(self, prefix: str) -> str:
        self.count += 1
        return f"{prefix}{self.count}"

    def prints(self, scope: list[Name]) -> list[str]:
        shown = [name.text for name in scope if name.kind in ("var", "let")]
        return [f"print({text})" for text in shown[-7:]]

    # -- expressions ------------------------------------------------------

    def value(self, type_: str, scope: list[Name], depth: int = 3) -> str:
        """An expression of *type_* that reads what *scope* holds."""
        choose = self.random.choice
        if type_ == "RUN":
            writers = [name.text for name in scope if name.kind == "writer"]
            return f"{choose(writers)}()" if writers else "0"
        options: list[Callable[[], str]] = []
        held = [name.text for name in scope if name.type == type_]
        if held:
            options += [lambda: choose(held)] * 4
        if depth:
            for owner, fields in FIELDS.items():
                if any(name.type == owner for name in scope):
                    options += [
                        lambda owner=owner, field=field: (
                            f"{self.value(owner, scope, depth - 1)}.{field}"
                        )
                        for field, held_type in fields.items()
                        if held_type == type_
                    ]
            options += [
                lambda form=form: self._filled(form, scope, depth - 1)
                for form in _FORMS[type_]
            ]
        return choose(options)() if options else self.new(type_)

    def _filled(self, form: str, scope: list[Name], depth: int) -> str:
        """*form* with each ``<T>`` replaced by a value of that type."""
        before, *rest = form.split("<")
        parts = [before]
        for piece in rest:
            type_, text = piece.split(">", 1)
            parts += [self.value(type_, scope, depth), text]
        return "".join(parts)

    def new(self, type_: str) -> str:
        """A literal that shares nothing."""
        self.count += 1
        n = self.count
        p = f"P({n}, [{n}])"
        return {
            "P": p,
            "R": f"R({p}, {n})",
            "W": f'W(R({p}, 1), [{p}], {{"a": {p}}}, ({p}, R({p}, 2)), '
            f"array_new(2, {p}), Some({p}))",
            "N": f"N({n}, {p}, [N({n}, {p}, [], None)], None)",
            "LP": f"[{p}]",
            "LN": f"[N({n}, {p}, [], None)]",
            "MP": f'{{"a": {p}}}',
            "TP": f"({p}, R({p}, 3))",
            "AP": f"array_new(2, {p})",
            "OP": f"Some({p})",
            "ON": f"Some(N({n}, {p}, [], None))",
        }[type_]

    # -- statements -------------------------------------------------------

    def block(self, scope: list[Name], size: int, depth: int) -> list[str]:
        """Statements that add their bindings to *scope*."""
        lines: list[str] = []
        for _ in range(size):
            kinds = [self.binding, self.binding, self.write, self.write, self.write]
            kinds += [self.destructure, self.closure, self.keeper, self.writer]
            kinds += [self.writer, self.observe, self.observe]
            kinds += [self.stored, self.nested, self.nested] if depth else []
            lines += self.random.choice(kinds)(scope, depth)
        return lines

    def binding(self, scope: list[Name], depth: int) -> list[str]:
        type_ = self.random.choice(BOUND_TYPES)
        keyword = self.random.choice(["let", "var", "var"])
        value = self.value(type_, scope)
        name = self.fresh("v")
        scope.append(Name(name, type_, keyword))
        return [f"{keyword} {name}: {SPELLING.get(type_, type_)} = {value}"]

    def destructure(self, scope: list[Name], depth: int) -> list[str]:
        keyword = self.random.choice(["let", "var"])
        first, second = self.fresh("d"), self.fresh("d")
        if self.random.random() < 0.5:
            line = f"{keyword} ({first}, {second}) = {self.value('TP', scope)}"
            scope.append(Name(second, "R", keyword))
        else:
            line = f"{keyword} R({first}, {second}) = {self.value('R', scope)}"
        scope.append(Name(first, "P", keyword))
        return [line]

    def closure(self, scope: list[Name], depth: int) -> list[str]:
        name = self.fresh("c")
        line = f"let {name} = fn() -> {self.value('P', scope)}"
        scope.append(Name(f"{name}()", "P", "let"))
        return [line]

    def keeper(self, scope: list[Name], depth: int) -> list[str]:
        """A lambda that keeps its argument in a variable, and that variable."""
        type_ = self.random.choice(["P", "R", "N"])
        kept = self.fresh("k")
        lines = [
            f"var {kept}: {type_} = {self.value(type_, scope)}",
            f"let keep_{kept} = fn(value: {type_}) do",
            f"    {kept} = value",
            f"    return {self.count}",
            "end fn",
        ]
        scope += [
            Name(kept, type_, "let"),
            Name(f"keep_{kept}", f"keeps {type_}", "keeper"),
        ]
        return lines

    def writer(self, scope: list[Name], depth: int) -> list[str]:
        """A lambda that writes a field of a variable it captures."""
        targets = [n for n in scope if n.kind == "var" and n.type in WRITTEN]
        if not targets:
            return []
        target = self.random.choice(targets)
        path = target.text + WRITTEN[target.type]
        name = self.fresh("w")
        scope.append(Name(name, f"writes {target.text}", "writer"))
        return [
            f"let {name} = fn() do",
            f"    {path} += 10000",
            "    return 0",
            "end fn",
        ]

    def observe(self, scope: list[Name], depth: int) -> list[str]:
        """Read a variable in one expression before a lambda writes it there."""
        writers = [name for name in scope if name.kind == "writer"]
        if not writers:
            return []
        writer = self.random.choice(writers)
        held = next(name for name in scope if writer.type == f"writes {name.text}")
        forms = self.random.sample(_OBSERVED[held.type] + _OBSERVED[""], 3)
        return [
            f"print({form.replace('V', held.text).replace('F', writer.text)})"
            for form in forms
        ]

    def stored(self, scope: list[Name], depth: int) -> list[str]:
        """Store into an Array, whose slots are shared by every holder."""
        arrays = [n.text for n in scope if n.type == "AP"]
        if not arrays:
            return []
        array = self.random.choice(arrays)
        return [
            f"change_slot({array}, {self.value('P', scope)})",
            *self.prints(scope),
        ]

    def nested(self, scope: list[Name], depth: int) -> list[str]:
        """A block whose own variable is bound to a part of something else."""
        name = self.fresh("e")
        opened, pattern, type_, source = self.random.choice(
            [
                ("for", "{}", "P", "LP"),
                ("for", "{}", "N", "LN"),
                ("if", "Some({})", "P", "OP"),
                ("if", "R({}, _)", "P", "R"),
                ("if", "N(p: {}, ..)", "P", "N"),
                ("if", "[{}, ...]", "P", "LP"),
                ("if", "({}, _)", "P", "TP"),
                ("match", "{}", "P", "P"),
                ("match", "{}", "W", "W"),
            ]
        )
        value, bound = self.value(source, scope), pattern.format(name)
        variables = [n.text for n in scope if n.type == source and n.kind == "var"]
        if opened == "match" and variables:
            value = self.random.choice(variables)
        if not self.live and opened in ("for", "match"):
            value = f"same({value})"
        inner = [*scope, Name(name, type_, "let")]
        body = [*self.block(inner, 3, depth - 1), *self.prints(inner)]
        if opened == "for":
            return [f"for {bound} in {value} do", *_indented(body), "end for"]
        if opened == "if":
            return [f"if let {bound} = {value} then", *_indented(body), "end if"]
        arm = [f"| {bound} ->", *_indented(body)]
        return [f"match {value} with", *_indented(arm), "end match"]

    def write(self, scope: list[Name], depth: int) -> list[str]:
        """Assign a variable, or a field at the end of a path through it."""
        variables = [name for name in scope if name.kind == "var"]
        if not variables:
            return []
        variable = self.random.choice(variables)
        path, type_, parent = variable.text, variable.type, None
        while type_ in FIELDS or type_ in STEPS:
            stop = parent is not None and self.random.random() < 0.3
            if stop or (type_ in STEPS and self.random.random() < 0.1):
                break
            if type_ in FIELDS:
                field, reached = self.random.choice(list(FIELDS[type_].items()))
                parent, path, type_ = (path, type_), f"{path}.{field}", reached
            else:
                step, reached = self.random.choice(STEPS[type_])
                parent, path, type_ = None, path + self._step(step, scope), reached
        if parent is None and path != variable.text:
            # Only a field, or an Array's slot, can be assigned.
            field = "x" if type_ == "P" else "k" if type_ == "R" else "v"
            parent, path, type_ = (path, type_), f"{path}.{field}", "Int"
        return [
            f"{path} = {self._written(type_, parent, scope)}",
            *self.prints(scope),
        ]

    def _step(self, step: str, scope: list[Name]) -> str:
        """The path's *step*, sometimes with an index that writes."""
        writers = [name.text for name in scope if name.kind == "writer"]
        if step == "[0]" and writers and self.random.random() < 0.3:
            return f"[{self.random.choice(writers)}()]"
        return step

    def _written(
        self, type_: str, parent: tuple[str, str] | None, scope: list[Name]
    ) -> str:
        """A value to store, which often holds or keeps the part it goes into."""
        if parent is not None and self.random.random() < 0.5:
            part, part_type = parent
            keepers = [n.text for n in scope if n.type == f"keeps {part_type}"]
            if type_ == "Int" and keepers:
                return f"{self.random.choice(keepers)}({part})"
            if type_ == "LN" and part_type == "N":
                return self.random.choice(
                    [f"[{part}]", f"{part}.kids + [{part}]", f"[same({part})]"]
                )
            if type_ == "ON" and part_type == "N":
                return f"Some({part})"
        if type_ == "Int":
            self.count += 1
            return str(self.count)
        return self.value(type_, scope)


# What reads the variable V before F(), which writes it, is called.
_OBSERVED = {
    "": ['f"{V} {F()} {V}"', "(V, F(), V)", "V == same(V) or F() == 0"],
    "P": [
        "V == P(F(), V.t)",
        "V in [P(F(), []), same(V)]",
        "V with (t: [F()])",
        "match V with | P(_, t) when F() > 0 -> [] | P(x, t) -> [x] end match",
    ],
    "R": ["V with (k: F())", "V == R(V.p, V.k + F())"],
    "W": ["(V with (r: R(V.r.p, F()))).ps"],
    "N": ["V with (v: F())", "[V, N(F(), V.p, [], None)]"],
    "LP": [
        "V + [P(F(), [])]",
        "V.append(P(F(), []))",
        "V[F()]",
        "V[F():2]",
        "[z.x for z in V if F() == 0]",
        "V |> concat([P(F(), [])])",
    ],
    "LN": ["V + [N(F(), P(0, []), [], None)]", "V[F()].v"],
    "MP": ['V.insert("z", P(F(), []))', 'V[if F() == 0 then "a" else "" end if]'],
}
_FORMS = {
    "P": [
        "<LP>[0]",
        "<AP>[1]",
        "<TP>.0",
        '<MP>["a"]',
        "<OP>.unwrap_or(<P>)",
        "same(<P>)",
        "changed(<P>)",
        "held(<P>)()",
        "(<P> with (x: 77))",
        "(if <P>.x > 50 then <P> else <P> end if)",
        "(match <TP> with | (z, _) -> z end match)",
        "(fn(q: P) -> q)(<P>)",
        "P(<RUN>, [<RUN>])",
        "<LP>[<RUN>]",
        "(<P> with (x: <RUN>))",
        "(if <P> == P(<RUN>, [1]) then <P> else <P> end if)",
        "(match <P> with | P(_, t) when <RUN> > 0 -> P(0, t) | P(x, t) -> P(x, t) end match)",
    ],
    "R": [
        "<TP>.1",
        "R(<P>, 4)",
        "(<R> with (p: <P>))",
        "same(<R>)",
        "R(<P>, <RUN>)",
        "(<R> with (k: <RUN>))",
    ],
    "W": ["W(<R>, <LP>, <MP>, <TP>, <AP>, <OP>)", "(<W> with (r: <R>))", "same(<W>)"],
    "N": [
        "<LN>[0]",
        "N(5, <P>, <LN>, <ON>)",
        "(<N> with (kids: <LN>))",
        "<ON>.unwrap_or(<N>)",
    ],
    "LP": [
        "[<P>, <P>]",
        "<LP>.append(<P>)",
        "(<LP> + <LP>)",
        "<LP>[0:2]",
        "[z for z in <LP>]",
        "array_to_list(<AP>)",
        "<LP>.map(fn(z) -> z)",
        "<LP>.reverse()",
        "<MP>.values()",
        "(<LP> + [<P>])",
        "(<LP> + [P(<RUN>, [])])",
        "<LP>.append(P(<RUN>, []))",
        "<LP>[<RUN>:2]",
        "[z for z in same(<LP>) if <RUN> == 0]",
        "(<LP> |> concat([P(<RUN>, [])]))",
    ],
    "LN": ["[<N>]", "<LN>.append(<N>)", "(<LN> + [<N>])"],
    "MP": [
        '{"a": <P>, "b": <P>}',
        '<MP>.insert("c", <P>)',
        '<MP>.insert("c", P(<RUN>, []))',
    ],
    "TP": ["(<P>, <R>)"],
    "AP": ["array_from_list([<P>, <P>])", "array_new(2, <P>)"],
    "OP": ["Some(<P>)", "<LP>.first()", '<MP>.get("a")'],
    "ON": ["Some(<N>)", "<LN>.first()"],
}


def _indented(lines: list[str]) -> list[str]:
    return [f"    {line}" for line in lines]
