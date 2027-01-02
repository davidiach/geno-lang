"""Types and programs that take long to check are refused or stopped in time."""

from __future__ import annotations

import time

import pytest

import geno
from geno.types import (
    MAX_TYPE_PARTS,
    FuncType,
    IntType,
    ListType,
    StringType,
    TupleType,
    Type,
    TypeVar,
    type_facts,
)

_PAIR = """
func twice[T](x: T) -> (T, T)
    example 1 -> (1, 1)
    return (x, x)
end func
"""


def _main(body: str) -> str:
    return f"{_PAIR}\nfunc main() -> Unit with io\n{body}    print(1)\nend func\n"


def _chain(form: str, levels: int, name: str = "a") -> str:
    lines = [f"    let {name}0 = 1\n"]
    for i in range(1, levels + 1):
        value = form.format(f"{name}{i - 1}")
        lines.append(f"    let {name}{i} = {value}\n")
    return "".join(lines)


def _check_in_time(source: str, seconds: float = 5.0) -> geno.CheckResult:
    start = time.perf_counter()
    result = geno.check(source)
    assert time.perf_counter() - start < seconds
    return result


@pytest.mark.parametrize("form", ["({0}, {0})", "twice({0})", "(({0}, {0}), {0})"])
def test_a_type_that_doubles_is_one_error(form: str) -> None:
    result = _check_in_time(_main(_chain(form, 40)))
    assert not result.ok
    [error] = result.diagnostics
    assert error.message.startswith("This type is too large: written out, (")
    assert f"has more than {MAX_TYPE_PARTS} parts" in error.message
    assert "Give a part of it a name, as in type Pair" in error.message
    assert len(error.message) < 1000


@pytest.mark.parametrize(
    "source",
    [
        _main("    let z = 1" + " |> twice" * 40 + "\n"),
        _main("    let z = " + "twice(" * 40 + "1" + ")" * 40 + "\n"),
        "".join(
            f"type A{i}[T] = {'(T, T)' if i == 0 else f'A{i - 1}[(T, T)]'}\n"
            for i in range(40)
        )
        + '@untested("x")\nfunc f(x: A39[Int]) -> Int\n    return 1\nend func\n',
        "type N[T] = N(n: Option[N[(T, T)]], v: T)\n"
        + _main(
            "    let a0: N[Int] = N(None, 1)\n"
            + "".join(f"    let a{i} = a{i - 1}.n.unwrap()\n" for i in range(1, 40))
        ),
    ],
    ids=["pipeline", "calls", "aliases", "fields"],
)
def test_every_way_to_build_a_large_type_is_refused(source: str) -> None:
    result = _check_in_time(source)
    assert [d.message.split(":")[0] for d in result.diagnostics] == [
        "This type is too large"
    ]


def test_a_chain_of_generic_functions_is_refused_in_time() -> None:
    names = [f"T{i}" for i in range(26)]
    steps = [f"g{i}: (T{i}) -> T{i + 1}" for i in range(25)]
    source = (
        _PAIR
        + f'@untested("x")\nfunc chain[{", ".join(names)}]({", ".join(steps)}, x: T0)'
        + ' -> T25\n    return panic("x")\nend func\n'
        + "func main() -> Unit with io\n    let z = chain("
        + ", ".join(f"g{i}: twice" for i in range(25))
        + ", x: 1)\n    print(1)\nend func\n"
    )
    assert not _check_in_time(source).ok


def test_types_below_the_limit_are_checked_quickly() -> None:
    vectors = _chain("vec_from_list([{0}])", 150) + _chain(
        "vec_from_list([{0}])", 150, "b"
    )
    both = "    let c = [a150, b150]\n    let d = vec_get(a150, 0)\n"
    assert _check_in_time(_main(vectors + both)).ok
    tuples = _chain("({0}, {0})", 8) + _chain("({0}, {0})", 8, "b")
    assert _check_in_time(_main(tuples + "    let c = [a8, b8]\n")).ok


def test_a_type_nested_too_deep_says_so() -> None:
    [error] = _check_in_time(_main(_chain("[{0}]", 400))).diagnostics
    assert "has more than 200 levels" in error.message


def test_facts_count_shared_parts_each_time() -> None:
    shared: Type = IntType()
    for _ in range(40):
        shared = TupleType((shared, shared))
    assert type_facts(shared).parts == 2**41 - 1
    assert type_facts(shared).levels == 41
    variable = TypeVar("T")
    function = FuncType((ListType(variable),), StringType())
    assert type_facts(function).variables == {variable}
    assert not type_facts(shared).has_any


def test_a_message_abridges_a_large_type_and_str_does_not() -> None:
    wide = TupleType(tuple([ListType(IntType())] * 100))
    assert str(wide).count("List[Int]") == 100
    assert "..." in f"{wide}"
    assert len(f"{wide}") < 1000
    small = TupleType((ListType(IntType()), StringType()))
    assert f"{small}" == "(List[Int], String)"


_SLOW_TO_CHECK = _main(
    _chain("({0}, {0})", 8)
    + _chain("({0}, {0})", 8, "b")
    + "".join(f"    let c{i} = [a8, b8]\n" for i in range(4000))
)


def test_run_timeout_covers_checking(tmp_path) -> None:
    config = geno.RunConfig(timeout=0.3, capabilities={"print"})
    program = tmp_path / "slow.geno"
    program.write_text(_SLOW_TO_CHECK)
    for result in (
        geno.run(_SLOW_TO_CHECK, config=config),
        geno.run_path(str(program), config=config),
    ):
        [error] = result.diagnostics
        assert error.code is geno.ErrorCode.SANDBOX_TIMEOUT
        assert error.message == (
            "Execution timed out after 0.3 seconds, while the program was being "
            "parsed and checked"
        )
        assert 300 <= result.timing.total_ms < 3000


def test_run_timeout_covers_parsing() -> None:
    source = "func main() -> Unit with io\n" + "    print(1)\n" * 60_000 + "end func\n"
    result = geno.run(source, config=geno.RunConfig(timeout=0.2))
    assert result.diagnostics[0].code is geno.ErrorCode.SANDBOX_TIMEOUT
    assert result.timing.total_ms < 3000


def test_a_host_callback_may_check_a_program_during_a_run() -> None:
    def callback(_path: str) -> str:
        return str(geno.check("func main() -> Unit\nend func\n").ok)

    result = geno.run(
        'func main() -> String with fs\n    return fs_read_text("x").unwrap()\n'
        "end func\n",
        config=geno.RunConfig(
            capabilities={"fs"}, host_callbacks={"fs_read_text": callback}
        ),
    )
    assert result.value == "True", result.diagnostics
