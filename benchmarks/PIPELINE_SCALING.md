# Geno pipeline performance audit

## Reproduce the measurements

Use a development install with the LSP extra. Run from the repository root.
Use the same interpreter and copy the same harness into both checkouts. The
baseline for this audit is `2495cae`. No changes to the performance budgets
are needed to run it.

```sh
python3 -m pip install -e ".[dev,lsp]"
export PYTHONHASHSEED=0
export XDG_RUNTIME_DIR="$(mktemp -d)"
export XDG_CACHE_HOME="$XDG_RUNTIME_DIR/cache"
python3 -m benchmarks.pipeline_scaling --runs 5 --profile "$XDG_RUNTIME_DIR/profiles" > "$XDG_RUNTIME_DIR/results.jsonl"
python3 benchmarks/cli_latency.py --json --runs 5 > "$XDG_RUNTIME_DIR/cli.json"
python3 -m pstats "$XDG_RUNTIME_DIR/profiles/types-1500.prof"
```

Inside pstats, use `sort cumulative` and `stats 15` to see the busiest paths.
For a subset, pass `--case real`, `modules`, `types`, `effects`, `symbols` or
`fixes` to the scaling harness. Each row has all timing samples, the median,
peak traced bytes and an output digest. The adjacent profile text files show
the largest allocations still live at return. Transient allocations can
contribute to the peak without appearing in that snapshot.

The warm workloads each get one untimed warmup. Input generation, explicit
garbage collection and fingerprinting happen outside the timer. The harness
measures peak Python allocations with tracemalloc in a separate invocation,
then runs cProfile separately. Peaks exclude pre-existing caches, fixtures,
native allocations and child processes. The CLI suite measures fresh Python
processes with warm filesystem caches. Measurements below use CPython 3.11.15
on macOS arm64.

## What runs

- The frozen 147-line Todo app exercises lexing, parsing, checking, examples,
  pattern matching, higher-order calls, interpretation with the print capability
  and both compiling backends. Each compile includes target selection and
  type checking. The eight-module self-hosted frontend exercises file resolution,
  cached AST deserialization, module summaries, body checks and linting.
- The module workload imports N distinct record definitions and checks the
  program for `node-cli`, including backend validation. The type workload
  wraps a mutable field in a chain of N generic definitions. The effect workload
  declares N functions in caller-first order, ending in a print.
- The editor workload requests all N document symbols through the registered
  handler, including conversion to protocol positions on a warm symbol table.
  The edit workload applies N separate W302 division fixes. Generating the
  diagnostics is outside the measurement.

## Findings ranked by reach, measured cost and risk

1. **Target diagnostics.** A checker constructs suggestions for every unavailable
   builtin. The old 100-module check parsed the same target matrix 2,627 times.
   Cache only the most recent diagnostic parse, keyed by file contents. A
   lookup still reads the current file. Profile loading, capability checks,
   missing-file behavior and parse errors remain independent of that cache.
2. **Bulk fixes.** The old selector compared every disjoint span with all earlier
   spans and rebuilt the whole source per edit. Sort once and join source slices
   once for disjoint edits. For E edits, ordered input takes linear work in E
   plus the text size. Unordered input adds O(E log E) sorting. Conflicts,
   unusual coordinates and string subclasses take the original priority and
   reverse-slicing path, which can still be quadratic.
3. **Editor ranges.** Each symbol split the entire document. Split once per
   document for a symbol request and reuse the current document's lines for
   highlights, references and rename. A literal search with shared Unicode
   word-boundary checks avoids compiling thousands of distinct regexes.
   Partial matches still use the original search and fallback column. No line
   index survives an edit. Cross-file reads and the rename completeness
   check still run.
4. **Generic variance.** In a forward chain of 1,500 definitions the old checker
   made 2,251,500 variance computations. Record actual type lookups and revisit
   only readers of changed definitions. The queue retains pass and declaration
   order, including for previously computed summaries. A chain needs at most
   2N computations plus queue operations. Dense graphs can still require
   repeated field scans. The index trades some peak memory for less CPU work.
5. **Effect inference.** A forward chain of 500 functions took 250,500 signature
   evaluations. When all expression rechecks are identifier reads, revisit
   readers of changed signatures in source order. The initial body check and
   final diagnostic pass always run. Computed expressions, implementation
   methods, inference errors and editor binding collection retain full sweeps.
   These cases can still scale quadratically.

## Measurements

Times are medians of five runs. The last column compares the largest two
sizes in each series, a 10× increase in input.

