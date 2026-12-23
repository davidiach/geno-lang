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
