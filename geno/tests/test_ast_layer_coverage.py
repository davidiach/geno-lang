"""Every AST node is handled by every layer that walks the tree.

A new expression, statement, or pattern node has to reach the typechecker, the
interpreter, and both compilers. A layer that never names the node falls
through to its "unknown node" error at run time, on whichever program first
uses the construct. This fails when the node is added instead.
"""

from __future__ import annotations

import ast
import inspect
from functools import cache
from pathlib import Path

import pytest

from geno import ast_nodes, interpreter

GENO = Path(__file__).resolve().parents[1]

# Layer name -> the source files that together implement it.
LAYER_SOURCES: dict[str, tuple[str, ...]] = {
    "typechecker": ("typechecker.py", "typechecker_calls.py", "exhaustiveness.py"),
    "interpreter": ("interpreter.py",),
    "python compiler": ("compiler.py", "base_compiler.py"),
    "javascript compiler": ("js_compiler.py", "base_compiler.py"),
}

# Nodes the interpreter evaluates without a dispatch-table entry.
INTERPRETER_DISPATCH_EXEMPT = {
    "PlaceholderExpr": "substituted while its enclosing Pipeline stage is called",
}


def _concrete_nodes(base: type) -> list[type]:
    return [
        cls
        for cls in vars(ast_nodes).values()
        if inspect.isclass(cls)
        and cls.__module__ == ast_nodes.__name__
        and issubclass(cls, base)
        and not inspect.isabstract(cls)
    ]


EXPRESSIONS = _concrete_nodes(ast_nodes.Expression)
STATEMENTS = _concrete_nodes(ast_nodes.Statement)
PATTERNS = _concrete_nodes(ast_nodes.Pattern)
WALKED_NODES = [*EXPRESSIONS, *STATEMENTS, *PATTERNS]


@cache
def _names_referenced(layer: str) -> frozenset[str]:
    names: set[str] = set()
    for filename in LAYER_SOURCES[layer]:
        tree = ast.parse((GENO / filename).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                names.add(node.id)
            elif isinstance(node, ast.Attribute):
                names.add(node.attr)
    return frozenset(names)


def test_node_inventory_is_not_empty() -> None:
    assert len(EXPRESSIONS) >= 25
    assert len(STATEMENTS) >= 16
    assert len(PATTERNS) >= 7


@pytest.mark.parametrize("layer", sorted(LAYER_SOURCES))
@pytest.mark.parametrize("node", WALKED_NODES, ids=lambda cls: cls.__name__)
def test_layer_names_every_walked_node(node: type, layer: str) -> None:
    assert node.__name__ in _names_referenced(layer), (
        f"{layer} never refers to ast_nodes.{node.__name__}; "
        f"handle it in {' or '.join(LAYER_SOURCES[layer])}"
    )


@pytest.mark.parametrize("node", EXPRESSIONS, ids=lambda cls: cls.__name__)
def test_interpreter_dispatches_every_expression(node: type) -> None:
    if node.__name__ in INTERPRETER_DISPATCH_EXEMPT:
        assert node not in interpreter._EXPR_DISPATCH, (
            f"{node.__name__} is dispatched now; drop its exemption"
        )
        return
    assert node in interpreter._EXPR_DISPATCH


@pytest.mark.parametrize("node", STATEMENTS, ids=lambda cls: cls.__name__)
def test_interpreter_dispatches_every_statement(node: type) -> None:
    assert node in interpreter._STMT_DISPATCH