| Workload | Before, ms | After, ms | Speedup | Peak KiB, before → after | Time growth, before → after |
|---|---:|---:|---:|---:|---:|
| Todo check | 4.59 | 4.78 | 0.96× | 374 → 373 | — |
| Todo run | 5.80 | 5.98 | 0.97× | 523 → 523 | — |
| Todo Python compile | 26.50 | 9.23 | 2.87× | 2,764 → 2,763 | — |
| Todo JS compile | 37.70 | 9.59 | 3.93× | 978 → 978 | — |
| Self-hosted frontend check | 482.66 | 496.92 | 0.97× | 19,367 → 19,367 | — |
| Node target modules (1) | 60.93 | 3.84 | 15.88× | 692 → 691 | — |
| Node target modules (10) | 340.44 | 13.10 | 25.99× | 793 → 789 | — |
| Node target modules (100) | 3,090.71 | 103.36 | 29.90× | 1,664 → 1,665 | 9.1× → 7.9× |
| Generic types (15) | 0.71 | 0.54 | 1.30× | 163 → 167 | — |
| Generic types (150) | 26.34 | 4.77 | 5.53× | 804 → 840 | — |
| Generic types (1,500) | 2,306.45 | 47.09 | 48.98× | 7,457 → 7,875 | 87.6× → 9.9× |
| Forward calls (5) | 0.77 | 0.67 | 1.16× | 137 → 135 | — |
| Forward calls (50) | 19.69 | 4.65 | 4.24× | 411 → 414 | — |
| Forward calls (500) | 1,587.12 | 45.34 | 35.00× | 3,225 → 3,284 | 80.6× → 9.8× |
| Document symbols (50) | 1.38 | 1.13 | 1.22× | 59 → 59 | — |
| Document symbols (500) | 31.02 | 9.59 | 3.23× | 553 → 553 | — |
| Document symbols (5,000) | 2,042.44 | 95.77 | 21.33× | 5,498 → 5,323 | 65.8× → 10.0× |
| Disjoint edits (100) | 0.32 | 0.07 | 4.35× | 39 → 37 | — |
| Disjoint edits (1,000) | 20.98 | 0.84 | 24.84× | 390 → 373 | — |
| Disjoint edits (10,000) | 2,024.20 | 7.91 | 256.03× | 3,887 → 3,738 | 96.5× → 9.4× |

All 20 output digests matched. For checks, this compares success and diagnostic
text. For symbols, the digest covers the returned protocol objects' representation.
The Todo app printed 274 UTF-8 bytes and produced identical Python (298,593 bytes)
and JavaScript (264,576 bytes). The 10,000-edit result was 220,000 bytes.

| Fresh CLI process | Before, ms | After, ms |
|---|---:|---:|
| version | 32.42 | 33.99 |
| check-medium | 100.76 | 106.77 |
| test-medium | 115.63 | 107.69 |
| run-hello | 240.69 | 248.52 |
| run-medium | 246.31 | 248.98 |
| compile-medium | 136.64 | 101.24 |

### What accounts for the difference

In warm cProfile runs, the 100-module workload went from 2,627 TOML parses
to one. The independent target profile load still runs. The Python and JS
compilers went from 17 and 27 parses respectively to one each. Variance
computations fell from 2,251,500 to 2,999 and signature evaluations from
250,500 to 999. The editor split the source once instead of 5,000 times.
The disjoint fix path avoided 49,995,000 pairwise conflict checks.

At 1,500 types, peak Python memory rose by 418 KiB (+5.6%). At 500 calls,
it rose by 59 KiB (+1.8%). At 10,000 fixes it fell by 149 KiB (3.8%).
There was no order-of-magnitude memory or artifact size reduction.
Positions, protocol object copies and the line list accounted for about 3.5 MiB of
live allocations at 5,000 symbols. The compiler snapshots showed large strings
during Python trace-table assembly. The measurements include the returned
strings and exclude the one-entry suggestion cache primed by warmup. Separately,
tracemalloc showed about 82 KiB retained for the repository's target matrix
after garbage collection, measured by clearing the cache.

The version command bypasses type checking. It provides a control for process
startup and machine load. The table uses back-to-back runs of the original
and patched checkouts after the test jobs finished. Todo checking and
interpretation and the self-hosted check ran 3–4% slower in this comparison.
The direction reversed between runs, so these changes are inconclusive.
Fresh CLI compilation took 26% less time. The import trace showed the parser
and type checker loading on compilation. Startup imports are unchanged
apart from the standard-library dependencies of the optimizations.

## Review boundaries

The compiler already shares runtime helpers and tree-shakes parts of the
JavaScript prelude. Runtime text dominates both Todo artifacts. Reducing the
emitted text would change the requested byte-for-byte output contract. The
audit also retained the interpreter's value snapshots, cache deserialization
checks, separate pre- and post-inference validation, and isolated execution.
Self-hosting spends much of its CPU in expression and constructor checking.
Those passes record and consume different facts. The measurements do not
establish a safe way to skip one.

The review compared 25,000 generated edit batches, 30,000 batches including
non-integer coordinates, 50,000 Unicode symbol ranges, 500 call graphs and
128 fixture or example sources with the baseline. An earlier implementation
tried to slice with invalid coordinates before resolving conflicts. The final
version sends those batches to the original priority rules before slicing.
The review also compared variance results against ordered full sweeps on
11,335 synthetic graphs where the reference converged within 32 passes.
These included pre-populated summaries.
A FIFO prototype could oscillate on such a graph. The regression test exercises
the declaration-ordered fix. The comparison excludes 665 synthetic seeds that
did not settle within the reference limit.
