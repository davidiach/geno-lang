# Contributing to Geno

## Setup

```bash
git clone https://github.com/davidiach/geno-lang.git
cd geno-lang
python3 -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
python3 -m pip install -e ".[dev]"
pre-commit install --hook-type pre-commit --hook-type commit-msg
```

## Making a change

1. When reporting a bug, include the steps that reproduce it and the behavior
   you expected. Link the issue in your pull request if one exists.
2. Make the change, with tests.
3. Run `python3 scripts/local_ci.py changed`. It lints and type-checks your diff
   and runs the tests and validators of every subsystem the diff touches.
   For language-server changes or the wider `full` and `release` gates, run
   `python3 -m pip install -e ".[dev,lsp]"` first. Use `--dry-run` to see which
   checks will run.
4. Open a pull request from the template. CI checks that the title is a
   [Conventional Commits](https://www.conventionalcommits.org/) subject and that
   the Local Validation section is filled in. Before merging, routine changes
   need green relevant checks and human approval from a subsystem owner. See
   [Governance](GOVERNANCE.md#decision-classes) for the review policy.

A change to the language contract starts as a
[design proposal](docs/proposals/README.md).

Contributions are welcome across the language, the benchmark corpus, the
analysis tools, the documentation, and the tests. Research extensions (new
models, domains, or human-factors studies) start as an issue.

## License

By contributing, you agree that your contributions will be licensed under the
Apache License 2.0.
