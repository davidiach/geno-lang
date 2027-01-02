"""Tests for the stdlib Geno MCP server (``geno mcp``)."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from geno import __version__
from geno.__main__ import build_parser
from geno.mcp_server import (
    DEFAULT_PROTOCOL_VERSION,
    JSONRPC_INTERNAL_ERROR,
    JSONRPC_INVALID_PARAMS,
    JSONRPC_INVALID_REQUEST,
    JSONRPC_METHOD_NOT_FOUND,
    JSONRPC_PARSE_ERROR,
    GenoMcpServer,
    McpServerConfig,
)
from geno.workspace_boundary import project_ancestors, project_workspace

VALID_SOURCE = """\
/// Double an integer.
export func double(x: Int) -> Int
    requires x >= 0
    ensures result == x * 2
    example 0 -> 0
    example 4 -> 8
    return x * 2
end func
"""

FIXABLE_SOURCE = """\
func inc(x: Int) -> Int
    example 1 -> 2
    let mut y = x + 1
    return y
end func
"""

UNFORMATTED_SOURCE = """\
func   add(a:Int,b:Int)->Int
example 1,2->3
return a+b
end func
"""

FAILING_TEST_SOURCE = """\
func wrong(x: Int) -> Int
    example 2 -> 5
    return x + 1
end func
"""

PRINTING_TEST_SOURCE = """\
func noisy(x: Int) -> Int with io
    example 1 -> 2
    print("noisy stdout that must not break json-rpc")
    return x + 1
