# Getting Started with Geno

## Installation

Install Geno from PyPI in a fresh virtual environment:

```bash
python -m pip install geno-lang
geno --version
```

To pin this release, use `python -m pip install geno-lang==0.7.0`.

For development:

```bash
git clone https://github.com/davidiach/geno-lang.git
cd geno-lang
pip install -e ".[dev]"
```

## Your First Program

Create a file called `hello.geno`:

```geno
func greet(name: String) -> String
    example "Alice" -> "Hello, Alice!"
    return "Hello, " + name + "!"
end func

func main() -> String
    return greet("World")
end func
```

Run it:

```bash
geno run hello.geno
# => Hello, World!
```

## Start a CLI project

```bash
geno init hello --template cli
cd hello
geno check .
geno test .
geno run Main.geno
```

`geno init .` starts a project in the current folder. It keeps a `README.md` and a
`.gitignore` that are already there, and refuses to overwrite any other file.
Each template has a `.gitignore` for the installed packages in `geno_modules/`
and for build output.

When you change a helper in `Main.geno`, add an `example` for the new behavior
and repeat the last three commands. See [Common Pitfalls](../reference/common-pitfalls.md)
for the named-argument and example rules.

`geno run` invokes `main` in the entry module. The manifest's `entrypoint`
selects a module. Without it, the entry module is the only module of the
project that defines `main`, or the `init`, `update` and `render` of a browser
app, or `Main` when several do and it is one of them. In a project with targets
that do not include `browser`, only `main` counts. Every command uses the same
rule. A `main` with parameters is an ordinary function in a module that
another one of the project imports. If a module other than a test module, which
has `test` blocks and no `export`, imports the only module with a `main`, the
project is a library and that `main` does not run, unless its module is `Main`.
When a command has to guess, for example because several modules have a `main`
and none is `Main`, it warns. A later release will stop and ask instead, or
start the only module that can start, even if another one imports it
([proposal 0032](../proposals/0032-choosing-the-entry-module.md)). Set
`entrypoint` in `geno.toml` to decide.
To run another function of the entry module, name it: `geno run --entry seed .`
runs `seed` instead of `main`, with the same rules for its result and its
failure. It must take no parameters. Only `geno run` has this option: a compiled
program or a build runs `main`.
A returned `String` is displayed and exits 0. A returned `Int` sets the exit
status modulo 256.

