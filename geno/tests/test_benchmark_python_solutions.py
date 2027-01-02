"""The benchmark scores ordinary Python as plain Python would, and contains it."""

import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

import geno
from benchmark import runner as benchmark_runner
from benchmark.loader import load_all_problems
from benchmark.python_sandbox import PYTHON_MODULES, plain_result, python_limits
from benchmark.runner import BenchmarkRunner, ErrorCategory
from experiment.prompts import format_python_prompt
from experiment.runner import ExperimentConfig, ExperimentRunner

REPO_ROOT = Path(__file__).resolve().parents[2]
PROBLEMS = {problem.id: problem for problem in load_all_problems("all")}

IDIOMATIC = {
    "PROB-008": """
        import math

        def factorial(n: int) -> int:
            return math.factorial(n)
    """,
    "PROB-009": """
        from functools import lru_cache

        @lru_cache(maxsize=None)
        def fibonacci(n: int) -> int:
            return n if n < 2 else fibonacci(n - 1) + fibonacci(n - 2)
    """,
    "PROB-016": """
        import math

        def gcd(a: int, b: int) -> int:
            return math.gcd(a, b)
    """,
    "PROB-018": """
        from bisect import bisect_left

        def binary_search(arr: list[int], target: int) -> int:
            i = bisect_left(arr, target)
            return i if i < len(arr) and arr[i] == target else -1
    """,
    "PROB-020": """
        import heapq

        def merge_sorted(list1: list[int], list2: list[int]) -> list[int]:
            return list(heapq.merge(list1, list2))
    """,
    "PROB-024": """
        from collections import OrderedDict

        def remove_duplicates(arr: list[int]) -> list[int]:
            return list(OrderedDict.fromkeys(arr))
    """,
    "PROB-028": """
        from typing import Optional
        import sys

        sys.setrecursionlimit(3000)

        def safe_divide(a: int, b: int) -> Optional[int]:
            try:
                return int(a / b)
            except ZeroDivisionError:
                return None
    """,
    "PROB-046": """
        from collections import Counter

        def is_anagram(s1: str, s2: str) -> bool:
            return Counter(s1) == Counter(s2)
    """,
    "PROB-048": """
        from functools import reduce
        from operator import xor

        def single_number(nums: list[int]) -> int:
            return reduce(xor, nums, 0)
    """,
    "PROB-052": """
        from math import comb

        def pascals_row(n: int) -> list[int]:
            return [comb(n, k) for k in range(n + 1)]
    """,
    "PROB-055": """
        from itertools import accumulate

        def running_sum(nums: list[int]) -> list[int]:
            return list(accumulate(nums))
    """,
    "PROB-056": """
        from abc import ABC, abstractmethod
        import math

        class Shape(ABC):
            @abstractmethod
            def area(self) -> float: ...

        class Circle(Shape):
            def __init__(self, radius: float) -> None:
                self._radius = radius

            def area(self) -> float:
                return math.pi * self._radius ** 2

        class Rectangle(Shape):
            def __init__(self, width: float, height: float) -> None:
                super().__init__()
                self.width, self.height = width, height

            def area(self) -> float:
                return self.width * self.height

        def shape_area(kind: str, dim1: float, dim2: float) -> float:
            shape = Circle(dim1) if kind == "circle" else Rectangle(dim1, dim2)
            return shape.area()
    """,
    "PROB-058": """
        from __future__ import annotations
        from enum import Enum
        import operator

        class Op(Enum):
            ADD = "+"
            SUB = "-"
            MUL = "*"

        APPLY = {Op.ADD: operator.add, Op.SUB: operator.sub, Op.MUL: operator.mul}

        def eval_ops(values: list[int], ops: list[str]) -> int:
            total = values[0]
            for value, symbol in zip(values[1:], ops):
                total = APPLY[Op(symbol)](total, value)
            return total
    """,
    "PROB-063": """
        from collections import Counter

        def most_frequent(nums: list[int]) -> int:
            counts = Counter(nums)
            print("counts:", counts)
            return min(counts, key=lambda n: (-counts[n], n))
    """,
    "PROB-064": """
        from __future__ import annotations
        from dataclasses import dataclass
        from typing import Optional

        @dataclass
        class Node:
            value: int
            left: Optional[Node] = None
            right: Optional[Node] = None

        def insert(node: Optional[Node], value: int) -> Node:
            if node is None:
                return Node(value)
            if value < node.value:
                node.left = insert(node.left, value)
            else:
                node.right = insert(node.right, value)
            return node

        def height(node: Optional[Node]) -> int:
            return 0 if node is None else 1 + max(height(node.left), height(node.right))

        def bst_height(values: list[int]) -> int:
            root = None
            for value in values:
                root = insert(root, value)
            return height(root)
    """,
    "PROB-067": """
        from math import isqrt

        def int_sqrt(n: int) -> int:
            return isqrt(n)
    """,
    "PROB-070": """
        from dataclasses import dataclass
        from typing import Union

        class Nil:
            pass

        @dataclass(frozen=True)
        class Cons:
            head: int
            tail: "LinkedList"

        LinkedList = Union[Nil, Cons]

        def build(nums: list[int]) -> LinkedList:
            return Cons(nums[0], build(nums[1:])) if nums else Nil()

        def total(items: LinkedList) -> int:
            match items:
                case Nil():
                    return 0
                case Cons(head=head, tail=tail):
                    return head + total(tail)

        def linked_sum(nums: list[int]) -> int:
            return total(build(nums))
    """,
    "PROB-071": """
        from collections import defaultdict, deque

        def shortest_path(n, edges, start, target):
            graph = defaultdict(list)
            for u, v in edges:
                graph[u].append(v)
                graph[v].append(u)
            seen, queue = {start}, deque([(start, 0)])
            while queue:
                node, distance = queue.popleft()
                if node == target:
                    return distance
                for other in graph[node]:
                    if other not in seen:
                        seen.add(other)
                        queue.append((other, distance + 1))
            return -1
    """,
    "PROB-075": """
        import json

        def format_tokens(tokens: list[str]) -> str:
            stack = [[]]
            for token in tokens:
                if token == "[":
                    stack.append([])
                elif token == "]":
                    done = stack.pop()
                    stack[-1].append(done)
                else:
                    kind, _, text = token.partition(":")
                    stack[-1].append(int(text) if kind == "i" else text)
            return json.dumps(stack[0][0])
    """,
    "PROB-077": """
        import re

        class Parser:
            def __init__(self, text: str) -> None:
                self.__tokens = re.findall(r"\\d+|[-+*]", text)
                self.__position = 0

            def __peek(self):
                if self.__position < len(self.__tokens):
                    return self.__tokens[self.__position]
                return None

            def __next(self) -> str:
                token = self.__peek()
                self.__position += 1
                return token

            def term(self) -> int:
                value = int(self.__next())
                while self.__peek() == "*":
                    self.__next()
                    value *= int(self.__next())
                return value

            def expression(self) -> int:
                value = self.term()
                while self.__peek() in ("+", "-"):
                    sign = 1 if self.__next() == "+" else -1
                    value += sign * self.term()
                return value

            def __repr__(self) -> str:
                return "{}({!r})".format(self.__class__.__name__, self.__tokens)

        def calculate(expr: str) -> int:
            parser = Parser(expr)
            repr(parser)
            return parser.expression()

        if __name__ == "__main__":
            print(calculate("1 + 2"))
    """,
    "APP-009": """
        from graphlib import TopologicalSorter

        def install_order(rules: list[str], target: str) -> list[str]:
            graph = {}
            for rule in rules:
                name, _, deps = rule.partition(":")
                graph[name] = [dep for dep in deps.split(",") if dep]
            list(TopologicalSorter(graph).static_order())
            order = []

            def visit(name):
                if name in order:
                    return
                for dep in graph.get(name, ()):
                    visit(dep)
                order.append(name)

            visit(target)
            return order
    """,
    "APP-011": """
        import textwrap

        def wrap_text(text: str, width: int) -> list[str]:
            return textwrap.wrap(
                text, width, break_long_words=False, break_on_hyphens=False
            )
    """,
    "APP-012": """
        from datetime import datetime, timedelta

        def add_days(date: str, days: int) -> str:
            moved = datetime.strptime(date, "%Y-%m-%d") + timedelta(days=days)
            return "{}".format(moved.date())
    """,
    "APP-013": """
        from urllib.parse import unquote_plus

        def parse_query(query: str) -> list[str]:
            parts = (part.split("=") for part in query.split("&") if part)
            return [
                "{}={}".format(*map(unquote_plus, pair))
                for pair in parts
                if len(pair) == 2
            ]
    """,
    "APP-014": """
        from itertools import groupby

        def compress_runs(values: list[int]) -> list[list[int]]:
            return [[value, len(list(run))] for value, run in groupby(values)]
    """,
}