end func
"""


def _call_tool(
    server: GenoMcpServer, name: str, arguments: dict[str, Any], req_id: int = 1
) -> dict[str, Any]:
    response = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
    )
    assert response is not None
    assert "result" in response, response
    result = response["result"]
    assert isinstance(result["content"], list) and len(result["content"]) == 1
    assert result["content"][0]["type"] == "text"
    # Structured content and text payload stay identical.
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
    return result


PING = b'{"jsonrpc":"2.0","id":99,"method":"ping"}'


def _serve_lines(server: GenoMcpServer, *lines: bytes) -> list[Any]:
    """The decoded replies to newline-delimited *lines*."""
    stdout = io.BytesIO()
    server.serve_stdio(io.BytesIO(b"\n".join(lines) + b"\n"), stdout)
    return [json.loads(line) for line in stdout.getvalue().splitlines()]


class TestMcpLifecycleAndProtocol:
    def test_initialize_negotiates_supported_version_and_capabilities(
        self, tmp_path: Path
    ) -> None:
        server = GenoMcpServer(McpServerConfig(root=tmp_path))

        resp = server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2024-11-05"},
            }
        )
        assert resp is not None
        assert resp["result"]["protocolVersion"] == "2024-11-05"
        assert resp["result"]["serverInfo"] == {"name": "geno", "version": __version__}
        assert "tools" in resp["result"]["capabilities"]
        assert "resources" in resp["result"]["capabilities"]
        assert "geno_check" in resp["result"]["instructions"]

        fallback = server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "initialize",
                "params": {"protocolVersion": "1999-01-01"},
            }
        )
        assert fallback is not None
        assert fallback["result"]["protocolVersion"] == DEFAULT_PROTOCOL_VERSION

    def test_notifications_return_no_response_and_ping_succeeds(
        self, tmp_path: Path
    ) -> None:
        server = GenoMcpServer(McpServerConfig(root=tmp_path))

        assert (
            server.handle_message(
                {"jsonrpc": "2.0", "method": "notifications/initialized"}
            )
            is None
        )
        ping = server.handle_message({"jsonrpc": "2.0", "id": "p1", "method": "ping"})
        assert ping == {"jsonrpc": "2.0", "id": "p1", "result": {}}

    def test_tools_list_advertises_all_six_tools(self, tmp_path: Path) -> None:
        server = GenoMcpServer(McpServerConfig(root=tmp_path))
        resp = server.handle_message(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        )
        assert resp is not None
        names = [tool["name"] for tool in resp["result"]["tools"]]
        assert names == [
            "geno_check",
            "geno_fix",
            "geno_test",
            "geno_fmt",
            "geno_constrain",
            "geno_doc",
        ]
        for tool in resp["result"]["tools"]:
            assert tool["inputSchema"]["type"] == "object"
            assert "annotations" in tool

    def test_protocol_errors_return_jsonrpc_error_objects(self, tmp_path: Path) -> None:
        server = GenoMcpServer(McpServerConfig(root=tmp_path))

        bad_req = server.handle_message(["not", "an", "object"])
        assert bad_req is not None
        assert bad_req["error"]["code"] == JSONRPC_INVALID_REQUEST

        bad_ver = server.handle_message({"jsonrpc": "1.0", "id": 1, "method": "ping"})
        assert bad_ver is not None
        assert bad_ver["error"]["code"] == JSONRPC_INVALID_REQUEST

        bad_method_type = server.handle_message(
            {"jsonrpc": "2.0", "id": 2, "method": 42}
        )
        assert bad_method_type is not None
        assert bad_method_type["error"]["code"] == JSONRPC_INVALID_REQUEST

        bad_params = server.handle_message(
            {"jsonrpc": "2.0", "id": 3, "method": "ping", "params": [1, 2]}
        )
        assert bad_params is not None
        assert bad_params["error"]["code"] == JSONRPC_INVALID_PARAMS

        unknown_method = server.handle_message(
            {"jsonrpc": "2.0", "id": 4, "method": "unknown/method"}
        )
        assert unknown_method is not None
        assert unknown_method["error"]["code"] == JSONRPC_METHOD_NOT_FOUND

        unknown_tool = server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "no_such_tool", "arguments": {}},
            }
        )
        assert unknown_tool is not None
        assert unknown_tool["error"]["code"] == JSONRPC_INVALID_PARAMS

        bad_tool_args = server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {"name": "geno_check", "arguments": "bad"},
            }
        )
        assert bad_tool_args is not None
        assert bad_tool_args["error"]["code"] == JSONRPC_INVALID_PARAMS

    def test_config_rejects_non_positive_max_message_bytes(
        self, tmp_path: Path
    ) -> None:
        with pytest.raises(ValueError, match="max_message_bytes"):
            McpServerConfig(root=tmp_path, max_message_bytes=0)


class TestCheckAndFixTools:
    def test_check_inline_valid_and_type_error(self, tmp_path: Path) -> None:
        server = GenoMcpServer(McpServerConfig(root=tmp_path))

        ok = _call_tool(server, "geno_check", {"source": VALID_SOURCE})
        assert ok["isError"] is False
        assert ok["structuredContent"]["ok"] is True
        assert ok["structuredContent"]["diagnostics"] == []

        bad_source = (
            'func f() -> Int\n    example () -> 1\n    return "nope"\nend func\n'
        )
        bad = _call_tool(server, "geno_check", {"source": bad_source})
        assert bad["isError"] is False
        assert bad["structuredContent"]["ok"] is False
        assert bad["structuredContent"]["diagnostics"][0]["code"] == "E300"

    def test_check_target_validation_and_workspace_path(self, tmp_path: Path) -> None:
        server = GenoMcpServer(McpServerConfig(root=tmp_path))
        app = tmp_path / "App.geno"
        app.write_text(
            "func load() -> Result[String, String] with fs\n"
            "    @untested\n"
            '    return fs_read_text("x.txt")\n'
            "end func\n",
            encoding="utf-8",
        )
        # fs_read_text is disallowed on the browser target.
        res = _call_tool(
            server,
            "geno_check",
            {"path": "App.geno", "target": "browser"},
        )
        assert res["isError"] is False
        assert res["structuredContent"]["ok"] is False
        assert res["structuredContent"]["path"] == "App.geno"
        assert res["structuredContent"]["diagnostics"]

    def test_check_requires_exactly_one_of_source_or_path(self, tmp_path: Path) -> None:
        server = GenoMcpServer(McpServerConfig(root=tmp_path))
        missing = _call_tool(server, "geno_check", {})
        assert missing["isError"] is True
        both = _call_tool(
            server, "geno_check", {"source": VALID_SOURCE, "path": "Main.geno"}
        )
        assert both["isError"] is True

    def test_fix_inline_applies_compiler_fixes(self, tmp_path: Path) -> None:
        server = GenoMcpServer(McpServerConfig(root=tmp_path))
        res = _call_tool(server, "geno_fix", {"source": FIXABLE_SOURCE})
        assert res["isError"] is False
        body = res["structuredContent"]
        assert body["ok"] is True
        assert body["applied"] >= 1
        assert body["changed"] is True
        assert body["wrote"] is False
        assert "var y = x + 1" in body["source"]

    def test_fix_does_not_stop_after_ten_rounds(self, tmp_path: Path) -> None:
        # The lexer reports one `&&` a round.
        lines = "    print(1 < 2 && 2 < 3)\n" * 25
        source = f"func main() -> Unit\n{lines}end func\n"
        (tmp_path / "Main.geno").write_text(source, encoding="utf-8")
        server = GenoMcpServer(McpServerConfig(root=tmp_path))
        for args in ({"source": source}, {"path": "Main.geno"}):
            body = _call_tool(server, "geno_fix", args)["structuredContent"]
            assert (body["ok"], body["applied"]) == (True, 25)
        limited = _call_tool(server, "geno_fix", {"source": source, "max_rounds": 2})
        assert limited["structuredContent"]["applied"] == 2

    def test_fix_file_preview_write_and_read_only_protection(
        self, tmp_path: Path
    ) -> None:
        target_file = tmp_path / "FixMe.geno"
        target_file.write_text(FIXABLE_SOURCE, encoding="utf-8")

        server = GenoMcpServer(McpServerConfig(root=tmp_path))
        preview = _call_tool(server, "geno_fix", {"path": "FixMe.geno"})
        assert preview["isError"] is False
        assert preview["structuredContent"]["changed"] is True
        assert preview["structuredContent"]["wrote"] is False
        assert target_file.read_text(encoding="utf-8") == FIXABLE_SOURCE

        ro_server = GenoMcpServer(McpServerConfig(root=tmp_path, read_only=True))
        denied = _call_tool(
            ro_server, "geno_fix", {"path": "FixMe.geno", "write": True}
        )
        assert denied["isError"] is True
        assert "read-only" in denied["structuredContent"]["error"]
        assert target_file.read_text(encoding="utf-8") == FIXABLE_SOURCE

        written = _call_tool(server, "geno_fix", {"path": "FixMe.geno", "write": True})
        assert written["isError"] is False
        assert written["structuredContent"]["wrote"] is True
        assert "var y = x + 1" in target_file.read_text(encoding="utf-8")

    def test_fix_file_keeps_imports_across_a_syntax_error(self, tmp_path: Path) -> None:
        # `splits` is one letter from the builtin `split`: without the import,
        # the checker suggests the rename.
        (tmp_path / "Util.geno").write_text(
            'export func splits(s: String) -> String\n    example "a" -> "a!"\n'
            '    return s + "!"\nend func\n',
            encoding="utf-8",
        )
        main = tmp_path / "Main.geno"
        broken = (
            "import Util (splits)\n\nfunc main() -> Unit\n    let a = 1;\n"
            '    print(splits("x"))\nend func\n'
        )
        main.write_text(broken, encoding="utf-8")
        server = GenoMcpServer(McpServerConfig(root=tmp_path))

        res = _call_tool(server, "geno_fix", {"path": "Main.geno", "write": True})
        body = res["structuredContent"]
        assert (body["ok"], body["applied"]) == (True, 1), body
        assert main.read_text(encoding="utf-8") == broken.replace(";", "")

        # An import that cannot resolve is reported, not worked around.
        missing = broken.replace("import Util", "import Missing")
        main.write_text(missing, encoding="utf-8")
        body = _call_tool(server, "geno_fix", {"path": "Main.geno"})[
            "structuredContent"
        ]
        assert body["source"] == missing.replace(";", "")
        assert [d["code"] for d in body["diagnostics"]] == ["E204"]

    @pytest.mark.parametrize("tool", ["geno_check", "geno_fix"])
    def test_modules_are_added_to_the_files_around_path(
        self, tmp_path: Path, tool: str
    ) -> None:
        exported = "export func {name}(x: Int) -> Int\n    example 1 -> 1\n    return {body}\nend func\n"
        util = exported.format(name="u", body="x")
        (tmp_path / "Util.geno").write_text(util, encoding="utf-8")
        (tmp_path / "Deep.geno").write_text(
            exported.format(name="d", body="x"), encoding="utf-8"
        )
        (tmp_path / "Main.geno").write_text(
            "import Util\nimport Extra\n\nfunc main() -> Unit\n"
            "    print(Util.u(Extra.e(1)))\nend func\n",
            encoding="utf-8",
        )
        server = GenoMcpServer(McpServerConfig(root=tmp_path))

        # Extra exists only in the request, and imports a file on disk.
        extra = "import Deep\n\n" + exported.format(name="e", body="Deep.d(x)")
        result = _call_tool(
            server, tool, {"path": "Main.geno", "modules": {"Extra": extra}}
        )["structuredContent"]
        assert result["ok"] is True, result["diagnostics"]

        result = _call_tool(
            server,
            tool,
            {"path": "Main.geno", "modules": {"Extra": extra + "func"}},
        )["structuredContent"]
        assert result["ok"] is False
        assert {d["location"]["filename"] for d in result["diagnostics"]} == {
            "<module:Extra>"
        }

        # A supplied module replaces the file of the same name.
        result = _call_tool(
            server,
            tool,
            {
                "path": "Main.geno",
                "modules": {"Extra": extra, "Util": util.replace("func u", "func v")},
            },
        )["structuredContent"]
        assert result["ok"] is False


class TestTestFmtConstrainAndDocTools:
    def test_test_inline_pass_fail_and_properties(self, tmp_path: Path) -> None:
        server = GenoMcpServer(McpServerConfig(root=tmp_path))

        passed = _call_tool(server, "geno_test", {"source": VALID_SOURCE})
        assert passed["isError"] is False
        assert passed["structuredContent"]["success"] is True
        assert passed["structuredContent"]["passed"] == 2

        failed = _call_tool(server, "geno_test", {"source": FAILING_TEST_SOURCE})
        assert failed["isError"] is False
        assert failed["structuredContent"]["success"] is False
        assert failed["structuredContent"]["failed"] == 1

        props = _call_tool(
            server,
            "geno_test",
            {"source": VALID_SOURCE, "properties": True, "trials": 10, "seed": 7},
        )
        assert props["isError"] is False
        assert props["structuredContent"]["success"] is True
        assert props["structuredContent"]["properties"]["seed"] == 7

    def test_test_compiled_python_backend_and_argument_guards(
        self, tmp_path: Path
    ) -> None:
        server = GenoMcpServer(McpServerConfig(root=tmp_path))

        py_res = _call_tool(
            server, "geno_test", {"source": VALID_SOURCE, "backend": "python"}
        )
        assert py_res["isError"] is False
        assert py_res["structuredContent"]["success"] is True
        assert py_res["structuredContent"]["backend"] == "python"

        bad_combo = _call_tool(
            server,
            "geno_test",
            {"source": VALID_SOURCE, "backend": "python", "properties": True},
        )
        assert bad_combo["isError"] is True

        orphan_trials = _call_tool(
            server, "geno_test", {"source": VALID_SOURCE, "trials": 5}
        )
        assert orphan_trials["isError"] is True

        bad_timeout = _call_tool(
            server, "geno_test", {"source": VALID_SOURCE, "timeout": 120}
        )
        assert bad_timeout["isError"] is True

    def test_test_workspace_project_with_geno_toml(self, tmp_path: Path) -> None:
        (tmp_path / "geno.toml").write_text(
            '[project]\nname = "demo"\nversion = "0.1.0"\nentrypoint = "Main"\n',
            encoding="utf-8",
        )
        (tmp_path / "Helper.geno").write_text(VALID_SOURCE, encoding="utf-8")
        (tmp_path / "Main.geno").write_text(
            "import Helper\n\n"
            "func quad(x: Int) -> Int\n"
            "    example 3 -> 12\n"
            "    return Helper.double(Helper.double(x))\n"
            "end func\n",
            encoding="utf-8",
        )
        server = GenoMcpServer(McpServerConfig(root=tmp_path))
        res = _call_tool(server, "geno_test", {"path": "."})
        assert res["isError"] is False
        assert res["structuredContent"]["success"] is True
        assert res["structuredContent"]["passed"] >= 3

    def test_fmt_inline_and_workspace_files(self, tmp_path: Path) -> None:
        server = GenoMcpServer(McpServerConfig(root=tmp_path))

        inline = _call_tool(server, "geno_fmt", {"source": UNFORMATTED_SOURCE})
        assert inline["isError"] is False
        assert inline["structuredContent"]["changed"] is True
        assert (
            "func add(a: Int, b: Int) -> Int"
            in inline["structuredContent"]["formatted"]
        )
        assert "--- Main.geno" in inline["structuredContent"]["diff"]

        check_fail = _call_tool(
            server, "geno_fmt", {"source": UNFORMATTED_SOURCE, "check": True}
        )
        assert check_fail["isError"] is False
        assert check_fail["structuredContent"]["ok"] is False

        f = tmp_path / "Messy.geno"
        f.write_text(UNFORMATTED_SOURCE, encoding="utf-8")
        ro_server = GenoMcpServer(McpServerConfig(root=tmp_path, read_only=True))
        denied = _call_tool(
            ro_server, "geno_fmt", {"path": "Messy.geno", "write": True}
        )
        assert denied["isError"] is True

        wrote = _call_tool(server, "geno_fmt", {"path": "Messy.geno", "write": True})
        assert wrote["isError"] is False
        assert wrote["structuredContent"]["wrote"] is True
        assert "func add(a: Int, b: Int) -> Int" in f.read_text(encoding="utf-8")

    def test_constrain_returns_next_tokens_and_open_blocks(
        self, tmp_path: Path
    ) -> None:
        server = GenoMcpServer(McpServerConfig(root=tmp_path))

        res = _call_tool(
            server,
            "geno_constrain",
            {"prefix": "func f(x: Int) -> Int\n    if x > 0 then\n"},
        )
        assert res["isError"] is False
        body = res["structuredContent"]
        assert body["valid"] is True
        assert body["unclosed_blocks"] == ["if", "func"]
        assert "allowed_next" in body

    def test_doc_supports_json_markdown_and_html(self, tmp_path: Path) -> None:
        rich_source = """\
