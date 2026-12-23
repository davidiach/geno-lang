# Geno for VS Code

> **Status: Experimental** — This extension tracks Geno's pre-1.0 preview status. See the [maturity matrix](https://github.com/davidiach/geno-lang/blob/main/docs/MATURITY.md) and [preview program](https://github.com/davidiach/geno-lang/blob/main/docs/preview-program.md).

Syntax highlighting and error diagnostics for the [Geno](https://github.com/davidiach/geno-lang) programming language.

## Features

- **Syntax highlighting** for `.geno` files (keywords, types, strings, comments, operators)
- **Language server integration (LSP)** — diagnostics with quick fixes, hover types, go-to-definition, receiver method/field completion, signature help, rename, references, and formatting when `geno-lang[lsp]` is installed
- **Fallback diagnostics** — runs `geno check` on save when the LSP extra is unavailable
- **Code snippets** for common patterns (`func`, `if`, `match`, `matchres`/`matchresult`, `matchoption`, `type`, `trait`, `impl`, `for`, `while`, `pipe`)
- **Comment toggling**, bracket matching, and a **Run Geno File** command (`Ctrl+Shift+R` / `Cmd+Shift+R`). It runs `geno run` as a VS Code task: unsaved files are saved first (`task.saveBeforeRun`), the panel stays open after the program ends, and a new run replaces one that is still going

## Requirements

- [Geno](https://github.com/davidiach/geno-lang) must be installed and available on your PATH (`pip install geno-lang`, or `pip install "geno-lang[lsp]"` for full LSP features)

## Installation

> **Not yet published.** The extension is an unreleased development preview and is not on the
> VS Code Marketplace. The packaged `.vsix` includes the runtime LSP client.

Building and packaging requires Node.js 22–24 (VSCE 4 requires Node.js 22 or
newer). Package and install a `.vsix` locally:

```bash
cd vscode-geno
npm ci
npm run compile
npm run package
code --install-extension "geno-$(node -p "require('./package.json').version").vsix"
```

`npm run package` names the file after the version in `package.json`, which is
how `scripts/release-gate-vscode.sh` finds it too, so deriving it here keeps the
command correct across version bumps.

VSCE's Azure Identity dependency still requests MSAL Node 6.x, which is affected
by [GHSA-xcx6-jx8p-x3h5](https://github.com/advisories/GHSA-xcx6-jx8p-x3h5).
The Azure Identity override selects patched MSAL Node 7.1.1 or later within 7.x
for this build tool. It is scoped directly to Azure Identity so npm 10 (used with
Node.js 22 in CI) also applies it when the dependency is hoisted. Remove the
override when VSCE's dependency chain selects a patched version itself;
validate authentication initialization and VSIX packaging
when changing it. These authentication packages are development dependencies.
