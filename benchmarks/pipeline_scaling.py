"""Warm Geno pipelines and scaling probes. Run from the repository root.

The symbols workload requires the lsp extra.

    PYTHONHASHSEED=0 python3 -m benchmarks.pipeline_scaling --runs 5
    python3 -m benchmarks.pipeline_scaling --case types --profile /tmp/profiles

One warmup, uninstrumented wall times, then a separate tracemalloc pass.
Profiles contain cProfile stats and the largest *live* allocation sites at
return. Input construction and result fingerprinting are outside measurement.
Use benchmarks/cli_latency.py separately for fresh interpreter processes.
"""

from __future__ import annotations

import argparse
import cProfile
import gc
import hashlib
import json
import statistics
import tempfile
import time
import tracemalloc
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import geno
from geno.diagnostics import apply_fixes
from geno.source_lints import find_division_comments

ROOT = Path(__file__).resolve().parents[1]
Work = Callable[[], Any]


def checked(result: geno.CheckResult) -> str:
    if not result.ok:
        raise ValueError(result.diagnostics)
    return "".join(str(d) for d in result.diagnostics)


def run_todo(source: str) -> str:
    result = geno.run(source, config=geno.RunConfig(capabilities={"print"}))
    if not result.ok or result.value != 0:
        raise ValueError(result.diagnostics)
    return result.output


def check_source(source: str) -> Work:
    return lambda: checked(geno.check(source))


def modules(n: int) -> Work:
    sources = {f"Part{i}": f"type Record{i} = Row{i}(key: Int)\n" for i in range(n)}
    source = "".join(f"import {name}\n" for name in sources)
    source += "func main() -> Int\n    return 0\nend func\n"
    return lambda: checked(geno.check(source, modules=sources, target="node-cli"))


def wrappers(n: int) -> str:
    return (
        "".join(
            f"type Box{i}[T] = Wrap{i}(value: Box{i + 1}[T])\n" for i in range(n - 1)
        )
        + f"type Box{n - 1}[T] = Wrap{n - 1}(value: T)\n"
    )


def functions(n: int) -> str:
    return (
        "".join(
            f"func step{i}() -> Int\n    example () -> 0\n"
            f"    return step{i + 1}()\nend func\n"
            for i in range(n - 1)
        )
        + f'func step{n - 1}() -> Int\n    example () -> 0\n    print("ok")\n    return 0\nend func\n'
    )


def symbols(source: str, path: Path) -> Work:
    from lsprotocol import types
    from pygls.workspace import Workspace

    from geno.lsp_server import create_server

    server = create_server(diag_debounce_sec=0)
    workspace = Workspace(None, sync_kind=types.TextDocumentSyncKind.Full)
    server.lsp._workspace = workspace
    uri = path.as_uri()
    path.write_text(source, encoding="utf-8")
    workspace.put_text_document(types.TextDocumentItem(uri, "geno", 1, source))
    handler = server.lsp._get_handler(types.TEXT_DOCUMENT_DOCUMENT_SYMBOL)
    params = types.DocumentSymbolParams(types.TextDocumentIdentifier(uri))

    def request() -> Any:
        result = handler(params)
        if not result:
            raise ValueError("No document symbols")
        return result

    return request


def fixes(n: int) -> Work:
    source = "    total = total // 2\n" * n
    edits = [d.fixes[0] for d in find_division_comments(source, "Main.geno")]
    assert len(edits) == n

    def apply() -> str:
        result, count = apply_fixes(source, edits)
        assert count == n
        return result

    return apply


def cases(directory: Path, selected: str | None) -> Iterator[tuple[str, Work]]:
    todo = (ROOT / "benchmarks/fixtures/medium.geno").read_text(encoding="utf-8")
    if selected in (None, "real"):
        yield "todo-check", lambda: checked(geno.check(todo))
        yield "todo-run", lambda: run_todo(todo)
        yield "todo-python", lambda: geno.compile_to_python(todo)
        yield "todo-js", lambda: geno.compile_to_js(todo)
        yield (
            "selfhost",
            lambda: checked(geno.check_path(str(ROOT / "selfhost/Main.geno"))),
        )
    for scale in (1, 10, 100):
        if selected in (None, "types"):
            n = 15 * scale
            yield f"types-{n}", check_source(wrappers(n))
        if selected in (None, "effects"):
            n = 5 * scale
            yield f"effects-{n}", check_source(functions(n))
        if selected in (None, "symbols"):
            n = 50 * scale
            yield f"symbols-{n}", symbols(functions(n), directory / "Main.geno")
        if selected in (None, "fixes"):
            n = 100 * scale
            yield f"fixes-{n}", fixes(n)
        if selected in (None, "modules"):
            yield f"modules-{scale}", modules(scale)


def fingerprint(result: Any) -> tuple[int, str]:
    data = (result if isinstance(result, str) else repr(result)).encode()
    return len(data), hashlib.sha256(data).hexdigest()


def measure(name: str, work: Work, runs: int, profile: Path | None) -> None:
    expected = fingerprint(work())
    samples = []
    for _ in range(runs):
        gc.collect()
        start = time.perf_counter_ns()
        result = work()
        samples.append((time.perf_counter_ns() - start) / 1e6)
        assert fingerprint(result) == expected
        del result
    gc.collect()
    tracemalloc.start()
    result = work()
    _, peak = tracemalloc.get_traced_memory()
    if profile:
        snapshot = tracemalloc.take_snapshot()
    tracemalloc.stop()
    assert fingerprint(result) == expected
    if profile:
        profile.mkdir(exist_ok=True, parents=True)
        sites = snapshot.statistics("lineno")[:20]
        (profile / f"{name}.txt").write_text(
            "\n".join(map(str, sites)), encoding="utf-8"
        )
        profiler = cProfile.Profile()
        profiled = profiler.runcall(work)
        assert fingerprint(profiled) == expected
        profiler.dump_stats(str(profile / f"{name}.prof"))
    print(
        json.dumps(
            {
                "name": name,
                "median_ms": statistics.median(samples),
                "ms": samples,
                "peak_bytes": peak,
                "output_bytes": expected[0],
                "sha256": expected[1],
            }
        ),
        flush=True,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--case", choices=["real", "types", "effects", "symbols", "fixes", "modules"]
    )
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--profile", type=Path)
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("--runs must be positive")
    with tempfile.TemporaryDirectory() as tmp:
        for name, work in cases(Path(tmp).resolve(), args.case):
            measure(name, work, args.runs, args.profile)


if __name__ == "__main__":
    main()