/// A 2D shape.
export type Shape
    = Circle(radius: Float)
    | Point

/// Alias for an identifier.
export type UserId = Int

/// Printable items.
trait Printable
    func label(self: Self) -> String
end trait

impl Printable for Shape
    func label(self: Shape) -> String
        example Point -> "point"
        match self with
            | Circle(_) -> return "circle"
            | Point -> return "point"
        end match
    end func
end impl

/// Double an integer.
export func double(x: Int) -> Int
    requires x >= 0
    ensures result == x * 2
    example 0 -> 0
    example 4 -> 8
    return x * 2
end func
"""
        server = GenoMcpServer(McpServerConfig(root=tmp_path))

        as_json = _call_tool(
            server, "geno_doc", {"source": rich_source, "filename": "MathUtil.geno"}
        )
        assert as_json["isError"] is False
        mod = as_json["structuredContent"]["modules"][0]
        assert mod["name"] == "MathUtil"
        assert mod["types"][0]["name"] == "Shape"
        assert mod["type_aliases"][0]["name"] == "UserId"
        assert mod["traits"][0]["name"] == "Printable"
        assert mod["impls"][0]["trait"] == "Printable"
        assert mod["functions"][0]["name"] == "double"
        assert mod["functions"][0]["doc"] == "Double an integer."
        assert mod["functions"][0]["requires"] == ["x >= 0"]

        as_md = _call_tool(
            server,
            "geno_doc",
            {"source": rich_source, "format": "markdown", "title": "API"},
        )
        assert as_md["isError"] is False
        md = as_md["structuredContent"]["markdown"]
        assert "# API" in md
        assert "export func double" in md
        assert "trait Printable" in md
        assert "type UserId = Int" in md

        as_html = _call_tool(
            server, "geno_doc", {"source": rich_source, "format": "html"}
        )
        assert as_html["isError"] is False
        assert "<html" in as_html["structuredContent"]["html"]

        doc_file = tmp_path / "Rich.geno"
        doc_file.write_text(rich_source, encoding="utf-8")
        from_path = _call_tool(server, "geno_doc", {"path": "Rich.geno"})
        assert from_path["isError"] is False
        assert from_path["structuredContent"]["module_count"] == 1
        assert from_path["structuredContent"]["modules"][0]["path"] == "Rich.geno"

    def test_docs_show_bounds_defaults_and_contracts_as_written(
        self, tmp_path: Path
    ) -> None:
        source = (
            "/// Limits.\ntype Limits = Limits(low: Int, high: Int = 2 * 5)\n\n"
            "func clamp[T: Ord](x: T, by: Int = 1 + 1) -> T\n"
            "    requires not (by == 0)\n"
            "    example 1 -> 1\n    return x\nend func\n"
        )
        server = GenoMcpServer(McpServerConfig(root=tmp_path))

        body = _call_tool(server, "geno_doc", {"source": source})["structuredContent"]
        (module,) = body["modules"]
        (func,) = module["functions"]
        assert func["signature"] == "func clamp[T: Ord](x: T, by: Int = 1 + 1) -> T"
        assert func["type_param_bounds"] == {"T": ["Ord"]}
        assert [p["default"] for p in func["params"]] == [None, "1 + 1"]
        assert func["requires"] == ["not (by == 0)"]
        fields = module["types"][0]["variants"][0]["fields"]
        assert [f["default"] for f in fields] == [None, "2 * 5"]

        markdown = _call_tool(
            server, "geno_doc", {"source": source, "format": "markdown"}
        )["structuredContent"]["markdown"]
        assert f"- `{func['signature']}`" in markdown
        assert "- `| Limits(low: Int, high: Int = 2 * 5)`" in markdown
        assert "- `requires not (by == 0)`" in markdown

    @pytest.mark.parametrize("from_file", [False, True])
    def test_docs_distinguish_inferred_and_declared_effects(
        self, tmp_path: Path, from_file: bool
    ) -> None:
        source = (
            VALID_SOURCE
            + PRINTING_TEST_SOURCE
            + """
