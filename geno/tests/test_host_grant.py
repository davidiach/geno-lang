"""``--cap`` and ``--allow-env`` of ``geno test``, ``watch`` and ``repl``."""

from __future__ import annotations

import json
import shutil
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

import geno.__main__ as cli_main
from geno.host_grant import GrantError, HostGrant

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
BACKENDS = ["interpreter", "python", pytest.param("js", marks=needs_node)]


@pytest.fixture
def geno(capsys, monkeypatch, tmp_path):
    """Run ``geno`` in *tmp_path*; return its status, stdout and stderr."""
    monkeypatch.chdir(tmp_path)

    def run(*args: str) -> tuple[int, str, str]:
        capsys.readouterr()
        try:
            status = cli_main.main(list(args)) or 0
        except SystemExit as exc:
            status = exc.code if isinstance(exc.code, int) else 1
        captured = capsys.readouterr()
        return status, captured.out, captured.err

    return run


def _violations(output: str) -> dict[str, str]:
    """Each failed function or test block with its message."""
    return {
        violation["function"]: violation["message"]
        for file in json.loads(output)["files"]
        for violation in file["violations"]
    }


PROGRAM = """\
func is_zip(s: String) -> Bool with regex
    example "12345" -> true
    example "1234" -> false
    return regex_match("[0-9]{5}", s).is_some()
end func

func who() -> Option[String] with env
    example () -> Some("me")
    return env_get("GENO_TEST_WHO")
end func

func unset() -> String with env
    example () -> "fallback"
    return env_get_or("GENO_TEST_UNSET", "fallback")
end func

test "files"
    assert fs_write_text("out.txt", "hi").is_ok()
    assert fs_read_text("out.txt") == Ok("hi")
end test

test "arguments"
    assert cli_args() == []
end test
"""


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("manifest", [False, True])
def test_every_backend_grants_the_listed_capabilities(
    geno, tmp_path, monkeypatch, backend, manifest
):
    monkeypatch.setenv("GENO_TEST_WHO", "me")
    monkeypatch.delenv("GENO_TEST_UNSET", raising=False)
    (tmp_path / "Main.geno").write_text(PROGRAM)
    if manifest:
        (tmp_path / "geno.toml").write_text('entrypoint = "Main"\n')
    args = ("test", ".", "--backend", backend, "--json")
    status, out, _ = geno(
        *args,
        *("--cap", "regex,env", "--cap", "fs"),
        *("--allow-env", "GENO_TEST_WHO", "--allow-env", "GENO_TEST_UNSET"),
    )
    assert _violations(out) == {}
    assert status == 0
    assert (tmp_path / "out.txt").read_text() == "hi"

    # Without --cap the grant stays as it was.
    status, out, _ = geno(*args)
    assert status == 1
    assert set(_violations(out)) == {"is_zip", "who", "unset", "files", "arguments"}
    assert (
        "Capability denied: 'regex_match' requires the 'regex' capability"
        in _violations(out)["is_zip"]
    )


@pytest.mark.parametrize("backend", BACKENDS)
def test_the_grant_is_exactly_the_list(geno, tmp_path, monkeypatch, backend):
    """`--cap` replaces the defaults, and a variable needs its own name."""
    monkeypatch.setenv("GENO_TEST_WHO", "me")
    (tmp_path / "a.geno").write_text(
        'test "prints"\n    print("x")\nend test\n'
        'test "reads"\n    assert env_get("GENO_TEST_WHO") == Some("me")\nend test\n'
        'test "reads or"\n'
        '    assert env_get_or("GENO_TEST_WHO", "") == "me"\n'
        "end test\n"
        "func panics_example() -> Int with env\n"
        "    example () panics\n"
        '    return length(env_get_or("GENO_TEST_WHO", ""))\n'
        "end func\n"
    )
    _, out, _ = geno(
        *("test", "a.geno", "--json", "--backend", backend),
        *("--cap", "env", "--allow-env", "OTHER"),
    )
    violations = _violations(out)
    assert violations.pop("panics_example").startswith("expected a panic")
    denied = (
        "environment variable 'GENO_TEST_WHO' is not allowed by the host env policy"
    )
    assert violations == {
        "prints": "Runtime Error: Capability denied: 'print' requires the "
        "'print' capability",
        "reads": f"Runtime Error: env_get: {denied}",
        "reads or": f"Runtime Error: env_get_or: {denied}",
    }


@pytest.mark.parametrize("backend", ["interpreter", "python"])
def test_files_stay_in_the_roots_of_geno_run(geno, tmp_path, monkeypatch, backend):
    outside = tmp_path / "outside"
    project = tmp_path / "project"
    outside.mkdir()
    project.mkdir()
    (outside / "secret").write_text("x")
    (project / "data.txt").write_text("y")
    (project / "a.geno").write_text(
        f'test "roots"\n'
        f'    assert fs_read_text("{outside.as_posix()}/secret").is_err()\n'
        f'    assert fs_read_text("{project.as_posix()}/data.txt") == Ok("y")\n'
        "end test\n"
    )
    monkeypatch.chdir(project)
    args = ("test", "a.geno", "--cap", "fs", "--backend", backend)
    assert geno(*args)[0] == 0
    monkeypatch.setenv("GENO_FS_ROOTS", str(outside))
    monkeypatch.setenv("GENO_FS_ALLOW_ABSOLUTE", "1")
    assert geno(*args)[0] == 1
    monkeypatch.setenv("GENO_FS_ROOTS", "")
    status, _, err = geno(*args)
    assert status == 1
    assert err == "Error: GENO_FS_ROOTS must contain at least one filesystem root\n"


