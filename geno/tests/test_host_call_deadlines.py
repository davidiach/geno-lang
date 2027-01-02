"""The deadline ends HTTP requests and file access where no worker process does.

That is `geno run --unsafe`, and `geno test`, `geno watch --test` and `geno repl`
with `--cap`.
"""

import contextlib
import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Generator
from pathlib import Path

import pytest

from geno._serve import install_fs_callbacks, install_http_callbacks
from geno.host_grant import HostGrant
from geno.interpreter import Interpreter
from geno.parser import parse
from geno.sandbox import SandboxConfig
from geno.sandbox import TimeoutError as SandboxTimeout

LIMIT = 1.0
# Far below the time that the slow servers below need for their answers.
ENDS_WITHIN = 6.0

needs_fifo = pytest.mark.skipif(
    not hasattr(os, "mkfifo"), reason="needs POSIX named pipes"
)


Outcome = tuple[str, BaseException | None, float]


def _run(
    source: str,
    *,
    fs_root: Path | None = None,
    timeout: float = LIMIT,
) -> Outcome:
    """The output of *source*, the error that ended it and its run time."""
    interpreter = Interpreter(
        sandbox_config=SandboxConfig(timeout=timeout),
        capabilities={"print", "http", "fs"},
    )
    install_http_callbacks(interpreter, allow_private_networks=True)
    if fs_root is not None:
        install_fs_callbacks(
            interpreter, roots=[fs_root], allow_absolute_paths=True, allow_write=True
        )
    return _run_in(interpreter, source)


def _run_granted(source: str, *capabilities: str) -> Outcome:
    """As `_run`, with the host access that `geno test --cap` grants."""
    grant = HostGrant.from_options("geno test", {"print", *capabilities}, None)
    interpreter = grant.interpreter(
        SandboxConfig(timeout=LIMIT), grant.host_table("main.geno")
    )
    return _run_in(interpreter, source)


def _run_in(interpreter: Interpreter, source: str) -> Outcome:
    error: BaseException | None = None
    started = time.monotonic()
    try:
        interpreter.run(parse(source))
    except SandboxTimeout as caught:
        error = caught
    return "".join(interpreter.output_buffer), error, time.monotonic() - started


@contextlib.contextmanager
def _server(answer: Callable[[socket.socket], None]) -> Generator[int, None, None]:
    """Serve *answer* for every connection; yields the port."""
    listener = socket.create_server(("127.0.0.1", 0))
    listener.settimeout(0.05)
    stop = threading.Event()

    def _serve(connection: socket.socket) -> None:
        with connection, contextlib.suppress(OSError):
            connection.recv(65536)
            answer(connection)

    def _accept() -> None:
        while not stop.is_set():
            try:
                connection, _ = listener.accept()
            except TimeoutError:
                continue
            threading.Thread(target=_serve, args=(connection,), daemon=True).start()

    thread = threading.Thread(target=_accept, daemon=True)
    thread.start()
    try:
        yield listener.getsockname()[1]
    finally:
        stop.set()
        thread.join()
        listener.close()


def _trickle(start: bytes) -> Callable[[socket.socket], None]:
    def _answer(connection: socket.socket) -> None:
        connection.sendall(start)
        for _ in range(100):
            connection.sendall(b"a")
            time.sleep(0.1)

    return _answer


FETCH = """func main() -> Unit
    match {call} with
        | Ok(_) -> print("ok")
        | Err(e) -> print("error " + e)
    end match
end func
"""
CALLS = {
    "http_fetch": 'http_fetch("{url}")',
    "http_fetch_bytes": 'http_fetch_bytes("{url}")',
    "http_post": 'http_post("{url}", "x")',
    "http_request": 'http_request("GET", "{url}", [], "")',
}


HEAD = b"HTTP/1.1 200 OK\r\nX-Slow: "
BODY = b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n"
CHUNK = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n3e8\r\n"


@pytest.mark.parametrize(
    ("call", "start"),
    [
        pytest.param("http_fetch", HEAD, id="head"),
        pytest.param("http_fetch", CHUNK, id="chunk"),
        *[pytest.param(call, BODY, id=f"body-{call}") for call in CALLS],
    ],
)
def test_a_trickling_server_cannot_outlast_the_run(call: str, start: bytes) -> None:
    with _server(_trickle(start)) as port:
        url = f"http://127.0.0.1:{port}/"
        output, error, elapsed = _run(
            FETCH.replace("{call}", CALLS[call].replace("{url}", url))
        )
    assert output == ""
    assert str(error) == f"Execution timed out after {LIMIT} seconds"
    assert elapsed < ENDS_WITHIN