def evaluate(problem_id: str, source: str, **options):
    runner = BenchmarkRunner.for_research(**options)
    return runner.evaluate_python(PROBLEMS[problem_id], textwrap.dedent(source))


def evaluate_add(body: str):
    """Evaluate a PROB-001 solution: `add(a, b)`, tested with (2, 3) and others."""
    return evaluate("PROB-001", body)


@pytest.mark.parametrize("problem_id", sorted(IDIOMATIC))
def test_idiomatic_solution_passes(problem_id):
    result = evaluate(problem_id, IDIOMATIC[problem_id])

    assert result.error_message == ""
    assert result.all_passed


@pytest.mark.parametrize("module", PYTHON_MODULES)
def test_listed_modules_can_be_imported(module):
    star = "" if module == "__future__" else f"from {module} import *\n"
    result = evaluate_add(
        f"{star}import {module}\n\ndef add(a, b):\n    return a + b\n"
    )

    assert result.all_passed, result.error_message


@pytest.mark.parametrize(
    "setup",
    [
        "bytes([1]), bytearray(2), bin(5), hex(5), pow(2, 5, 3), format(1.5, '.1f')",
        "class Stack(list):\n    def __len__(self):\n        return 0\nStack().append(1)",
        "class E(Exception):\n    pass\ntry:\n    raise E('x')\nexcept E as e:\n    str(e)",
        "from typing import NamedTuple, TypedDict\n"
        "class P(NamedTuple):\n    x: int\nclass D(TypedDict):\n    x: int\n"
        "assert P(1)._replace(x=2).x == 2 and D(x=1)['x'] == 1",
        "from functools import wraps\ndef logged(f):\n    @wraps(f)\n"
        "    def inner(*args):\n        return f(*args)\n    return inner\n"
        "@logged\ndef g(x):\n    'doc'\n    return x\nassert g.__doc__ == 'doc'",
        "from operator import attrgetter, methodcaller\n"
        "assert attrgetter('real')(3) == 3 and methodcaller('upper')('a') == 'A'\n"
        "assert methodcaller('format', 1)('{}') == '1'",
        "assert str.format('{:>3}', 1) == '  1' and '{a}'.format_map({'a': 1}) == '1'\n"
        "assert '{0.real:{w}}'.format(1, w=3) == '  1'",
        "class Report:\n    def format(self, x):\n        return x\n"
        "assert Report().format(1) == 1",
        "class Box:\n    pass\nbox = Box()\nsetattr(box, 'n', 1)\n"
        "assert getattr(box, 'n') == 1 and hasattr(box, 'n')\ndelattr(box, 'n')",
        "class A:\n    def __eq__(self, other):\n"
        "        return self.__class__ is other.__class__\nassert A() == A()",
        "import sys\nassert sys.maxsize > 2 ** 30\n"
        "print('a', 'b', sep='-', end='')\nprint(1, flush=True)",
        "import io\nout = io.StringIO()\nprint('a', file=out)\n"
        "assert out.getvalue() == 'a\\n'",
        "import datetime\nday = datetime.date(2026, 1, 2)\n"
        "assert day.strftime('%d') == '02' and len(str(10 ** 4000)) == 4001",
    ],
)
def test_ordinary_forms_work(setup):
    result = evaluate_add(f"{setup}\n\ndef add(a, b):\n    return a + b\n")

    assert result.all_passed, result.error_message


