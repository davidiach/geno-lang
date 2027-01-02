# LLM Correctness Benchmark Methodology

This document defines the reproducible run plan for a future public Geno vs
Python LLM correctness benchmark. Public frontier-model publication is deferred,
but the methodology stays tracked so a later run can be audited.

## Research Question

Does prompting frontier LLMs to write Geno produce more correct solutions than
prompting the same models to write Python for the same benchmark tasks?

## Corpus

Use the checked-in benchmark corpus under `benchmark/problems/`. A publishable
run must use all 78 problems unless the results document clearly marks the run
as a smoke test.

Before a publishable run:

```bash
python3 scripts/validate_benchmark.py
python3 scripts/run_experiment.py --config experiment/config.frontier.yaml --dry-run
```

## Conditions

Run every selected problem under every `(model, language, trial)` condition.

- Languages: `geno`, `python`
- Trials per condition: 3 minimum
- Temperature: `0.0` where the provider accepts it; Claude and GPT-5-class
  or o-series requests carry none and run at the provider default
- Max tokens: `2048` unless a provider requires a documented adjustment
- Execution timeout: `5.0` seconds per evaluation
- Prompting mode: zero-shot unless the config records `few_shot_examples`

The canonical config is `experiment/config.frontier.yaml`. Before running, set
the exact provider model IDs and snapshot metadata in that file. The runner
persists those fields in `results/<experiment_id>/config.json`.

Set `GENO_EXPERIMENT_REPO_REVISION` to the commit being evaluated before a
publishable run, for example with `git rev-parse HEAD`.

## Required Artifacts

A publishable result directory must include:

- `config.json`
- `generations.json`
- `evaluations.json`
- `metrics.json`
- `report.txt`
- the combined `results.json` written by `scripts/run_experiment.py --config`

The raw generation artifacts are part of the result. Do not publish only the
aggregate report.

## Prompts And Repair

The Geno prompt is `GENOTYPE_SPEC` in `experiment/prompts.py`: the rules under
"System Prompt Essentials" in `docs/llm-prompting.md` (a test keeps the two
identical) followed by a complete reference program. The program and the
few-shot samples are checked to type-check, pass their examples, and be in
`geno fmt` form, so the prompt never teaches syntax the language rejects.

Two repair conditions are reported beside pass@1, never instead of it:

- **Autofix** (on by default; `--no-autofix` or `autofix: false` turns it
  off): a Geno solution that fails to parse or type-check is run through
  `geno.fix`, which applies the fixes Geno's diagnostics carry, and evaluated
  again. No model call is made. The fixed code is recorded in
  `autofix_results`.
- **Repair** (`--max-repair-rounds N`): the model is re-prompted with the
  diagnostics of its failed attempt. A Geno attempt's errors are listed as
  `geno check` reports them, with stable code, line and column, and the title
  of the fix each carries. Hidden tests are never revealed.

## Evaluation

A solution passes when every visible and hidden test passes. The rules below
apply to the initial attempt and to both repair conditions.

A Geno solution is checked as `geno.check` checks a source: an import of a
standard module resolves to `geno/std`, and any other import is an error. It
runs in the interpreter with its default limits and the execution timeout per
call.

A Python solution runs as ordinary Python, in a separate process that holds no
provider key. The process has CPU, memory and time limits and refuses files,
other processes and the network. Every limit that a solution can meet is stated
in the Python prompt, in these words (`python_limits` in
`benchmark/python_sandbox.py`; a test keeps the two identical):

```text
Your code runs in a separate process without files, network or other
processes.
- These standard modules can be imported: `__future__`, `abc`, `bisect`,
  `collections`, `collections.abc`, `copy`, `csv`, `dataclasses`, `datetime`,
  `decimal`, `enum`, `fractions`, `functools`, `graphlib`, `heapq`, `io`,
  `itertools`, `json`, `math`, `numbers`, `operator`, `queue`, `random`, `re`,
  `statistics`, `string`, `textwrap`, `typing`, `unicodedata`, `urllib.parse`.
  `json` has only `dumps`, `loads` and `JSONDecodeError`. `sys` can be imported
  and has only `float_info`, `getrecursionlimit`, `maxsize`, `maxunicode`,
  `setrecursionlimit`, `version_info`. Any other import fails.
- These builtins are missing: `breakpoint`, `compile`, `dir`, `eval`, `exec`,
  `exit`, `globals`, `help`, `input`, `locals`, `open`, `quit`, `vars`.
- Classes, decorators, dataclasses and the usual special methods work.
  Metaclasses and `type` with three arguments do not, and a class cannot define
  `__class_getitem__`, `__del__`, `__delattr__`, `__delete__`, `__get__`,
  `__getattr__`, `__getattribute__`, `__index__`, `__init_subclass__`,
  `__instancecheck__`, `__length_hint__`, `__mro_entries__`, `__new__`,
  `__set__`, `__set_name__`, `__setattr__`, `__subclasscheck__` or
  `__match_args__`.
- `__class__`, `__name__` and `__doc__` can be read; other special attributes
  such as `__dict__` and `__globals__` cannot, also not with `getattr` or a
  format string.
- `functools.singledispatch`, `string.Formatter`, `dataclasses.make_dataclass`,
  `typing.get_type_hints` and `typing.ForwardRef` are missing, and
  `functools.wraps` takes only the function.
- What `print` writes is discarded. Only the returned value is checked, and it
  must be plain data: numbers, `bool`, `str`, `None`, lists, tuples, dicts or
  sets.
- Each call may take 5 seconds, the process may use 512 MB of memory, and the
  recursion limit is Python's default until `sys.setrecursionlimit` changes it.
```

The time limit is the configured execution timeout.

## Metrics

Report:

- pass@1 for every model and language
- pass@k when `trials_per_condition > 1`
- parse success rate
- type-check success rate
- visible and hidden test pass rates
- aggregate Geno vs Python pass-rate delta
- difficulty breakdown
- error-category breakdown: syntax, type, runtime, wrong answer, timeout,
  incomplete
- Geno pass@1 after autofix, and pass after repair when repair rounds ran

The sample size of every test is the number of distinct problems, not of
trials. Trials of one problem repeat each other's mistakes, so counting them as
separate observations would make any difference significant once there are
enough trials:

- Pass rates, and their difference, are means over all trials.
- McNemar's test, its contingency table and Cohen's g count each problem once
  per language. A problem passes when more than half of its trials pass, so a
  tie is a failure, in both languages alike. With one trial this is the trial's
  own outcome.
- In the chi-square test of error categories, the trials of a problem share
  its weight of one.
- Confidence intervals use the number of problems.

`metrics.json` gives the number of problems as `n_problems` and of trials as
`n_trials` or `n_evaluations`.

## Publication Gate

Commit a result only when:

- the benchmark corpus validates cleanly
- the run config records exact model IDs and run date
- the result directory contains raw prompts, raw model responses, extracted
  code, evaluations, metrics, and report
- `generation_outcomes` in `metrics.json` counts no `error` or `truncated`
  generation: a failed call or a reply cut off at the output limit is not a
  model answer, so rerun before publishing
- `docs/benchmark/llm-correctness-results.md` links the exact result directory
  and summarizes the topline claim without omitting failures
