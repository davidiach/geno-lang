"""Builtins declared pure must not reach the host.

``builtin_manifest`` gives every builtin a capability or ``None``. A gated
builtin is already checked to call its capability guard on both compiled
backends (``test_compiled_capabilities``). This is the other direction: a
builtin declared ``None`` whose implementation touches the filesystem, a
process, the network, the environment, the clock, or randomness is an
ungated effect. Declare the capability in the manifest instead.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from geno.builtin_manifest import BUILTIN_MANIFEST

GENO = Path(__file__).resolve().parents[1]

PURE_BUILTINS = tuple(
    sorted(name for name, (_params, cap) in BUILTIN_MANIFEST.items() if cap is None)
)

# Host modules and callables that only a capability may reach.
HOST_EFFECT_MODULES = frozenset(
    {
        "asyncio",
        "datetime",
        "glob",
        "http",
        "os",
        "pathlib",
        "random",
        "requests",
        "secrets",
        "shutil",
        "signal",
        "socket",
        "ssl",
        "subprocess",
        "sys",
        "tempfile",
        "threading",
        "time",
        "urllib",
    }
)
HOST_EFFECT_NAMES = (
    HOST_EFFECT_MODULES
    | {f"_{module}" for module in HOST_EFFECT_MODULES}
    | {"Path", "input", "open", "print"}
)

JS_HOST_EFFECT = re.compile(
    r"process\.(?:env|argv|stdin|stdout|stderr|exit)"
    r"|\brequire\("
    r"|\bimport\("
    r"|\bfetch\("
    r"|\bXMLHttpRequest\b"
    r"|\bDate\.now\b|\bnew Date\("
    r"|\bperformance\.now\b"
    r"|\bMath\.random\b"
    r"|\bcrypto\."
    r"|\bconsole\."
)
JS_TOP_LEVEL = re.compile(
    r"^(?:async\s+)?function\s|^class\s|^(?:const|let|var)\s", re.M
)


def _functions(filename: str) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    tree = ast.parse((GENO / filename).read_text(encoding="utf-8"))
    return {
        node.name: node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


def _host_effects(function: ast.AST) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(function):
        if isinstance(node, ast.Name) and node.id in HOST_EFFECT_NAMES:
            found.add(node.id)
        elif isinstance(node, ast.Import):
            found.update(
                alias.name
                for alias in node.names
                if alias.name.split(".")[0] in HOST_EFFECT_MODULES
            )
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            if (node.module or "").split(".")[0] in HOST_EFFECT_MODULES:
                found.add(node.module or "")
    return found


INTERPRETER_BUILTINS = _functions("builtins.py")
COMPILED_PYTHON_BUILTINS = _functions("_runtime_support.py")
JS_RUNTIME = (GENO / "_js_runtime_support.js").read_text(encoding="utf-8")


def _js_function_body(name: str) -> str | None:
    start = re.search(rf"^(?:async\s+)?function {re.escape(name)}\(", JS_RUNTIME, re.M)
    if start is None:
        return None
    following = JS_TOP_LEVEL.search(JS_RUNTIME, start.end())
    return JS_RUNTIME[start.start() : following.start() if following else None]


def test_scanner_recognizes_a_gated_builtin_on_every_backend() -> None:
    """The scan is not vacuous: it flags a builtin that really is effectful."""
    assert _host_effects(INTERPRETER_BUILTINS["builtin_env_get"]) == {"os"}
    assert _host_effects(COMPILED_PYTHON_BUILTINS["env_get"]) == {"os"}
    body = _js_function_body("env_get")
    assert body is not None
    assert JS_HOST_EFFECT.search(body)


@pytest.mark.parametrize("name", PURE_BUILTINS)
def test_pure_builtin_does_not_reach_the_host(name: str) -> None:
    offenders: dict[str, object] = {}

    interpreted = INTERPRETER_BUILTINS.get(f"builtin_{name}")
    if interpreted is not None and (effects := _host_effects(interpreted)):
        offenders["geno/builtins.py"] = sorted(effects)

    compiled = COMPILED_PYTHON_BUILTINS.get(name) or COMPILED_PYTHON_BUILTINS.get(
        f"{name}_"
    )
    if compiled is not None and (effects := _host_effects(compiled)):
        offenders["geno/_runtime_support.py"] = sorted(effects)

    js_body = _js_function_body(name)
    if js_body is not None and (match := JS_HOST_EFFECT.search(js_body)):
        offenders["geno/_js_runtime_support.js"] = match.group(0)

    assert not offenders, (
        f"{name} is declared with capability None in builtin_manifest but "
        f"reaches the host: {offenders}. Give it a capability."
    )


# Layers that narrow a granted capability to what the host allows (an
# environment-variable allowlist, a filesystem root, a stdin snapshot). Each
# pair below names every builtin of its capability today; a new builtin of
# that capability that the layer does not name bypasses the host's policy.
HOST_POLICY_LAYERS: dict[str, tuple[str, ...]] = {
    "api.py": ("env",),
    "isolated_host.py": ("env", "fs", "stdin"),
}
# Compiled Python reaches the isolated host through this accessor.
COMPILED_HOST_ACCESSOR = "_geno_host_module"
COMPILED_HOST_CAPABILITIES = ("env", "fs", "stdin")

COMPILED_NAME_OVERRIDES = {"exec": "exec_"}


def _builtins_with(capability: str) -> list[str]:
    return sorted(
        name for name, (_params, cap) in BUILTIN_MANIFEST.items() if cap == capability
    )


def _names(source: str) -> set[str]:
    return set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", source))


@pytest.mark.parametrize(
    ("layer", "capability"),
    [
        (layer, capability)
        for layer, capabilities in sorted(HOST_POLICY_LAYERS.items())
        for capability in capabilities
    ],
)
def test_host_policy_layer_names_every_builtin_of_its_capability(
    layer: str, capability: str
) -> None:
    named = _names((GENO / layer).read_text(encoding="utf-8"))
    missing = [name for name in _builtins_with(capability) if name not in named]

    assert not missing, (
        f"geno/{layer} applies the host's {capability} policy but never names "
        f"{missing}: route them through the same policy as their siblings"
    )


@pytest.mark.parametrize("capability", COMPILED_HOST_CAPABILITIES)
def test_compiled_python_builtins_consult_the_isolated_host(capability: str) -> None:
    missing = []
    for name in _builtins_with(capability):
        function = COMPILED_PYTHON_BUILTINS[COMPILED_NAME_OVERRIDES.get(name, name)]
        consults_host = any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == COMPILED_HOST_ACCESSOR
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value == capability
            for node in ast.walk(function)
        )
        if not consults_host:
            missing.append(name)

    assert not missing, (
        f"geno/_runtime_support.py: {missing} never call "
        f'{COMPILED_HOST_ACCESSOR}("{capability}"), so an isolated run would '
        "read the worker's own host instead of the caller's policy"
    )


SECURITY_CORPUS = GENO / "tests" / "security_corpus"

# Gated builtins that no security-corpus program calls without the
# capability. The set only shrinks: a new gated builtin comes with a corpus
# program whose first line is ``# EXPECT: E412``.
CORPUS_REFUSAL_GAPS = frozenset(
    {
        "clock_elapsed",
        "clock_format",
        "clock_parse",
        "datetime_elapsed",
        "datetime_format",
        "datetime_now",
        "datetime_parse",
        "fs_each_chunk",
        "fs_each_line",
        "fs_read_bytes",
        "fs_write_bytes",
        "http_fetch_bytes",
        "http_request",
        "http_respond",
        "http_route",
        "math_random_float",
        "math_random_int",
        "print_",
        "random_float",
        "regex_find_all",
        "regex_replace",
        "sleep_ms",
        "spawn",
        "spawn_with_input",
        "stdin_each_line",
    }
)


def _refused_in_security_corpus() -> set[str]:
    named: set[str] = set()
    for path in SECURITY_CORPUS.rglob("*.geno"):
        text = path.read_text(encoding="utf-8")
        if text.startswith("# EXPECT: E412"):
            named |= _names(text)
    return named


def test_gated_builtin_has_a_refusal_program_in_the_security_corpus() -> None:
    gated = {name for name, (_params, cap) in BUILTIN_MANIFEST.items() if cap}
    uncovered = gated - _refused_in_security_corpus()

    missing = sorted(uncovered - CORPUS_REFUSAL_GAPS)
    assert not missing, (
        f"{missing} are capability-gated but no program under "
        "geno/tests/security_corpus/ calls them without the capability: add "
        "capability_denied_<name>.geno starting with '# EXPECT: E412'"
    )
    covered_now = sorted(CORPUS_REFUSAL_GAPS - uncovered)
    assert not covered_now, (
        f"{covered_now} have a refusal program now: remove them from "
        "CORPUS_REFUSAL_GAPS"
    )