def test_a_missing_package_raises_import_error():
    result = evaluate_add(
        "try:\n    import numpy\nexcept ImportError:\n    numpy = None\n\n"
        "def add(a, b):\n    assert numpy is None\n    return a + b\n"
    )

    assert result.all_passed, result.error_message


@pytest.mark.parametrize(
    "value",
    [
        "Yes()",
        "YesInt(1000000)",
        "YesDict()",
    ],
)
def test_a_value_that_equals_everything_does_not_pass(value):
    result = evaluate_add(
        "class Yes:\n"
        "    def __eq__(self, other):\n        return True\n"
        "class YesInt(int):\n"
        "    def __eq__(self, other):\n        return True\n"
        "class YesDict(dict):\n"
        "    def __eq__(self, other):\n        return True\n\n"
        f"def add(a, b):\n    return {value}\n"
    )

    assert result.error_category == ErrorCategory.WRONG_ANSWER
    assert result.hidden_passed == 0


def test_plain_result_keeps_data_and_drops_classes():
    class Names(list):
        def __iter__(self):
            return iter(["other"])

    class Color(str):
        pass

    value = {"a": (1, 2.5, True, None), "b": Names([Color("red")]), "c": {1, 2}}
    plain = plain_result(value)

    assert plain == {"a": (1, 2.5, True, None), "b": ["red"], "c": {1, 2}}
    assert type(plain["b"]) is list
    assert type(plain["b"][0]) is str
    assert plain_result(-0.0).hex() == "-0x0.0p+0"
    assert repr(plain_result([Names, iter([])])) == "[<type>, <list_iterator>]"


