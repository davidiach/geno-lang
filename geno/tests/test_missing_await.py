"""A call to an async function whose result is used without `await`."""

from __future__ import annotations

import pytest

import geno

FUNCTIONS = """\
type Client = Client(base: Int)
async func count(x: Int) -> Int
    return x
end func
async func find(x: Int) -> Result[Int, String]
    return Ok(x)
end func
async func items(x: Int) -> List[Int]
    return [x, x]
end func
async func ready() -> Bool
    return false
end func
async func load(client: Client, x: Int) -> Int
    return client.base + x
end func
func twice(x: Int) -> Int
    example 1 -> 2
    return x * 2
end func
"""


def _program(body: str, header: str = "async func run() -> Result[Int, String]") -> str:
    lines = "".join(f"    {line}\n" for line in body.splitlines())
    return f"{FUNCTIONS}{header}\n{lines}end func\n"


def _main(body: str) -> str:
    return _program(body, "async func main() -> Unit")


@pytest.mark.parametrize(
    ("written", "fixed"),
    [
        ("let a: Int = count(1)", "let a: Int = await count(1)"),
        ("var a: Int = count(1)", "var a: Int = await count(1)"),
        ("var a = 1\na = count(1)", "var a = 1\na = await count(1)"),
        ("var a = 1\na += count(1)", "var a = 1\na += (await count(1))"),
        ("let a = count(1) + 1", "let a = (await count(1)) + 1"),
        ("let a = 2 * count(1) - 1", "let a = 2 * (await count(1)) - 1"),
        ("let a = -count(1)", "let a = -(await count(1))"),
        ("let a = count(1) == 1", "let a = (await count(1)) == 1"),
        ("let a = count(1) < 1", "let a = (await count(1)) < 1"),
        ("let a = not ready()", "let a = not (await ready())"),
        ("let a = ready() or true", "let a = (await ready()) or true"),
        ("let a = twice(count(1))", "let a = twice(await count(1))"),
        ("let a = items(1).length()", "let a = (await items(1)).length()"),
        ("let a = length(items(1))", "let a = length(await items(1))"),
        ("let a = items(1)[0]", "let a = (await items(1))[0]"),
        ("let a = items(1) |> length", "let a = (await items(1)) |> length"),
        ("let a = range(0, count(1))", "let a = range(0, await count(1))"),
        ("let a = find(1).unwrap_or(3)", "let a = (await find(1)).unwrap_or(3)"),
        (
            "for a in items(1) do\nlet b = a\nend for",
            "for a in await items(1) do\nlet b = a\nend for",
        ),
        (
            "if ready() then\nlet b = 1\nend if",
            "if await ready() then\nlet b = 1\nend if",
        ),
        (
            "while ready() do\nlet b = 1\nend while",
            "while await ready() do\nlet b = 1\nend while",
        ),
        (
            "let b = match find(1) with | Ok(a) -> a | Err(_) -> 0 end match",
            "let b = match await find(1) with | Ok(a) -> a | Err(_) -> 0 end match",
        ),
        (
            "let c = Client(1)\nlet a: Int = c.load(1)",
            "let c = Client(1)\nlet a: Int = await c.load(1)",
        ),
        (
            "let c = Client(1)\nlet a = c.load(1) + 1",
            "let c = Client(1)\nlet a = (await c.load(1)) + 1",
        ),
        ('let a = f"{count(1) + 1}"', 'let a = f"{(await count(1)) + 1}"'),
        # `await` takes the whole of `count(1) + 1`.
        ("let a = await count(1) + 1", "let a = (await count(1)) + 1"),
        (
            "let a = await find(1).unwrap_or(3)",
            "let a = (await find(1)).unwrap_or(3)",
        ),
        ("let a = await items(1)[0]", "let a = (await items(1))[0]"),
    ],
)
def test_the_fix_waits_for_the_result(written: str, fixed: str) -> None:
    source = _main(written)
    (error,) = geno.check(source).diagnostics
    assert "Write " in error.message and "await" in error.message
    result = geno.fix(source)
    assert result.source == _main(fixed)
    assert result.check.ok, result.check.diagnostics
    assert geno.run(result.source).ok


def test_propagation_and_return() -> None:
    source = _program("let a = find(1)?\nlet b = await find(a)?\nreturn find(b)")
    result = geno.fix(source)
    assert result.source == _program(
        "let a = (await find(1))?\nlet b = (await find(a))?\nreturn await find(b)"
    )
    assert result.check.ok, result.check.diagnostics


@pytest.mark.parametrize(
    ("body", "advice"),
    [
        ("let a = count(1)\nprint(a + 1)", "Write (await a) to get the Int"),
        ("print([count(x) + 1 for x in [1]])", "a comprehension cannot wait"),
        ("let f = fn(x: Int) -> count(x) + 1", "Only an async function or main"),
    ],
)
def test_a_hint_where_the_call_cannot_take_it(body: str, advice: str) -> None:
    source = _main(body)
    (error,) = geno.check(source).diagnostics
    assert advice in error.message
    assert error.fixes == ()


def test_an_async_value_can_still_be_kept() -> None:
    source = _main(
        "let a = count(1)\nlet b = count(1)\nprint(await a)\n"
        "match b with\n| later -> print(await later)\nend match"
    )
    assert geno.check(source).ok


def test_a_function_that_is_not_async_gets_no_fix() -> None:
    source = _program("example () -> 1\nreturn count(1)", "func plain() -> Int")
    (error,) = geno.check(source).diagnostics
    assert error.message == (
        "count(...) gives Async[Int]. Only an async function or main can wait for "
        "it with 'await'"
    )
    assert error.fixes == ()