@pytest.mark.skipif(sys.platform == "win32", reason="http is not granted there yet")
@pytest.mark.parametrize("backend", BACKENDS)
def test_http_keeps_the_private_network_rule(geno, tmp_path, monkeypatch, backend):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/"
            (tmp_path / "a.geno").write_text(
                f'test "fetch"\n    assert http_fetch("{url}") == Ok("ok")\nend test\n'
            )
            args = ("test", "a.geno", "--cap", "http", "--backend", backend)
            monkeypatch.delenv("GENO_HTTP_ALLOW_PRIVATE", raising=False)
            assert geno(*args)[0] == 1
            monkeypatch.setenv("GENO_HTTP_ALLOW_PRIVATE", "1")
            assert geno(*args)[:1] == (0,)
        finally:
            server.shutdown()


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (
            ["--cap", "process,print"],
            "{command} cannot grant 'process'. For code you trust, use geno run "
            "--unsafe --cap process",
        ),
        (["--allow-env", "HOME"], "--allow-env requires --cap env"),
        (["--cap", "fs", "--allow-env", "X"], "--allow-env requires --cap env"),
    ],
)
@pytest.mark.parametrize(
    "command", ["geno test", "geno test --watch", "geno watch --test", "geno repl"]
)
def test_what_cannot_be_granted_is_refused(geno, tmp_path, command, args, message):
    (tmp_path / "a.geno").write_text('test "x"\n    assert true\nend test\n')
    path = [] if command == "geno repl" else ["a.geno"]
    status, _, err = geno(*command.split()[1:], *path, *args)
    assert status == 1
    named = command.replace(" --watch", "")
    assert err == f"Error: {message.format(command=named)}\n"


def test_json_reports_a_refused_grant(geno, tmp_path):
    (tmp_path / "a.geno").write_text("")
    status, out, err = geno("test", "a.geno", "--json", "--cap", "serve")
    assert (status, err) == (1, "")
    assert json.loads(out)["files"][0]["error"].startswith(
        "Error: geno test cannot grant 'serve'"
    )


def test_unknown_names_are_usage_errors(geno):
    for command in ("test", "watch", "repl"):
        status, _, err = geno(command, "--cap", "nope")
        assert status == 2
        assert "Unknown capability 'nope'" in err
        assert geno(command, "--cap", "env", "--allow-env", "A=B")[0] == 2


@pytest.mark.parametrize("unsafe", [[], ["--unsafe"]])
def test_watch_passes_the_grant_to_geno_run(geno, tmp_path, monkeypatch, unsafe):
    import geno.cli.run as run_module

    calls = []

    def run_file(filename, **kwargs):
        calls.append(kwargs)
        raise KeyboardInterrupt

    monkeypatch.setattr(run_module, "run_file", run_file)
    monkeypatch.setattr(cli_main, "end_by_interrupt", lambda: 130)
    (tmp_path / "a.geno").write_text("func main() -> Unit\n  return ()\nend func\n")
    geno("watch", "a.geno", *unsafe, "--cap", "env,regex", "--allow-env", "HOME")
    assert calls[0]["capabilities"] == {"env", "regex"}
    assert calls[0]["allow_env"] == ["HOME"]
    geno("watch", "a.geno", *unsafe)
    assert (calls[1]["capabilities"], calls[1]["allow_env"]) == (None, None)


def test_watch_mode_of_tests_uses_the_grant(geno, tmp_path, monkeypatch):
    import time

    def stop(_seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr(time, "sleep", stop)
    monkeypatch.setattr(cli_main, "end_by_interrupt", lambda: 130)
    (tmp_path / "a.geno").write_text(PROGRAM)
    for command in (["test", "--watch"], ["watch", "--test"]):
        _, out, _ = geno(
            *command, "a.geno", "--cap", "regex,fs,env", "--allow-env", "GENO_TEST_WHO"
        )
        assert "is_zip" not in out


def _repl_inputs(monkeypatch, *lines: str) -> None:
    remaining = iter(lines)

    def read(_prompt: str) -> str:
        try:
            return next(remaining)
        except StopIteration:
            raise EOFError from None

    monkeypatch.setattr("builtins.input", read)
    monkeypatch.setattr("geno.repl.REPL._setup_readline", lambda self: None)
    monkeypatch.setattr("geno.repl.REPL._save_history", lambda self: None)


def test_the_repl_grant_survives_clear(geno, monkeypatch):
    lines = ('regex_match("a", "a")', 'print("shown")', ":clear", 'fs_exists("x")')
    _repl_inputs(monkeypatch, *lines)
    _, out, _ = geno("repl", "--cap", "regex,fs")
    assert '=> Some(value: "a")' in out
    assert "Capability denied: 'print' requires the 'print' capability" in out
    assert "=> false" in out
    _repl_inputs(monkeypatch, *lines)
    _, out, _ = geno("repl")
    assert "shown" in out
    assert "'regex_match' requires the 'regex' capability" in out


def test_the_default_grant_is_the_one_without_options():
    assert HostGrant.from_options("geno test", None, None) == HostGrant.default()
    assert HostGrant.from_options("geno test", [], None).capabilities == frozenset()
    with pytest.raises(GrantError, match="NUL"):
        HostGrant.from_options("geno test", ["env"], ["A\x00"])


def test_a_compiled_program_gets_host_access_only_when_it_needs_it(tmp_path: Path):
    grant = HostGrant.from_options("geno test", ["regex", "print"], None)
    assert grant.compiled_host_request(tmp_path / "a.geno", None) is None