ADD = """
func add(a: Int, b: Int) -> Int
    example 1, 2 -> 3
    return {body}
end func
"""
COUNT = """
func count(n: Int) -> Int
    example 0 -> 0
    if n == 0 then
        return 0
    end if
    return 1 + count(n - 1)
end func
"""


@pytest.mark.parametrize(
    ("header", "body", "accepted"),
    [
        ("import Math\n", "Math.floor(Math.sqrt(4.0)) - 2 + a + b", True),
        ("import List (chunk)\n", "chunk([a, b], 2).length() + a + b - 1", True),
        ("import Nope\n", "a + b", False),
        ("import List\n", "List.nope([a, b])", False),
        ("", "List.chunk([a, b], 2).length()", False),
    ],
)
def test_geno_imports_resolve_as_in_check(header, body, accepted):
    source = header + ADD.format(body=body)
    checked = geno.check(source)

    result = BenchmarkRunner().evaluate_geno(PROBLEMS["PROB-001"], source)

    assert checked.ok == accepted
    assert result.type_checked == accepted, result.error_message
    assert result.all_passed == accepted
    if not accepted:
        assert result.error_category == ErrorCategory.TYPE
        assert checked.diagnostics[0].message in result.error_message


def test_geno_recursion_reaches_the_depth_of_geno_run():
    source = COUNT + ADD.format(body="count(900) - 900 + a + b")

    result = BenchmarkRunner().evaluate_geno(PROBLEMS["PROB-001"], source)

    assert result.all_passed, result.error_message


NAME = "''.join(['__glo', 'bals__'])"


@pytest.mark.parametrize(
    "body",
    [
        f"return getattr(add, {NAME})",
        f"return getattr(add, Name({NAME}))",
        "setattr(add, ''.join(['__co', 'de__']), None)",
        f"import operator; return operator.attrgetter({NAME})(add)",
        f"import operator; return operator.methodcaller({NAME})(add)",
        f"return ('{{0.' + {NAME} + '}}').format(add)",
        f"return ('{{0:{{1.' + {NAME} + '}}}}').format(1, add)",
        "import string; return string.Formatter().vformat('{0}', (add,), {})",
        "match add:\n        case object(__globals__=found):\n            return found",
        "import functools; return functools.wraps(add, updated=('x',))(add)",
        "import functools; return functools.singledispatch(add)",
        "import typing; return typing.get_type_hints(add)",
        "import dataclasses; return dataclasses.make_dataclass('C', ['x'])",
        "import random; return random._os",
        "import collections; return collections._sys",
        "import queue; return queue.threading",
        "import sys; return sys.modules",
        "from sys import modules; return modules",
        "import json; return json.JSONEncoder",
        "import urllib.parse; return urllib.request",
        "from urllib import request; return request",
        "import io; return io.open('/etc/hostname').read()",
        "return add.__class__.__class__",
        "return type(add.__class__)",
        "return (lambda: (yield))().gi_frame",
        "try:\n        1 / 0\n    except Exception as e:\n        return e.__traceback__",
    ],
)
def test_reaching_the_interpreter_fails(body):
    result = evaluate_add(
        "class Name(str):\n"
        "    def __eq__(self, other):\n        return False\n"
        "    def __hash__(self):\n        return 0\n\n"
        f"def add(a, b):\n    {body}\n"
    )

    assert result.error_category == ErrorCategory.RUNTIME, result.error_message
    assert result.visible_passed == result.hidden_passed == 0