@pytest.mark.parametrize("call", CALLS)
def test_a_trickling_server_cannot_outlast_a_granted_test(
    call: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GENO_HTTP_ALLOW_PRIVATE", "1")
    with _server(_trickle(BODY)) as port:
        url = f"http://127.0.0.1:{port}/"
        output, error, elapsed = _run_granted(
            FETCH.replace("{call}", CALLS[call].replace("{url}", url)), "http"
        )
    assert output == ""
    assert str(error) == f"Execution timed out after {LIMIT} seconds"
    assert elapsed < ENDS_WITHIN


def test_a_redirect_gets_only_the_time_that_is_left() -> None:
    def _redirect(connection: socket.socket) -> None:
        time.sleep(0.3)
        connection.sendall(
            b"HTTP/1.1 302 Found\r\nLocation: /again\r\nContent-Length: 0\r\n\r\n"
        )

    with _server(_redirect) as port:
        url = f"http://127.0.0.1:{port}/"
        output, error, elapsed = _run(
            FETCH.replace("{call}", CALLS["http_fetch"].replace("{url}", url))
        )
    assert output == ""
    assert isinstance(error, SandboxTimeout)
    assert elapsed < 2.5


def test_a_server_that_does_not_read_cannot_outlast_the_run() -> None:
    def _ignore(_connection: socket.socket) -> None:
        time.sleep(ENDS_WITHIN)

    with _server(_ignore) as port:
        source = FETCH.replace(
            "{call}", f'http_post("http://127.0.0.1:{port}/", body)'
        ).replace(
            "-> Unit\n",
            '-> Unit\n    let body: String = string_repeat("x", 20000000)\n',
        )
        interpreter_limit = 50_000_000
        interpreter = Interpreter(
            sandbox_config=SandboxConfig(
                timeout=LIMIT, max_collection_size=interpreter_limit
            ),
            capabilities={"print", "http"},
        )
        install_http_callbacks(interpreter, allow_private_networks=True)
        started = time.monotonic()
        with pytest.raises(SandboxTimeout):
            interpreter.run(parse(source))
        assert time.monotonic() - started < ENDS_WITHIN


def test_a_slow_answer_that_ends_in_time_is_returned() -> None:
    def _answer(connection: socket.socket) -> None:
        connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\n")
        for byte in b"hello":
            connection.sendall(bytes([byte]))
            time.sleep(0.05)

    with _server(_answer) as port:
        url = f"http://127.0.0.1:{port}/"
        output, error, _ = _run(
            FETCH.replace("{call}", CALLS["http_fetch"].replace("{url}", url)).replace(
                'Ok(_) -> print("ok")', "Ok(text) -> print(text)"
            ),
            timeout=20.0,
        )
    assert (output, error) == ("hello\n", None)


def test_a_connection_failure_is_still_an_error_value() -> None:
    with socket.create_server(("127.0.0.1", 0)) as unused:
        port = unused.getsockname()[1]
    url = f"http://127.0.0.1:{port}/"
    output, error, _ = _run(
        FETCH.replace("{call}", CALLS["http_fetch"].replace("{url}", url)),
        timeout=20.0,
    )
    assert error is None
    assert output.startswith("error ")


FILE_CALLS = {
    "fs_read_text": 'fs_read_text("{path}")',
    "fs_read_bytes": 'fs_read_bytes("{path}")',
    "fs_each_line": 'fs_each_line("{path}", fn(line: String) -> Ok(true))',
    "fs_each_chunk": 'fs_each_chunk("{path}", 8, fn(chunk: Bytes) -> Ok(true))',
    "fs_write_text": 'fs_write_text("{path}", "text")',
    "fs_write_bytes": 'fs_write_bytes("{path}", bytes_from_utf8("text"))',
}


@needs_fifo
@pytest.mark.parametrize("call", FILE_CALLS)
def test_a_fifo_without_another_end_cannot_outlast_the_run(
    call: str, tmp_path: Path
) -> None:
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    output, error, elapsed = _run(
        FETCH.replace("{call}", FILE_CALLS[call].replace("{path}", str(fifo))),
        fs_root=tmp_path,
    )
    # Lets the thread that waits for the other end finish.
    os.close(os.open(fifo, os.O_RDWR | os.O_NONBLOCK))
    assert output == ""
    assert str(error) == f"Execution timed out after {LIMIT} seconds"
    assert elapsed < ENDS_WITHIN


@needs_fifo
@pytest.mark.parametrize("call", FILE_CALLS)
def test_a_fifo_cannot_outlast_a_granted_test(
    call: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    os.mkfifo("fifo")
    output, error, elapsed = _run_granted(
        FETCH.replace("{call}", FILE_CALLS[call].replace("{path}", "fifo")), "fs"
    )
    os.close(os.open("fifo", os.O_RDWR | os.O_NONBLOCK))
    assert output == ""
    assert str(error) == f"Execution timed out after {LIMIT} seconds"
    assert elapsed < ENDS_WITHIN


@needs_fifo
def test_a_fifo_whose_writer_stops_cannot_outlast_the_run(tmp_path: Path) -> None:
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    other_end = os.open(fifo, os.O_RDWR | os.O_NONBLOCK)
    try:
        os.write(other_end, b"some")
        call = FILE_CALLS["fs_read_text"].replace("{path}", str(fifo))
        output, error, elapsed = _run(FETCH.replace("{call}", call), fs_root=tmp_path)
    finally:
        os.close(other_end)
    assert output == ""
    assert isinstance(error, SandboxTimeout)
    assert elapsed < ENDS_WITHIN


@needs_fifo
def test_a_fifo_with_another_end_still_works(tmp_path: Path) -> None:
    source_fifo, target_fifo = tmp_path / "in", tmp_path / "out"
    os.mkfifo(source_fifo)
    os.mkfifo(target_fifo)
    received: list[bytes] = []
    text = "line\n" * 30_000
    writer = threading.Thread(target=lambda: source_fifo.write_text(text), daemon=True)
    reader = threading.Thread(
        target=lambda: received.append(target_fifo.read_bytes()), daemon=True
    )
    writer.start()
    reader.start()
    output, error, _ = _run(
        f"""func main() -> Unit
    match fs_read_text("{source_fifo}") with
        | Ok(text) ->
            match fs_write_text("{target_fifo}", text) with
                | Ok(_) -> print(length(text))
                | Err(e) -> print("error " + e)
            end match
        | Err(e) -> print("error " + e)
    end match
end func
""",
        fs_root=tmp_path,
        timeout=20.0,
    )
    reader.join(5)
    assert (output, error) == (f"{len(text)}\n", None)
    assert received == [text.encode()]


def test_other_files_that_are_not_regular_report_their_own_errors(
    tmp_path: Path,
) -> None:
    (tmp_path / "folder").mkdir()
    call = FILE_CALLS["fs_read_text"].replace("{path}", str(tmp_path / "folder"))
    output, error, _ = _run(
        FETCH.replace("{call}", call.replace("\\", "/")), fs_root=tmp_path
    )
    assert error is None
    assert output.startswith("error [Errno ")


@needs_fifo
def test_geno_run_unsafe_exits_at_its_timeout(tmp_path: Path) -> None:
    os.mkfifo(tmp_path / "fifo")
    program = tmp_path / "main.geno"
    program.write_text(
        FETCH.replace("{call}", 'fs_read_text("fifo")'), encoding="utf-8"
    )
    result = subprocess.run(
        [sys.executable, "-m", "geno", "run", "--unsafe", "--timeout", "1"]
        + ["--cap", "fs,print", str(program)],
        capture_output=True,
        text=True,
        timeout=20,
        cwd=tmp_path,
        check=False,
    )
    assert result.returncode == 1
    assert result.stdout == ""
    assert "Limit Error: Execution timed out after 1.0 seconds" in result.stderr


@needs_fifo
@pytest.mark.parametrize("backend", ["interpreter", "python"])
def test_geno_test_goes_on_after_a_host_call_that_timed_out(
    backend: str, tmp_path: Path
) -> None:
    os.mkfifo(tmp_path / "fifo")
    (tmp_path / "main.geno").write_text(
        """test "waits"
    assert fs_read_text("fifo").is_err()
end test

test "next"
    assert fs_write_text("out.txt", "text").is_ok()
end test
""",
        encoding="utf-8",
    )
    result = subprocess.run(
        [sys.executable, "-m", "geno", "test", "--cap", "fs", "--timeout", "1"]
        + ["--backend", backend, "main.geno"],
        capture_output=True,
        text=True,
        timeout=30,
        cwd=tmp_path,
        check=False,
    )
    assert result.returncode == 1
    assert "waits: " in result.stdout
    assert "Execution timed out after 1.0 seconds" in result.stdout
    assert "1 passed, 1 failed" in result.stdout