If you add `cli_args()`, use `geno run Main.geno --cap env -- input.csv`.
Everything after `--` belongs to the program. Without it, `geno run` passes on
the arguments after the file that it does not know, and warns about one that
looks like a mistyped option of its own, such as `--timout`.
This grants exactly `env` inside the process sandbox. Include `print` in
the list if the program calls it. See [#68](https://github.com/davidiach/geno-lang/issues/68)
and the [capability reference](../reference/capabilities.md) for supported grants.

## The REPL

Start an interactive session:

```bash
geno repl
```

Try evaluating expressions:

```
>>> 2 + 3
=> 5
>>> let x: Int = 10
Defined.
>>> x * 2
=> 20
>>> var total = 0
Defined.
>>> for i in [1, 2, 3] do
...     total = total + i * x
... end for
>>> total
=> 60
>>> import Math
Imported.
>>> Math.sqrt(16.0)
=> 4.0
```

The prompt takes what the body of `main` takes: a `let` or `var` with any value,
an assignment, `for`, `while`, `if` and `match` statements, and `await`. Names
stay bound for later inputs and functions, and can be bound again with another
type. An input goes on in the next line while a block or a bracket is open, and
after a line that ends in an operator, `=`, `|` or `,`. A `type` goes on while
lines start with `|`; an empty line ends it.

`import` finds a standard module, or one in the current directory.
`:load Main.geno` loads a file with everything it imports, and `:help` lists
the other commands.

## Type Checking

Check a file for type errors without running it:

```bash
geno check hello.geno
# Type check passed: hello.geno
#   2 definitions, 1 module
```

When an error has an unambiguous correction, such as a misspelled name, the
message says so (`fix: Change 'lenght' to 'length'`). `geno check --fix
hello.geno` applies every such fix and then checks again. Given a directory, it
fixes the files of that project, but not those of installed packages. Editors
offer the fixes as quick fixes.

`geno check` takes any number of files and directories, and checks the current
directory when you name none. It exits 1 when any of them has an error. With
`--json` it prints one object for scripts and CI:

```json
{
  "ok": false,
  "diagnostics": [
    {
      "code": "E302",
      "message": "Undefined function: lenght. Did you mean 'length'?",
      "severity": "error",
      "location": {"line": 2, "column": 12, "filename": "/work/hello.geno"},
      "fixes": [
        {
          "title": "Change 'lenght' to 'length'",
          "edits": [
            {
              "start": {"line": 2, "column": 12},
              "end": {"line": 2, "column": 18},
              "text": "length"
            }
          ]
        }
      ]
    }
  ],
  "paths": [{"path": "hello.geno", "ok": false, "errors": 1, "warnings": 0}]
}
```

The diagnostics have the shape that `geno run --json` gives them. `location` is
absent when an error has no place in a file, and `fixes` when there is no
unambiguous correction. An entry of `paths` also lists its `skipped_files`, if
any, and with `--fix` the number of fixes `applied`.

The path `-` is a program on standard input, in `geno check -`, `geno run -` and
`geno fmt -`. Its imports are resolved from the current directory, and errors
call it `<stdin>`. `geno fmt -` writes the formatted program to standard output.
A program run this way finds its own standard input already read to the end.

## Formatting

`geno fmt` puts every file under a path in the one canonical layout:

```bash
geno fmt .            # rewrite files in place
geno fmt --check .    # exit 1 if any file would change (for CI)
geno fmt --diff .     # show the changes without writing them
```

It takes several files and directories too: `geno fmt src Main.geno`.

Installed packages in `geno_modules/` are left as they are, unless the path is
inside that directory.

The layout is four-space indentation per block, with:

- a match arm's body, when it is written below `| pattern ->`, indented under
  the arm;
- a line that starts with `.method(...)` or `|>`, or follows a line ending in
  an operator, indented one step further;
- one space around binary operators and `->` and after `,` and `:`, and none
  inside brackets or before a call's `(`;
- at most one blank line in a row.

Line breaks, comments and string contents are kept as written; a comment over
several lines moves as a whole with its first line. A file keeps its line
endings, LF or CRLF. Formatting never changes what a file means: a file whose
formatted text would parse to a different program is left unchanged and
reported. Every Geno program in the Geno repository is kept in this form.
Editors format through the language server (`geno lsp`).

## Compiling

### To Python

```bash
geno compile hello.geno -o hello.py
python3 hello.py
```

### To JavaScript

```bash
geno compile --target js hello.geno -o hello.js
node hello.js
```

## Multi-File Projects

Geno supports importing modules from the filesystem. Given this structure:

```
project/
  Main.geno
  Utils.geno
```

`Utils.geno`:
```geno
func double(x: Int) -> Int
    example 3 -> 6
    return x * 2
end func
```

`Main.geno`:
```geno
import Utils

func main() -> Unit
    print(double(21))
    return ()
end func
```

```bash
geno run Main.geno
# 42
```

This `main` prints 42 and returns `Unit`, so the command exits 0.
Returning the integer 42 instead would exit 42 without displaying it. See
[Entrypoint results and imports](../reference/runtime-semantics.md#entrypoint-results-and-imports).

Import resolution looks for `ModuleName.geno` in the same directory as the importing file.
A command given the project's directory, such as `geno run .`, takes only the
modules that `files` in `geno.toml` lists, or every `.geno` file next to
`geno.toml` when it has no `files`. Given a directory, `geno check` and
`geno test` name the other `.geno` files below it that they leave out, as a
warning that does not change the exit status; `geno test --json` lists them
under `skipped_files`. A new project has no `files`, so a module or test module
added next to `geno.toml` is picked up. To keep modules in sub-folders, list all
of them: `files = ["Main", "src/Shapes"]`.

## Capabilities

Some builtins require explicit capabilities for security. Plain `geno run`
grants `print`, `clock` and `random`. `--cap` grants exactly the capabilities
it lists, for examples and `main`, and the program still runs in the
process sandbox with its time, memory and process limits:

```bash
# Print output and regular expressions
geno run myfile.geno --cap print,regex

# File I/O (and print)
geno run myfile.geno --cap fs,print

# HTTP requests (Linux and macOS)
geno run myfile.geno --cap http,print

# Program arguments with cli_args()
geno run myfile.geno --cap env,print -- input.csv

# Environment variables: allow each name the program reads
geno run myfile.geno --cap env,print --allow-env HOME

# Multiple capabilities (comma-separated)
geno run myfile.geno --cap print,fs,env -- input.csv
```

`geno test`, `geno watch` and `geno repl` take the same `--cap` and
`--allow-env`. The examples of a function that matches a regular expression pass
with `geno test . --cap regex`.

The sandbox never grants `process` or `serve`, and does not grant `stdin` (or
`http` on Windows) yet. For trusted code only, `geno run --unsafe --cap ...`
runs the program in the interpreter without process isolation, where they
work. See the
[Capability Reference](../reference/capabilities.md) for every capability and
lane.

## What's Next?

- [Language Tour](language-tour.md) -- learn Geno's types, functions, and features
- [Building Your First App](first-app.md) -- build a complete program step by step