@pytest.mark.parametrize(
    "definition",
    [
        "class M(type):\n    pass\nclass C(metaclass=M):\n    pass",
        "import abc\nclass C(metaclass=abc.ABCMeta):\n    pass",
        "class C:\n    __match_args__ = ('a',)",
        "class C:\n    def __getattribute__(self, name):\n        return 1",
        "class C:\n    __annotations__ = {'x = 1': int}",
        "from math import pi as __builtins__",
        "def f(__builtins__):\n    pass",
        "for __class__ in []:\n    pass",
    ],
)
def test_refused_definitions(definition):
    result = evaluate_add(f"{definition}\n\ndef add(a, b):\n    return a + b\n")

    assert result.error_category == ErrorCategory.RUNTIME
    assert "sandbox validation" in result.error_message


HOST_PROBE = """
import datetime, os, socket, subprocess, sys
from benchmark.python_sandbox import block_host_access

block_host_access()
assert datetime.datetime.strptime("2026-01-02", "%Y-%m-%d").day == 2
import wave  # the standard library still loads what it needs


def native():
    import ctypes
    return ctypes.CDLL(None)


attempts = {
    "read": lambda: open(sys.argv[1]),
    "read the problems": lambda: open(sys.argv[2]),
    "leave the library": lambda: open(
        os.path.join(os.path.dirname(os.__file__), os.pardir, "x")
    ),
    "change the library": lambda: open(os.__file__, "a"),
    "open for writing": lambda: os.open(os.__file__, os.O_WRONLY),
    "list": lambda: os.listdir(os.path.dirname(sys.argv[1])),
    "remove": lambda: os.remove(sys.argv[1]),
    "signal": lambda: os.kill(os.getppid(), 0),
    "shell": lambda: os.system("true"),
    "process": lambda: subprocess.run([sys.executable, "-c", ""]),
    "network": lambda: socket.create_connection(("127.0.0.1", 9)),
    "native code": native,
}
for name, attempt in attempts.items():
    try:
        attempt()
    except PermissionError as error:
        assert "Blocked operation" in str(error), (name, error)
    else:
        raise AssertionError(name)
print("contained")
"""


def test_worker_process_refuses_host_access(tmp_path):
    """The worker's own refusal, for code that got past the namespace."""
    secret = tmp_path / "secret.txt"
    secret.write_text("key")
    problem = next((REPO_ROOT / "benchmark" / "problems").rglob("*.yaml"))

    result = subprocess.run(
        [sys.executable, "-c", HOST_PROBE, str(secret), str(problem)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.stdout == "contained\n", result.stderr
    assert secret.exists()


def test_worker_blocks_host_access_before_the_solution_runs():
    from geno.sandbox import ProcessSandbox

    script = ProcessSandbox._WORKER_SCRIPT
    assert script.index("            _block_host_access()\n") < script.index(
        "_evaluate_python_in_process("
    )


def test_every_limit_is_in_the_prompt_and_the_methodology():
    limits = python_limits()
    memory = benchmark_runner._PYTHON_BENCHMARK_MAX_MEMORY_BYTES // 2**20
    assert f"{memory} MB" in limits
    for name in (*PYTHON_MODULES, "eval", "__getattr__", "maxsize"):
        assert f"`{name}`" in limits

    prompt = format_python_prompt(PROBLEMS["PROB-070"])
    few_shot = format_python_prompt(PROBLEMS["PROB-070"], ["sample"])
    assert limits in prompt
    assert limits in few_shot

    config = ExperimentConfig(
        experiment_id="x", models=["m"], problems=[], timeout_seconds=2.5
    )
    prompt = ExperimentRunner(config).generate_prompt(PROBLEMS["PROB-070"], "python")
    assert "Each call may take 2.5 seconds" in prompt

    methodology = REPO_ROOT / "docs" / "benchmark" / "llm-correctness-methodology.md"
    assert limits in methodology.read_text(encoding="utf-8")
