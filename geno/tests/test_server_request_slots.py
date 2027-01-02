"""Clients that stall or leave do not keep the hosted server's execution slots."""

from __future__ import annotations

import contextlib
import functools
import json
import os
import socket
import sys
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from geno import server as server_module
from geno.server import _BodyReaders, create_server

SOURCE = 'func main() -> String\n    return "done"\nend func\n'


def _slow_runner(*_args: object, **_kwargs: object) -> None:
    time.sleep(60)


@contextlib.contextmanager
def _server(**overrides: object) -> Iterator[Any]:
    with pytest.MonkeyPatch.context() as patch:
        for name, value in overrides.items():
            patch.setattr(server_module, name, value)
        server = create_server("127.0.0.1", 0, allowed_hosts={"*"})
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=10)


def _connect(server: Any) -> socket.socket:
    return socket.create_connection(server.server_address[:2], timeout=30)


def _request(path: str = "/run", body: bytes | None = None, *, sent: int = -1) -> bytes:
    """A POST request with only the first *sent* bytes of its body."""
    if body is None:
        body = json.dumps(
            {"prefix": "func"} if path == "/constrain" else {"source": SOURCE}
        ).encode()
    head = (
        f"POST {path} HTTP/1.1\r\nHost: localhost\r\n"
        f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n"
    )
    return head.encode() + (body if sent < 0 else body[:sent])


def _answer(connection: socket.socket) -> tuple[int, dict[str, Any]]:
    received = b""
    with connection:
        while chunk := connection.recv(65536):
            received += chunk
    head, _, body = received.partition(b"\r\n\r\n")
    return int(head.split()[1]), json.loads(body)


def _post(server: Any, request: bytes) -> tuple[int, dict[str, Any]]:
    connection = _connect(server)
    connection.sendall(request)
    return _answer(connection)


def _wait_until(condition: Callable[[], bool], seconds: float = 10.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "the condition did not become true in time"
        time.sleep(0.02)


def _outcomes(server: Any) -> dict[str, int]:
    return dict(server.collector._http_post_requests_by_outcome)


@contextlib.contextmanager
def _slow_worker(endpoint: str) -> Iterator[None]:
    """Make the workers of *endpoint* sleep far longer than a test lasts."""
    name, argument = {
        "/run": ("_execute_run_with_wall_timeout", "runner"),
        "/constrain": ("_execute_constrain_with_wall_timeout", "constrain"),
    }[endpoint]
    original = getattr(server_module, name)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            server_module, name, functools.partial(original, **{argument: _slow_runner})
        )
        yield


@pytest.mark.parametrize("path", ["/run", "/constrain"])
def test_stalled_bodies_take_no_execution_slot(path: str) -> None:
    with _server(MAX_CONCURRENT_REQUESTS=2) as server:
        stalled = [_connect(server) for _ in range(4)]
        for connection in stalled:
            connection.sendall(_request(path, sent=1))
        status, answer = _post(server, _request(path))
        for connection in stalled:
            connection.close()
    assert status == 200, answer


@pytest.mark.skipif(os.name == "nt", reason="the replaced request gets no answer")
def test_a_new_request_replaces_the_one_that_has_been_sending_the_longest() -> None:
    with _server(MAX_CONNECTIONS=8) as server:
        stalled = []
        for _ in range(4):
            connection = _connect(server)
            connection.sendall(_request(sent=1))
            stalled.append(connection)
            time.sleep(0.05)
        status, answer = _post(server, _request())
        assert status == 200, answer
        assert _answer(stalled[0]) == (
            503,
            {"error": "Too many requests are still being sent"},
        )
        # The others can still finish.
        full = _request()
        stalled[1].sendall(full[full.index(b"\r\n\r\n") + 5 :])
        status, answer = _answer(stalled[1])
        assert status == 200, answer
        for connection in stalled[2:]:
            connection.close()
        assert _outcomes(server)["concurrency_rejected"] == 1


def test_sending_a_body_has_a_time_limit() -> None:
    with _server(_REQUEST_TIMEOUT_SECONDS=1) as server:
        connection = _connect(server)
        connection.sendall(_request(sent=1))
        started = time.monotonic()
        with connection, contextlib.suppress(ConnectionError):
            while time.monotonic() - started < 10:
                time.sleep(0.2)
                connection.sendall(b" ")
        assert time.monotonic() - started < 5


@pytest.mark.skipif(
    sys.platform != "linux", reason="other systems drop the input that has arrived"
)
def test_a_replaced_request_whose_body_has_arrived_is_still_read() -> None:
    readers = _BodyReaders(1)
    first_client, first = socket.socketpair()
    second_client, second = socket.socketpair()
    with first_client, first, second_client, second:
        first_client.sendall(b"body")
        readers.enter(first)
        readers.enter(second)
        assert first.recv(4) == b"body"
        assert first.recv(4) == b""
        first.sendall(b"answer")
        assert first_client.recv(10) == b"answer"
        assert readers.leave(first) is False
        assert readers.leave(second) is True
        assert readers.leave(second) is False


@pytest.mark.parametrize("path", ["/run", "/constrain"])
def test_the_worker_of_a_departed_client_is_stopped(path: str) -> None:
    with _slow_worker(path), _server(MAX_CONCURRENT_REQUESTS=1) as server:
        connection = _connect(server)
        connection.sendall(_request(path))
        _wait_until(lambda: len(server._workers) == 1)
        (worker,) = server._workers
        assert _post(server, _request(path))[0] == 503
        connection.close()
        _wait_until(lambda: not server._workers)
        assert not worker.is_alive()
        _wait_until(lambda: _outcomes(server).get("client_gone") == 1)
        # The slot is free again.
        connection = _connect(server)
        connection.sendall(_request(path))
        _wait_until(lambda: len(server._workers) == 1)
        connection.close()


def test_a_client_that_closes_its_sending_side_is_told() -> None:
    with _slow_worker("/run"), _server() as server:
        connection = _connect(server)
        connection.sendall(_request())
        connection.shutdown(socket.SHUT_WR)
        assert _answer(connection) == (
            400,
            {"error": "the client closed the connection"},
        )
        assert not server._workers


def test_a_client_that_sends_more_than_its_body_is_still_answered() -> None:
    with _server() as server:
        status, answer = _post(server, _request() + b"\r\n")
    assert status == 200, answer