func bump(counter: Array[Int]) -> Int
    example array_new(1, 0) -> 1
    var alias = counter
    alias[0] = alias[0] + 1
    return alias[0]
end func
"""
        )
        server = GenoMcpServer(McpServerConfig(root=tmp_path, read_only=True))
        if from_file:
            (tmp_path / "Main.geno").write_text(source, encoding="utf-8")
            args = {"path": "Main.geno"}
        else:
            args = {"source": source, "filename": "Counter.geno"}

        def doc(fmt: str) -> dict[str, Any]:
            result = _call_tool(server, "geno_doc", {**args, "format": fmt})
            assert not result["isError"], result
            return result["structuredContent"]

        module = doc("json")["modules"][0]
        assert module["name"] == ("Main" if from_file else "Counter")
        pure, noisy, bump = module["functions"]
        assert pure["inferred_effects"] == []
        assert noisy["effects"] == ["io"]
        assert noisy["inferred_effects"] is None
        assert bump["effects"] == []
        assert bump["inferred_effects"] == ["mutation"]
        assert "with mutation" not in bump["signature"]
        markdown = doc("markdown")["markdown"]
        assert "Inferred pure" in markdown
        assert "Inferred `with mutation`" in markdown
        html = doc("html")["html"]
        assert "Inferred <code>with mutation</code>" in html
        assert str(tmp_path) not in html

    def test_doc_preserves_signatures_when_inference_fails(
        self, tmp_path: Path
    ) -> None:
        server = GenoMcpServer(McpServerConfig(root=tmp_path))
        result = _call_tool(
            server,
            "geno_doc",
            {
                "source": VALID_SOURCE.replace("return x * 2", 'return "wrong"'),
            },
        )
        assert not result["isError"]
        func = result["structuredContent"]["modules"][0]["functions"][0]
        assert func["name"] == "double"
        assert func["inferred_effects"] is None


class TestSecurityAndResources:
    @pytest.mark.parametrize("write", [False, True])
    def test_directory_format_validates_all_files_before_editing(
        self, tmp_path: Path, write: bool
    ) -> None:
        root = tmp_path / "workspace"
        root.mkdir()
        local = root / "A.geno"
        outside = tmp_path / "Other.geno"
        for path in (local, outside):
            path.write_text(UNFORMATTED_SOURCE, encoding="utf-8")
        (root / "Z.geno").symlink_to(outside)
        server = GenoMcpServer(McpServerConfig(root=root))
        result = _call_tool(server, "geno_fmt", {"path": ".", "write": write})
        assert result["isError"]
        assert "escapes workspace" in result["structuredContent"]["error"]
        assert "formatted" not in result["structuredContent"]
        for path in (local, outside):
            assert path.read_text(encoding="utf-8") == UNFORMATTED_SOURCE

    @pytest.mark.parametrize("newline", ["\n", "\r\n"])
    @pytest.mark.parametrize("ending", ["", "\n"])
    def test_format_diff_applies(
        self, tmp_path: Path, newline: str, ending: str
    ) -> None:
        text = UNFORMATTED_SOURCE.rstrip("\n") + f" // page\x0cbreak{ending}"
        original = text.replace("\n", newline).encode()
        path = tmp_path / "Messy.geno"
        server = GenoMcpServer(McpServerConfig(root=tmp_path))

        def applied(patch: str) -> bytes:
            path.write_bytes(original)
            subprocess.run(
                [
                    *["git", "-c", "core.autocrlf=false"],
                    *["apply", "-p0", "--whitespace=nowarn", "-"],
                ],
                input=patch.encode(),
                check=True,
                cwd=tmp_path,
                timeout=30,
            )
            return path.read_bytes()

        path.write_bytes(original)
        preview = _call_tool(server, "geno_fmt", {"path": "Messy.geno"})
        wrote = _call_tool(server, "geno_fmt", {"path": "Messy.geno", "write": True})
        written = path.read_bytes()
        assert written != original
        for result in (preview, wrote):
            [entry] = result["structuredContent"]["files"]
            assert applied(entry["diff"]) == written

        inline = _call_tool(server, "geno_fmt", {"source": original.decode()})
        patch = inline["structuredContent"]["diff"].replace("Main.geno", "Messy.geno")
        formatted = inline["structuredContent"]["formatted"]
        assert applied(patch) == formatted.encode()

    def test_directory_format_leaves_installed_packages(self, tmp_path: Path) -> None:
        own = tmp_path / "Own.geno"
        installed = tmp_path / "geno_modules" / "kit" / "Kit.geno"
        installed.parent.mkdir(parents=True)
        for path in (own, installed):
            path.write_text(UNFORMATTED_SOURCE, encoding="utf-8")
        server = GenoMcpServer(McpServerConfig(root=tmp_path))
        result = _call_tool(server, "geno_fmt", {"path": ".", "write": True})
        files = result["structuredContent"]["files"]
        assert [entry["path"] for entry in files] == ["Own.geno"]
        assert installed.read_text(encoding="utf-8") == UNFORMATTED_SOURCE

    def test_doc_ignores_manifest_above_workspace(self, tmp_path: Path) -> None:
        (tmp_path / "geno.toml").write_text(
            '[project]\nname = "outer"\nversion = "0.1.0"\nentrypoint = "Outside"\n',
            encoding="utf-8",
        )
        (tmp_path / "Outside.geno").write_text(PRINTING_TEST_SOURCE, encoding="utf-8")
        root = tmp_path / "workspace"
        root.mkdir()
        (root / "Main.geno").write_text(VALID_SOURCE, encoding="utf-8")
        server = GenoMcpServer(McpServerConfig(root=root, read_only=True))
        result = _call_tool(server, "geno_doc", {"path": "."})
        assert not result["isError"]
        assert [m["path"] for m in result["structuredContent"]["modules"]] == [
            "Main.geno"
        ]

    def test_path_confinement_blocks_traversal_external_and_symlinks(
        self, tmp_path: Path
    ) -> None:
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        outside = tmp_path / "secret.geno"
        outside.write_text(VALID_SOURCE, encoding="utf-8")

        link = workspace / "escape.geno"
        link.symlink_to(outside)

        server = GenoMcpServer(McpServerConfig(root=workspace))

        for bad_path in ("../secret.geno", str(outside), "escape.geno", "a\x00b.geno"):
            res = _call_tool(server, "geno_check", {"path": bad_path})
            assert res["isError"] is True, bad_path

    def test_resources_list_and_read_shipped_targets_and_stdlib(
        self, tmp_path: Path
    ) -> None:
        server = GenoMcpServer(McpServerConfig(root=tmp_path))

        listed = server.handle_message(
            {"jsonrpc": "2.0", "id": 1, "method": "resources/list"}
        )
        assert listed is not None
        uris = {item["uri"] for item in listed["result"]["resources"]}
        assert "geno://targets" in uris
        assert "geno://stdlib" in uris
        assert "geno://stdlib/Math" in uris

        targets = server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "resources/read",
                "params": {"uri": "geno://targets"},
            }
        )
        assert targets is not None
        assert "python-cli" in targets["result"]["contents"][0]["text"]

        stdlib = server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "resources/read",
                "params": {"uri": "geno://stdlib"},
            }
        )
        assert stdlib is not None
        parsed_stdlib = json.loads(stdlib["result"]["contents"][0]["text"])
        assert any(mod["name"] == "Math" for mod in parsed_stdlib["modules"])

        math_src = server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "resources/read",
                "params": {"uri": "geno://stdlib/Math"},
            }
        )
        assert math_src is not None
        assert "func abs" in math_src["result"]["contents"][0]["text"]

        traversal = server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "resources/read",
                "params": {"uri": "geno://stdlib/../../pyproject.toml"},
            }
        )
        assert traversal is not None
        assert traversal["error"]["code"] == JSONRPC_INVALID_PARAMS


class TestStdioTransportAndCli:
    def test_newline_delimited_stdio_isolates_stdout_and_handles_parse_error(
        self, tmp_path: Path
    ) -> None:
        server = GenoMcpServer(McpServerConfig(root=tmp_path))
        requests = [
            json.dumps(
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
            ),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            "{not-valid-json",
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "geno_test",
                        "arguments": {"source": PRINTING_TEST_SOURCE},
                    },
                }
            ),
        ]
        stdin = io.BytesIO(("\n".join(requests) + "\n").encode("utf-8"))
        stdout = io.BytesIO()

        server.serve_stdio(stdin, stdout)

        lines = [
            line for line in stdout.getvalue().decode("utf-8").splitlines() if line
        ]
        assert len(lines) == 3
        first, parse_err, test_resp = (json.loads(line) for line in lines)
        assert first["id"] == 1
        assert parse_err["error"]["code"] == JSONRPC_PARSE_ERROR
        assert test_resp["id"] == 2
        assert test_resp["result"]["structuredContent"]["success"] is True

    @pytest.mark.parametrize(
        "line, reply_id, code",
        [
            (
                b'{"jsonrpc":"2.0","id":1,"method":"ping","params":%s}' % (b"9" * 5000),
                None,
                JSONRPC_PARSE_ERROR,
            ),
            (
                b'{"jsonrpc":"2.0","id":1,"method":"ping","params":%s1%s}'
                % (b"[" * 200_000, b"]" * 200_000),
                None,
                JSONRPC_PARSE_ERROR,
            ),
            (b'{"jsonrpc":"2.0","id":NaN,"method":"ping"}', None, JSONRPC_PARSE_ERROR),
            (b"garbage", None, JSONRPC_PARSE_ERROR),
            (b"garbage: with a colon", None, JSONRPC_PARSE_ERROR),
            (b'"text"', None, JSONRPC_INVALID_REQUEST),
            (b"[]", None, JSONRPC_INVALID_REQUEST),
            (
                b'{"jsonrpc":"2.0","id":1e999,"method":"ping"}',
                None,
                JSONRPC_INVALID_REQUEST,
            ),
            (
                b'{"jsonrpc":"1.0","id":1e999,"method":"ping"}',
                None,
                JSONRPC_INVALID_REQUEST,
            ),
            (
                b'{"jsonrpc":"2.0","id":[1],"method":"ping"}',
                None,
                JSONRPC_INVALID_REQUEST,
            ),
            (
                b'{"jsonrpc":"2.0","id":1,"method":"resources/list"}',
                1,
                JSONRPC_INTERNAL_ERROR,
            ),
        ],
        ids=lambda value: repr(value)[:48],
    )
    def test_a_bad_message_gets_an_error_and_the_next_one_a_reply(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        line: bytes,
        reply_id: int | None,
        code: int,
    ) -> None:
        server = GenoMcpServer(McpServerConfig(root=tmp_path))
        # Stands for any failure no handler expects.
        monkeypatch.setattr(server, "_list_resources", lambda: 1 / 0)

        error, ping = _serve_lines(server, line, PING)

        assert (error["id"], error["error"]["code"]) == (reply_id, code)
        assert ping == {"jsonrpc": "2.0", "id": 99, "result": {}}

    def test_a_number_above_the_float_range_is_a_tool_error(
        self, tmp_path: Path
    ) -> None:
        server = GenoMcpServer(McpServerConfig(root=tmp_path))
        res = _call_tool(
            server, "geno_test", {"source": VALID_SOURCE, "timeout": 10**400}
        )
        assert res["isError"] is True
        assert "finite number" in res["structuredContent"]["error"]

    def test_batches_are_answered_and_responses_ignored(self, tmp_path: Path) -> None:
        server = GenoMcpServer(McpServerConfig(root=tmp_path))
        notification = b'{"jsonrpc":"2.0","method":"notifications/initialized"}'
        response = b'{"jsonrpc":"2.0","id":5,"result":{}}'

        replies = _serve_lines(
            server,
            b"[" + b",".join([PING, notification, response, b"1", PING]) + b"]",
            b"[" + notification + b"]",
            response,
            b'{"jsonrpc":"2.0","id":5,"error":{"code":1,"message":"no"}}',
            PING,
        )

        ping = {"jsonrpc": "2.0", "id": 99, "result": {}}
        assert replies[1:] == [ping]
        batch = replies[0]
        assert [reply.get("result") for reply in batch] == [{}, None, {}]
        assert batch[1]["error"]["code"] == JSONRPC_INVALID_REQUEST

    def test_content_length_framing_round_trip(self, tmp_path: Path) -> None:
        server = GenoMcpServer(McpServerConfig(root=tmp_path))
        payload = json.dumps({"jsonrpc": "2.0", "id": 9, "method": "ping"}).encode(
            "utf-8"
        )
        framed = f"Content-Length: {len(payload)}\r\n\r\n".encode("ascii") + payload
        stdin = io.BytesIO(framed)
        stdout = io.BytesIO()

        server.serve_stdio(stdin, stdout)

        raw_out = stdout.getvalue()
        header, body = raw_out.split(b"\r\n\r\n", 1)
        assert header.startswith(b"Content-Length: ")
        assert json.loads(body.decode("utf-8")) == {
            "jsonrpc": "2.0",
            "id": 9,
            "result": {},
        }

    def test_oversized_message_returns_parse_error_and_stops(
        self, tmp_path: Path
    ) -> None:
        server = GenoMcpServer(McpServerConfig(root=tmp_path, max_message_bytes=32))
        stdin = io.BytesIO(b"{" + b"x" * 100 + b"}\n")
        stdout = io.BytesIO()

        server.serve_stdio(stdin, stdout)

        reply = json.loads(stdout.getvalue().decode("utf-8").strip())
        assert reply["error"]["code"] == JSONRPC_PARSE_ERROR

    def test_cli_parser_and_subprocess_end_to_end(self, tmp_path: Path) -> None:
        parser = build_parser()
        args = parser.parse_args(["mcp", "--root", str(tmp_path), "--read-only"])
        assert args.command == "mcp"
        assert args.root == str(tmp_path)
        assert args.read_only is True

        sample = tmp_path / "Sample.geno"
        sample.write_text(VALID_SOURCE, encoding="utf-8")

        messages = (
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"protocolVersion": "2025-06-18"},
                }
            )
            + "\n"
            + json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "geno_check",
                        "arguments": {"path": "Sample.geno"},
                    },
                }
            )
            + "\n"
        )
        repo_root = Path(__file__).resolve().parents[2]
        env = {**os.environ, "PYTHONPATH": str(repo_root)}
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "geno",
                "mcp",
                "--root",
                str(tmp_path),
                "--read-only",
            ],
            input=messages,
            capture_output=True,
            text=True,
            env=env,
            timeout=15,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        replies = [json.loads(line) for line in proc.stdout.splitlines() if line]
        assert len(replies) == 2
        assert replies[0]["result"]["serverInfo"]["name"] == "geno"
        assert replies[1]["result"]["structuredContent"]["ok"] is True

    def test_cli_rejects_missing_root_directory(self, tmp_path: Path) -> None:
        missing = tmp_path / "does-not-exist"
        repo_root = Path(__file__).resolve().parents[2]
        env = {**os.environ, "PYTHONPATH": str(repo_root)}
        proc = subprocess.run(
            [sys.executable, "-m", "geno", "mcp", "--root", str(missing)],
            input="",
            capture_output=True,
            text=True,
            env=env,
            timeout=15,
            check=False,
        )
        assert proc.returncode == 1
        assert "does not exist" in proc.stderr


def test_project_search_scopes_are_inclusive_and_restore_on_exit(
    tmp_path: Path,
) -> None:
    root = tmp_path.resolve()
    project_dir = root / "example"
    package_dir = project_dir / "nested"
    assert list(project_ancestors(package_dir))[:3] == [package_dir, project_dir, root]
    with project_workspace(root):
        assert list(project_ancestors(package_dir)) == [package_dir, project_dir, root]
        with project_workspace(project_dir):
            assert list(project_ancestors(package_dir)) == [package_dir, project_dir]
        assert list(project_ancestors(package_dir))[-1] == root
    assert list(project_ancestors(package_dir))[-1] == Path(root.anchor)
