"""Expressions whose straightforward Python translation Python rejects."""

import pytest

from geno.tests.test_deep_review_backends import BACKENDS


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("[[1.0], append([a], a * 2.0)]", "[[1.0], [2.0, 4.0]]"),
        ('{"k": append([a], a * 2.0)}', '{"k": [2.0, 4.0]}'),
        ("[[2.5], range(n + 2)]", "[[2.5], [0.0, 1.0, 2.0]]"),
        ("[append(pairs, (2, 2.0))]", "[[(1, 1.0), (2, 2.0)]]"),
        ("[[[1.5]], [append([a], 1.5)]]", "[[[1.5]], [[2.0, 1.5]]]"),
    ],
)
def test_widened_literal_element_may_use_a_fast_path(backend, expression, expected):
    # The fast paths assign a temporary with `:=`, which Python forbids in a
    # comprehension's iterable.
    source = f"""
func main() -> Unit with io
    let a = 2.0
    let n = 1
    let pairs = [(1, 1.0)]
    print({expression})
end func
"""
    assert backend(source) == f"{expected}\n"


def _chain(operator, terms):
    return f" {operator} ".join(terms)


@pytest.mark.parametrize("backend", BACKENDS)
def test_long_operator_chain_runs(backend):
    # CPython parses at most 200 nested parentheses.
    lines = [
        (_chain("+", ["one"] * 250), "250"),
        (_chain("-", ["one"] * 250), "-248"),
        (_chain("*", ["one"] * 250), "1"),
        (_chain("+", ["half"] * 250), "125.0"),
        (_chain("+", ['"ab"'] * 249 + ['"c"']) + ' == "ab"', "false"),
        (_chain("+", ["[one]"] * 60 + ["[half]"]) + " == [half]", "false"),
        (_chain("+", ["note(log, 1)"] * 60), "60"),
        # The 31st operand ends the chain.
        (_chain("and", ["one == 1"] * 30 + ["note(log, 2) == 0"] * 90), "false"),
        ("vec_length(log)", "61"),
        # Positions where an assignment expression or a missing guard matters.
        (f"[x for x in range({_chain('+', ['one'] * 90)}) if x > 88]", "[89]"),
        (f"0 == one * ({_chain('+', ['one'] * 90)})", "false"),
        (f"[1, 2].map(fn(q) -> {_chain('+', ['q'] * 90)})", "[90, 180]"),
    ]
    prints = "\n".join(f"    print({code})" for code, _ in lines)
    source = f"""
func note(log: Vec[Int], n: Int) -> Int with mutation
    example (vec_new(), 1) -> 1
    vec_push(log, n)
    return n
end func

func main() -> Unit with io, mutation
    let one = 1
    let half = 0.5
    let log: Vec[Int] = vec_new()
{prints}
end func
"""
    assert backend(source).splitlines() == [expected for _, expected in lines]
