"""The self-hosted frontend and the reference implementation agree.

The self-hosted CLI is compiled to Python once for the module, because
interpreting it costs several seconds per launch.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _run(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=240,
    )


@pytest.fixture(scope="module")
def selfhost(tmp_path_factory: pytest.TempPathFactory) -> Path:
    compiled = tmp_path_factory.mktemp("selfhost") / "selfhost.py"
    result = _run(
        "-m",
        "geno",
        "compile",
        "selfhost/Main.geno",
        "-o",
        str(compiled),
        cwd=REPO_ROOT,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return compiled


def _selfhost(
    compiled: Path, command: str, path: str, cwd: Path
) -> subprocess.CompletedProcess[str]:
    return _run(str(compiled), "--cap", "env,fs,print", "--", command, path, cwd=cwd)


# Checking Main.geno checks every self-hosted module it imports.
@pytest.mark.parametrize("path", ["examples/fibonacci.geno", "selfhost/Main.geno"])
def test_selfhost_checks_shipped_sources(selfhost: Path, path: str) -> None:
    result = _selfhost(selfhost, "check", path, REPO_ROOT)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == f"{path}: ok"


AGREEMENT_PROGRAM = r"""type Box[T] = Box(item: T, rest: List[T])

func classify(n: Int) -> String
    example 0 -> "zero"
    if n == 0 then
        return "zero"
    else
        if n == 1 then
            return "one"
        end if
        if n == 2 then
            return "two"
        else if n == 3 then
            return "three"
        else
            return "many"
        end if
    end if
end func

func describe(r: Result[Int, String]) -> String
    example Err("bad") -> "ERROR: bad"
    match r with
        | Ok(v) -> return to_string(v + 1)
        | Err(e) -> return "ERROR: " + e
    end match
end func

func nested(o: Option[Result[Int, String]]) -> String
    example None -> "none"
    match o with
        | Some(Ok(v)) -> return to_string(v * 2)
        | Some(Err(e)) -> return e + "!"
        | None -> return "none"
    end match
end func

func label(b: Box[String]) -> String
    example Box("a", ["b"]) -> "a1a"
    match b with
        | Box(item, rest) -> return item + to_string(length(rest)) + b.item
    end match
end func

func relabel(b: Box[String]) -> Box[String]
    example Box("a", []) -> Box("z", [])
    return b with (item: "z")
end func

func double(value: Int) -> Int
    example 3 -> 6
    return value * 2
end func

func minus(a: Int, b: Int) -> Int
    example 5, 3 -> 2
    return a - b
end func

@untested("callback")
func between(f: (Int, Int, Int) -> Bool) -> Bool
    return f(1, 2, 3)
end func

func sum_pair(p: (Int, Int)) -> Int
    example (1, 2) -> 3
    let (a, b): (Int, Int) = p
    return a + b
end func

func swap() -> (String, Int)
    example () -> ("x", 2)
    var (n, s): (Int, String) = (1, "x")
    n = n + 1
    return (s, n)
end func

func main() -> Unit
    let xs: List[Int] = [1, 2, 3]
    let names: Array[String] = array_from_list(["a", "b"])
    let ages: MutableMap[String, Option[String]] = mutable_map_new()
    mutable_map_set(map: ages, key: "k", value: Some("v"))
    print(map([0, 1, 2, 3, 4], classify))
    print(describe(Ok(1)) + describe(Err("bad")))
    print([nested(Some(Ok(4))), nested(Some(Err("e"))), nested(None)])
    print(label(Box("a", ["b"])))
    print(relabel(Box("a", ["b"])))
    print(sum_pair((3, 4)))
    print(between(fn(low: Int, n: Int, high: Int) -> low < n and n < high))
    print(swap())
    print(5 |> double(_))
    print(5 |> minus(_, 1))
    print(5 |> minus(1, _))
    print(5 |> minus(1))
    print((xs |> head) + 1)
    print(xs |> map(_, double) |> head |> double)
    print("plain \"text\"")
    print(["a\"b\\c\n\t\r", "é"])
    print(Some(from_char_code(1) + from_char_code(8) + from_char_code(12) + from_char_code(31)))
    print(("a", 1, 2.50))
    print(to_string("a") + to_string(["a"]))
    print(split("", ","))
    print(names)
    print(vec_from_list(["a"]))
    print(ages)
    print([xs[-1], xs[-3], xs[2]])
    print("abc"[-1] + names[-2])
    print(["a" < "b", "b" <= "a", "B" > "a", "a" >= "a"])
    print(100000000000000000000 + 1)
    print(9223372036854775808)
    match 100000000000000000000 with
        | 100000000000000000000 -> print("big")
        | _ -> print("other")
    end match
    print([1.50 == 1.5, 0.0 == -0.0, -1.50 == -1.5])
    print([sqrt(2.25), sqrt(17), abs(-2.5), max(1.5, 2.5), add(1.5, 2.0)])
    print(float_to_int(-3.7))
    print(10000000000.0 * 10000000000.0 + 1.0)
    print([parse_float("2.50"), parse_float("x")])
    return ()
