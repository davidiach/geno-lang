#!/usr/bin/env python3
"""Smoke-test the public first-run path from an installed Geno command.

This script intentionally shells out to ``geno`` from a temporary directory
instead of importing the source tree. It covers the README/getting-started
happy path plus the major user-facing commands.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

HELLO_SOURCE = """\
func greet(name: String) -> String
    example "Alice" -> "Hello, Alice!"
    return "Hello, " + name + "!"
end func

func main() -> String
    return greet("World")
end func
"""


APP_SOURCE = """\
type Model = Model(count: Int)

func init() -> Model
    return Model(0)
end func

func update(model: Model, dt: Float) -> Model
    return Model(model.count + 1)
end func

func render(model: Model) -> Unit
    clear_screen("#111111")
    draw_text(
        text: "Count: " + to_string(model.count),
        x: 24,
        y: 32,
        size: 18,
        color: "#ffffff"
    )
    return ()
end func
"""


def _run(command: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(  # noqa: S603
        command,
        cwd=cwd,
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        print(f"Command failed: {' '.join(command)}", file=sys.stderr)
        print(result.stdout, file=sys.stderr)
        print(result.stderr, file=sys.stderr)
        raise SystemExit(result.returncode)
    return result


def _run_expect_failure(
    command: list[str], cwd: Path
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(  # noqa: S603
        command,
        cwd=cwd,
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode == 0:
        raise SystemExit(f"command unexpectedly passed: {' '.join(command)}")
    return result


def _find_command(name: str) -> str | None:
    return shutil.which(name)


def _smoke_mcp(geno: list[str], tmp: Path) -> None:
    _run([*geno, "init", "mcp-smoke"], tmp)
    project = tmp / "mcp-smoke"
    # A project of its own: a broken file of the starter would fail its tests.
    broken = project / "broken"
    broken.mkdir()
    (broken / "geno.toml").write_text('entrypoint = "Broken"\n', encoding="utf-8")
    (broken / "Broken.geno").write_text(
        'func main() -> Int\n    return "not an integer"\nend func\n',
        encoding="utf-8",
    )
    requests = [
        (
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "clean-install-smoke", "version": "1"},
            },
        ),
        ("notifications/initialized", {}),
        ("tools/list", {}),
        (
            "tools/call",
            {"name": "geno_check", "arguments": {"path": "broken/Broken.geno"}},
        ),
        ("tools/call", {"name": "geno_test", "arguments": {"path": "."}}),
        ("resources/read", {"uri": "geno://stdlib/Math"}),
    ]
    messages = [
        {"jsonrpc": "2.0", "method": method, "params": params}
        | ({} if method.startswith("notifications/") else {"id": index})
        for index, (method, params) in enumerate(requests)
    ]
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env["PYTHONNOUSERSITE"] = "1"
    result = subprocess.run(  # noqa: S603
        [*geno, "mcp", "--root", str(project), "--read-only"],
        cwd=tmp,
        input="".join(json.dumps(message) + "\n" for message in messages),
        env=env,
        text=True,
        capture_output=True,
        timeout=30,
        check=True,
    )
    replies: dict[int, dict[str, Any]] = {}
    for line in result.stdout.splitlines():
        reply = json.loads(line)
        if "id" not in reply:
            continue
        if "error" in reply or reply["result"].get("isError"):
            raise SystemExit(f"installed MCP returned an error: {reply}")
        replies[reply["id"]] = reply["result"]

    if set(replies) != {0, 2, 3, 4, 5}:
        raise SystemExit(f"unexpected MCP reply IDs: {sorted(replies)}")
    if replies[0]["serverInfo"]["name"] != "geno":
        raise SystemExit("installed MCP did not identify itself as Geno")
    tool_names = {tool["name"] for tool in replies[2]["tools"]}
    if not {"geno_check", "geno_test"} <= tool_names:
        raise SystemExit("installed MCP did not expose Geno check and test tools")
    checked = replies[3]["structuredContent"]
    if checked["ok"] or not any(
        item["severity"] == "error" for item in checked["diagnostics"]
    ):
        raise SystemExit("installed MCP missed the deliberately mistyped return")
    tested = replies[4]["structuredContent"]
    if not tested["success"] or tested["total"] < 1:
        raise SystemExit(f"installed MCP starter tests did not pass: {tested}")
    contents = replies[5]["contents"]
    if not contents or not contents[0].get("text", "").strip():
        raise SystemExit("installed MCP did not return the packaged Math module")
    print("Installed MCP smoke passed.")


def main() -> int:
    geno_path = _find_command("geno")
    geno = [geno_path] if geno_path is not None else [sys.executable, "-m", "geno"]
    node = shutil.which("node")
    require_mcp = "--mcp" in sys.argv[1:]

    with tempfile.TemporaryDirectory(prefix="geno-clean-install-") as raw_tmp:
        tmp = Path(raw_tmp)
        hello = tmp / "hello.geno"
        hello.write_text(HELLO_SOURCE, encoding="utf-8")

        app = tmp / "app.geno"
        app.write_text(APP_SOURCE, encoding="utf-8")

        policy_dir = tmp / "target-policy"
        policy_dir.mkdir()
        (policy_dir / "geno.toml").write_text(
            'entrypoint = "Main"\nfiles = ["Main"]\ntargets = ["python-cli"]\n',
            encoding="utf-8",
        )
        (policy_dir / "Main.geno").write_text(
            "func main() -> Int\n    return screen_width()\nend func\n",
            encoding="utf-8",
        )

        run_result = _run([*geno, "run", str(hello)], tmp)
        if "Hello, World!" not in run_result.stdout:
            raise SystemExit(f"unexpected geno run output: {run_result.stdout!r}")

        _run([*geno, "check", str(hello)], tmp)
        _run([*geno, "test", str(hello)], tmp)
        rejected = _run_expect_failure([*geno, "test", str(policy_dir)], tmp)
        if "screen_width" not in rejected.stdout:
            raise SystemExit(
                "installed target policy smoke did not report screen_width"
            )

        py_out = tmp / "hello.py"
        _run([*geno, "compile", str(hello), "-o", str(py_out)], tmp)
        py_result = _run([sys.executable, str(py_out)], tmp)
        if "Hello, World!" not in py_result.stdout:
            raise SystemExit(f"unexpected compiled Python output: {py_result.stdout!r}")

        if node is not None:
            js_out = tmp / "hello.js"
            _run(
                [*geno, "compile", "--target", "js", str(hello), "-o", str(js_out)],
                tmp,
            )
            js_result = _run([node, str(js_out)], tmp)
            if "Hello, World!" not in js_result.stdout:
                raise SystemExit(f"unexpected compiled JS output: {js_result.stdout!r}")

        html_out = tmp / "app.html"
        _run([*geno, "build", str(app), "--single-file", "-o", str(html_out)], tmp)
        html_text = html_out.read_text(encoding="utf-8")
        if "requestAnimationFrame" not in html_text:
            raise SystemExit("built app is missing browser runtime bootstrap")

        if require_mcp:
            if geno_path is None:
                raise SystemExit("geno must be installed as a console script")
            _smoke_mcp(geno, tmp)

    print("Clean install smoke passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
