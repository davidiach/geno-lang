"""`==` compares contents on every backend, however many values it visits."""

import pytest

from geno.api import RunConfig, run
from geno.tests.test_deep_review_backends import BACKENDS

_TYPES = "type P = P(x: Int)\ntype T = Leaf | Node(v: List[Int], rest: T)\n"

# (left, right, equal); the values differ, if at all, only in the last part,
# after enough records for the interpreter to have reused a freed address.
_CASES = [
    ("[P(i) for i in range(4)]", "[P(0), P(1), P(2), P(999)]", False),
    ("[P(i) for i in range(4)]", "[P(0), P(1), P(2), P(3)]", True),
    ("[Ok(1), Ok(2), Ok(3), Ok(4)]", "[Ok(1), Ok(2), Ok(3), Ok(9)]", False),
    ("{1: P(1), 2: P(2), 3: P(3)}", "{1: P(1), 2: P(2), 3: P(4)}", False),
    ("[Some([1]), Some([2]), Some([3])]", "[Some([1]), Some([2]), Some([4])]", False),
    ("(P(1), P(2), P(3), 0)", "(P(1), P(2), P(4), 0)", False),
    ("chain(20, 1)", "chain(20, 2)", False),
    ("chain(20, 1)", "chain(20, 1)", True),
]


@pytest.mark.parametrize("backend", BACKENDS)
def test_values_that_differ_in_the_last_record_are_not_equal(backend):
    checks = "\n".join(f"    print({left} == {right})" for left, right, _ in _CASES)
    source = f"""{_TYPES}
@untested("helper")
func chain(n: Int, last: Int) -> T
    if n == 0 then
        return Node([last], Leaf)
    end if
    return Node([n], chain(n - 1, last))
end func

func main() -> Unit with io
{checks}
end func
"""
    expected = "".join("true\n" if equal else "false\n" for *_, equal in _CASES)
    assert backend(source) == expected


def test_an_example_with_a_wrong_last_record_fails():
    source = f"""{_TYPES}
func upto(n: Int) -> List[P]
    example 4 -> [P(0), P(1), P(2), P(999)]
    return [P(i) for i in range(n)]
end func
"""
    result = run(source, RunConfig(check_examples=True))
    assert not result.ok
    assert "Example verification failed for upto" in str(result.diagnostics)