end func
"""


def test_selfhost_prints_what_the_reference_prints(
    selfhost: Path, tmp_path: Path
) -> None:
    (tmp_path / "agree.geno").write_text(AGREEMENT_PROGRAM, encoding="utf-8")
    reference = _run("-m", "geno", "run", str(tmp_path / "agree.geno"), cwd=REPO_ROOT)
    assert reference.returncode == 0, reference.stdout + reference.stderr
    result = _selfhost(selfhost, "run", "agree.geno", tmp_path)
    assert result.stdout.splitlines() == reference.stdout.splitlines()
    assert result.returncode == 0

    examples = _selfhost(selfhost, "test", "agree.geno", tmp_path)
    assert examples.returncode == 0, examples.stdout


def test_selfhost_reports_syntax_errors_in_imported_modules(
    selfhost: Path, tmp_path: Path
) -> None:
    (tmp_path / "Helper.geno").write_text(
        "func helper() -> Int\n    example () -> 1\n    return 1 $\nend func\n",
        encoding="utf-8",
    )
    (tmp_path / "entry.geno").write_text(
        "import Helper\n\nfunc main() -> Unit\n    return ()\nend func\n",
        encoding="utf-8",
    )
    result = _selfhost(selfhost, "check", "entry.geno", tmp_path)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Helper.geno:3:14: error: Unexpected character: '$'" in result.stdout


def _main(*lines: str) -> str:
    body = "".join(f"    {line}\n" for line in lines)
    return f"func main() -> Unit\n{body}    return ()\nend func\n"


PAIR = "type Box[T] = Box(item: T)\n\n"

REJECTED = {
    "option_field_type": (
        "func f(o: Option[Int]) -> String\n"
        '    example None -> "none"\n'
        "    match o with\n"
        "        | Some(v) -> return v\n"
        '        | None -> return "none"\n'
        "    end match\n"
        "end func\n",
        "Return type mismatch",
    ),
    "generic_field_type": (
        PAIR + "func f(b: Box[Int]) -> String\n"
        '    example Box(1) -> "x"\n'
        "    return b.item\n"
        "end func\n",
        "Return type mismatch",
    ),
    "generic_with_type": (
        PAIR + "func f(b: Box[Int]) -> Box[Int]\n"
        "    example Box(1) -> Box(1)\n"
        '    return b with (item: "x")\n'
        "end func\n",
        "type mismatch in with expression",
    ),
    "placeholder_type": (
        _main('print("a" |> char_code(_) |> char_code(_))'),
        "Pipeline type mismatch",
    ),
    "stage_result_type": (
        _main("let s: String = [1, 2] |> head", "print(s)"),
        "Type mismatch in let",
    ),
    "underscore_name": (_main("let _: Int = 1"), "expected TkIdentifier"),
    "underscore_value": (_main("print(_)"), "unexpected token _"),
    "tuple_arity": (
        _main("let (a, b): (Int, Int, Int) = (1, 2, 3)"),
        "Tuple has 3 elements, but destructuring has 2 names",
    ),
    "tuple_type": (
        _main('let (a, b): (Int, Int) = (1, "x")'),
        "Type mismatch in tuple destructuring",
    ),
    "escape": (
        _main('print("a\\qb")'),
        "bad.geno:2:15: error: Invalid escape sequence: \\q",
    ),
    "line_break_in_string": (
        _main('print("a', 'b")'),
        "bad.geno:2:11: error: Unterminated string literal",
    ),
    "character": (_main("print($)"), "Unexpected character: '$'"),
}


@pytest.mark.parametrize("name", REJECTED)
def test_selfhost_rejects_what_the_reference_rejects(
    selfhost: Path, tmp_path: Path, name: str
) -> None:
    source, message = REJECTED[name]
    (tmp_path / "bad.geno").write_text(source, encoding="utf-8")
    reference = _run("-m", "geno", "check", str(tmp_path / "bad.geno"), cwd=REPO_ROOT)
    assert reference.returncode == 1, reference.stdout + reference.stderr
    result = _selfhost(selfhost, "check", "bad.geno", tmp_path)
    assert result.returncode == 1, result.stdout + result.stderr
    assert message in result.stdout
