"""Tests for http_post and http_request builtins."""

import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import time
from contextlib import contextmanager, suppress
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from typing import Any, NamedTuple, cast

import pytest

from geno.api import RunConfig, run
from geno.compiler import compile_to_python
from geno.diagnostics import ErrorCode
from geno.js_compiler import compile_to_js


@contextmanager
def _redirect_server(location: str, status: int = 302):
    class RedirectHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/target":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"redirect-ok")
                return
            self.send_response(status)
            self.send_header("Location", location)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), RedirectHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/redirect"
    finally:
        server.shutdown()
        server.server_close()


class TestHttpPostInterpreter:
    """Test http_post via the embedding API with host callbacks."""

    def test_http_post_with_callback(self):
        source = """
        func main() -> String
            return http_post(url: "https://api.example.com/data", body: "{}").unwrap()
        end func
        """

        def fake_http_post(url, body):
            return f"posted {body} to {url}"

        config = RunConfig(
            capabilities={"http"},
            host_callbacks={"http_post": fake_http_post},
        )
        result = run(source, config=config)
        assert result.ok is True
        assert result.value == "posted {} to https://api.example.com/data"

    def test_http_post_denied_without_capability(self):
        source = """
        func main() -> String
            return http_post(url: "https://example.com", body: "data").unwrap()
        end func
        """
        config = RunConfig(capabilities=set())
        result = run(source, config=config)
        assert result.ok is False
        denied = [
            d
            for d in result.diagnostics
            if d.code == ErrorCode.RUNTIME_CAPABILITY_DENIED
        ]
        assert len(denied) > 0


class TestHttpRequestInterpreter:
    """Test http_request via the embedding API with host callbacks."""

    def test_http_request_with_callback(self):
        source = """
        func main() -> Int
            let headers: List[(String, String)] = [("Accept", "application/json")]
            let result: Result[HttpResponse, String] = http_request(
                method: "GET",
                url: "https://api.example.com",
                headers: headers,
                body: ""
            )
            match result with
                | Ok(resp) ->
                    match resp with
                        | HttpResponse(status, _, _) -> return status
                    end match
                | Err(_) -> return 0
            end match
        end func
        """
        from geno.values import ConstructorValue

        def fake_http_request(method, url, headers, body):
            return ConstructorValue(
                "Ok",
                {
                    "value": ConstructorValue(
                        "HttpResponse",
                        {
                            "status": 200,
                            "body": '{"ok": true}',
                            "headers": [("Content-Type", "application/json")],
                        },
                    )
                },
            )

        config = RunConfig(
            capabilities={"http"},
            host_callbacks={"http_request": fake_http_request},
        )
        result = run(source, config=config)
        assert result.ok is True
        assert result.value == 200

    def test_http_request_error_result(self):
        source = """
        func main() -> String
            let result: Result[HttpResponse, String] = http_request(
                method: "GET",
                url: "https://bad.example.com",
                headers: [],
                body: ""
            )
            match result with
                | Ok(_) -> return "unexpected"
                | Err(msg) -> return msg
            end match
        end func
        """
        from geno.values import ConstructorValue

        def fake_http_request(method, url, headers, body):
            return ConstructorValue("Err", {"error": "connection refused"})

        config = RunConfig(
            capabilities={"http"},
            host_callbacks={"http_request": fake_http_request},
        )
        result = run(source, config=config)
        assert result.ok is True
        assert result.value == "connection refused"

    def test_http_request_denied_without_capability(self):
        source = """
        func main() -> String
            let result: Result[HttpResponse, String] = http_request(
                method: "GET",
                url: "https://example.com",
                headers: [],
                body: ""
            )
            match result with
                | Ok(_) -> return "ok"
                | Err(e) -> return e
            end match
        end func
        """
        config = RunConfig(capabilities=set())
        result = run(source, config=config)
        assert result.ok is False
        denied = [
            d
            for d in result.diagnostics
            if d.code == ErrorCode.RUNTIME_CAPABILITY_DENIED
        ]
        assert len(denied) > 0

    def test_http_request_body_extraction(self):
        source = """
        func main() -> String
            let result: Result[HttpResponse, String] = http_request(
                method: "POST",
                url: "https://api.example.com",
                headers: [("Content-Type", "text/plain")],
                body: "hello"
            )
            match result with
                | Ok(resp) ->
                    match resp with
                        | HttpResponse(_, body, _) -> return body
                    end match
                | Err(e) -> return e
            end match
        end func
        """
        from geno.values import ConstructorValue

        def fake_http_request(method, url, headers, body):
            return ConstructorValue(
                "Ok",
                {
                    "value": ConstructorValue(
                        "HttpResponse",
                        {
                            "status": 201,
                            "body": f"received: {body}",
                            "headers": [],
                        },
                    )
                },
            )

        config = RunConfig(
            capabilities={"http"},
            host_callbacks={"http_request": fake_http_request},
        )
        result = run(source, config=config)
        assert result.ok is True
        assert result.value == "received: hello"


class TestHttpSchemeValidation:
    """Test that HTTP builtins reject non-http/https schemes."""

    def test_validate_http_scheme_allows_http(self, monkeypatch):
        from geno._runtime_support import _validate_http_scheme

        monkeypatch.setenv("GENO_HTTP_ALLOW_PRIVATE", "1")
        _validate_http_scheme("http://example.com", "test")
        _validate_http_scheme("https://example.com", "test")

    def test_validate_http_scheme_rejects_file(self):
        from geno._runtime_support import _validate_http_scheme

        with pytest.raises(RuntimeError, match="scheme 'file' is not allowed"):
            _validate_http_scheme("file:///etc/passwd", "http_fetch")

    def test_validate_http_scheme_rejects_ftp(self):
        from geno._runtime_support import _validate_http_scheme

        with pytest.raises(RuntimeError, match="scheme 'ftp' is not allowed"):
            _validate_http_scheme("ftp://example.com/file", "http_fetch")

    def test_validate_http_scheme_rejects_data(self):
        from geno._runtime_support import _validate_http_scheme

        with pytest.raises(RuntimeError, match="scheme 'data' is not allowed"):
            _validate_http_scheme("data:text/html,<h1>hi</h1>", "http_fetch")

    def test_validate_http_scheme_rejects_empty(self):
        from geno._runtime_support import _validate_http_scheme

        with pytest.raises(RuntimeError, match="scheme '' is not allowed"):
            _validate_http_scheme("/etc/passwd", "http_fetch")

    def test_validate_rejects_no_scheme(self):
        from geno._runtime_support import _validate_http_scheme

        with pytest.raises(RuntimeError, match="scheme '' is not allowed"):
            _validate_http_scheme("just-a-path", "test")

    def test_runtime_http_fetch_allows_relative_http_redirect(self, monkeypatch):
        import geno._runtime_support as runtime_support

        monkeypatch.setattr(runtime_support, "_GENO_CAPS", {"http"})
        monkeypatch.setenv("GENO_HTTP_ALLOW_PRIVATE", "1")
        with _redirect_server("/target") as url:
            assert runtime_support.http_fetch(url).value == "redirect-ok"

    def test_runtime_http_fetch_supports_308_without_stdlib_handler(self, monkeypatch):
        import urllib.request

        import geno._runtime_support as runtime_support

        monkeypatch.delattr(
            urllib.request.HTTPRedirectHandler, "http_error_308", raising=False
        )
        monkeypatch.setattr(runtime_support, "_GENO_CAPS", {"http"})
        monkeypatch.setenv("GENO_HTTP_ALLOW_PRIVATE", "1")
        with _redirect_server("/target", status=308) as url:
            assert runtime_support.http_fetch(url).value == "redirect-ok"

    def test_runtime_http_fetch_rejects_non_http_redirect(self, monkeypatch):
        import geno._runtime_support as runtime_support

        monkeypatch.setattr(runtime_support, "_GENO_CAPS", {"http"})
        monkeypatch.setenv("GENO_HTTP_ALLOW_PRIVATE", "1")
        with _redirect_server("ftp://127.0.0.1/secret.txt") as url:
            result = runtime_support.http_fetch(url)
        assert "scheme 'ftp' is not allowed" in result.error

    def test_http_request_non_http_redirect_returns_err(self, monkeypatch):
        import geno._runtime_support as runtime_support

        monkeypatch.setattr(runtime_support, "_GENO_CAPS", {"http"})
        monkeypatch.setenv("GENO_HTTP_ALLOW_PRIVATE", "1")
        with _redirect_server("ftp://127.0.0.1/secret.txt") as url:
            result = runtime_support.http_request("GET", url, [], "")

        assert isinstance(result, runtime_support.Err)
        assert "scheme 'ftp' is not allowed" in result.error

    def test_http_request_invalid_scheme_returns_err(self, monkeypatch):
        import geno._runtime_support as runtime_support

        monkeypatch.setattr(runtime_support, "_GENO_CAPS", {"http"})
        result = runtime_support.http_request("GET", "file:///etc/passwd", [], "")

        assert isinstance(result, runtime_support.Err)
        assert "scheme 'file' is not allowed" in result.error

    def test_unsafe_http_request_invalid_scheme_returns_err(self):
        from geno._serve import install_http_callbacks as _install_http_callbacks
        from geno.interpreter import Interpreter
        from geno.values import ConstructorValue

        interpreter = Interpreter()
        _install_http_callbacks(interpreter)
        http_request = interpreter.global_env.bindings["http_request"].func

        result = http_request("GET", "file:///etc/passwd", [], "")

        assert isinstance(result, ConstructorValue)
        assert result.constructor == "Err"
        assert "scheme 'file' is not allowed" in result.fields["error"]

    def test_unsafe_http_fetch_rejects_non_http_redirect(self):
        from geno._serve import install_http_callbacks as _install_http_callbacks
        from geno.interpreter import Interpreter

        interpreter = Interpreter()
        _install_http_callbacks(interpreter, allow_private_networks=True)
        http_fetch = interpreter.global_env.bindings["http_fetch"].func

        with _redirect_server("ftp://127.0.0.1/secret.txt") as url:
            result = http_fetch(url)
        assert result.constructor == "Err"
        assert "scheme 'ftp' is not allowed" in result.fields["error"]

    def test_unsafe_http_fetch_supports_308_without_stdlib_handler(self, monkeypatch):
        import urllib.request

        from geno._serve import install_http_callbacks as _install_http_callbacks
        from geno.interpreter import Interpreter

        monkeypatch.delattr(
            urllib.request.HTTPRedirectHandler, "http_error_308", raising=False
        )
        interpreter = Interpreter()
        _install_http_callbacks(interpreter, allow_private_networks=True)
        http_fetch = interpreter.global_env.bindings["http_fetch"].func

        with _redirect_server("/target", status=308) as url:
            assert http_fetch(url).fields["value"] == "redirect-ok"

    def test_unsafe_http_request_bad_headers_returns_err(self):
        from geno._serve import install_http_callbacks as _install_http_callbacks
        from geno.interpreter import Interpreter
        from geno.values import ConstructorValue

        interpreter = Interpreter()
        _install_http_callbacks(interpreter, allow_private_networks=True)
        http_request = interpreter.global_env.bindings["http_request"].func

        result = http_request("GET", "https://example.com", None, "")

        assert isinstance(result, ConstructorValue)
        assert result.constructor == "Err"
        assert "iterable" in result.fields["error"]


class TestInterpreterHttpListenHardening:
    def test_dns_rebinding_host_is_rejected(self, monkeypatch):
        import http.client
        import http.server
        import time

        from geno._serve import install_serve_callbacks
        from geno.interpreter import Interpreter

        captured: dict[str, Any] = {}

        class CapturingServer(http.server.HTTPServer):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                captured["server"] = self

        monkeypatch.setattr(http.server, "HTTPServer", CapturingServer)
        interpreter = Interpreter()
        install_serve_callbacks(interpreter)
        http_listen = interpreter.global_env.bindings["http_listen"].func

        thread = Thread(target=lambda: http_listen(0), daemon=True)
        thread.start()
        deadline = time.time() + 5
        while "server" not in captured and time.time() < deadline:
            time.sleep(0.01)
        assert "server" in captured, "interpreter http_listen never bound a server"
        server = captured["server"]
        try:
            conn = http.client.HTTPConnection(
                "127.0.0.1",
                server.server_port,
                timeout=5,
            )
            conn.request("GET", "/", headers={"Host": "attacker.example"})
            response = conn.getresponse()
            response.read()
            conn.close()
            assert response.status == 421
        finally:
            server.shutdown()
            server.server_close()

    @pytest.mark.parametrize("method", ["OPTIONS", "PATCH"])
    def test_options_and_patch_routes_are_dispatched(self, monkeypatch, method):
        import http.client
        import http.server
        import time

        from geno._serve import install_serve_callbacks
        from geno.interpreter import Interpreter
        from geno.parser import parse

        captured: dict[str, Any] = {}

        class CapturingServer(http.server.HTTPServer):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                captured["server"] = self

        monkeypatch.setattr(http.server, "HTTPServer", CapturingServer)
        interpreter = Interpreter(check_examples=False, capabilities={"serve"})
        install_serve_callbacks(interpreter)
        interpreter.run(
            parse(
                "func handle(req: HttpRequest) -> HttpResponse\n"
                '    return http_respond(204, [("Access-Control-Allow-Origin", "*")], "")\n'
                "end func\n"
                "func main() -> Int\n"
                f'    http_route("{method}", "/api", handle)\n'
                "    return 0\n"
                "end func\n"
            )
        )
        http_listen = interpreter.global_env.bindings["http_listen"].func

        thread = Thread(target=lambda: http_listen(0), daemon=True)
        thread.start()
        deadline = time.time() + 5
        while "server" not in captured and time.time() < deadline:
            time.sleep(0.01)
        assert "server" in captured, "interpreter http_listen never bound a server"
        server = captured["server"]
        try:
            conn = http.client.HTTPConnection(
                "127.0.0.1", server.server_port, timeout=5
            )
            conn.request(method, "/api")
            response = conn.getresponse()
            response.read()
            conn.close()
            assert response.status == 204
            assert response.getheader("Access-Control-Allow-Origin") == "*"
        finally:
            server.shutdown()
            server.server_close()


class TestHttpTypeChecking:
    """Test that HTTP types are correctly checked."""

    def test_http_response_type_annotation(self):
        from geno.api import check

        source = """
        func use_response(resp: HttpResponse) -> Int
            example HttpResponse(200, "ok", []) -> 200
            match resp with
                | HttpResponse(status, _, _) -> return status
            end match
        end func

        func main() -> Int
            return 0
        end func
        """
        result = check(source)
        assert result.ok is True


class TestCompiledHttpResponseHeaderValidation:
    """H-03: the compiled http_listen runtime must reject CRLF in response
    headers, exactly like the interpreter serve path."""

    def test_rejects_crlf_in_header_value(self):
        from geno._runtime_support import _validate_http_response_headers

        with pytest.raises(RuntimeError, match="Invalid response header value"):
            _validate_http_response_headers([("X-Evil", "a\r\nInjected: yes")])

    @pytest.mark.parametrize("value", ["nul\x00byte", "delete\x7fbyte", "euro \u20ac"])
    @pytest.mark.parametrize(
        "validator_path",
        [
            "geno._serve._validate_response_headers",
            "geno._runtime_support._validate_http_response_headers",
        ],
    )
    def test_rejects_unencodable_or_control_header_value(self, value, validator_path):
        import importlib

        module_name, function_name = validator_path.rsplit(".", 1)
        validator = getattr(importlib.import_module(module_name), function_name)
        with pytest.raises(RuntimeError, match="Invalid response header value"):
            validator([("X-Evil", value)])

    def test_rejects_bad_header_name(self):
        from geno._runtime_support import _validate_http_response_headers

        with pytest.raises(RuntimeError, match="Invalid response header name"):
            _validate_http_response_headers([("Bad Name", "value")])

    def test_rejects_malformed_entry(self):
        from geno._runtime_support import _validate_http_response_headers

        with pytest.raises(RuntimeError, match="Invalid response header entry"):
            _validate_http_response_headers([("only-one",)])

    def test_none_headers_yield_empty(self):
        from geno._runtime_support import _validate_http_response_headers

        assert _validate_http_response_headers(None) == []

    def test_valid_headers_pass_through(self):
        from geno._runtime_support import _validate_http_response_headers

        assert _validate_http_response_headers([("Content-Type", "text/plain")]) == [
            ("Content-Type", "text/plain")
        ]

    @pytest.mark.parametrize(
        "name",
        [
            "Connection",
            "Content-Length",
            "Keep-Alive",
            "Proxy-Connection",
            "TE",
            "Trailer",
            "Transfer-Encoding",
            "Upgrade",
        ],
    )
    @pytest.mark.parametrize(
        "validator_path",
        [
            "geno._serve._validate_response_headers",
            "geno._runtime_support._validate_http_response_headers",
        ],
    )
    def test_server_managed_response_headers_are_rejected(self, name, validator_path):
        import importlib

        module_name, function_name = validator_path.rsplit(".", 1)
        validator = getattr(importlib.import_module(module_name), function_name)
        with pytest.raises(RuntimeError, match="managed by the server"):
            validator([(name, "unsafe")])


class TestHttpResponseStatusValidation:
    @pytest.mark.parametrize(
        "validator_path",
        [
            "geno._serve._validate_http_response_status",
            "geno._runtime_support._validate_http_response_status",
        ],
    )
    @pytest.mark.parametrize("status", [99, 100, 199, 600, 999, True, "200"])
    def test_invalid_final_status_is_rejected(self, validator_path, status):
        import importlib

        module_name, function_name = validator_path.rsplit(".", 1)
        validator = getattr(importlib.import_module(module_name), function_name)
        with pytest.raises(RuntimeError, match="Invalid response status"):
            validator(status, b"")

    @pytest.mark.parametrize(
        "validator_path",
        [
            "geno._serve._validate_http_response_status",
            "geno._runtime_support._validate_http_response_status",
        ],
    )
    @pytest.mark.parametrize("status", [204, 205, 304])
    def test_bodyless_status_rejects_nonempty_body(self, validator_path, status):
        import importlib

        module_name, function_name = validator_path.rsplit(".", 1)
        validator = getattr(importlib.import_module(module_name), function_name)
        with pytest.raises(RuntimeError, match="must not include"):
            validator(status, b"unexpected")
        assert validator(status, b"") is True


class TestHttpListenRequestFraming:
    @staticmethod
    def _headers(*pairs):
        from email.message import Message

        headers = Message()
        for name, value in pairs:
            headers[name] = value
        return headers

    @pytest.mark.parametrize(
        "validator_path",
        [
            "geno._serve._validated_http_request_content_length",
            "geno._runtime_support._validated_http_request_content_length",
        ],
    )
    @pytest.mark.parametrize(
        ("pairs", "message"),
        [
            (("Transfer-Encoding", "chunked"), "Transfer-Encoding"),
            (("Content-Length", "1,1"), "Ambiguous"),
            (("Content-Length", "+1"), "Invalid"),
            (("Content-Length", "-0"), "negative"),
            (("Content-Length", "01"), "Invalid"),
            (("Content-Length", "1_0"), "Invalid"),
        ],
    )
    def test_ambiguous_or_noncanonical_framing_is_rejected(
        self, validator_path, pairs, message
    ):
        import importlib

        module_name, function_name = validator_path.rsplit(".", 1)
        validator = getattr(importlib.import_module(module_name), function_name)
        with pytest.raises(ValueError, match=message):
            validator(self._headers(pairs))

    @pytest.mark.parametrize(
        "validator_path",
        [
            "geno._serve._validated_http_request_content_length",
            "geno._runtime_support._validated_http_request_content_length",
        ],
    )
    def test_extremely_long_content_length_is_rejected_before_int_conversion(
        self, validator_path
    ):
        import importlib

        module_name, function_name = validator_path.rsplit(".", 1)
        validator = getattr(importlib.import_module(module_name), function_name)
        with pytest.raises(OverflowError, match="too large"):
            validator(self._headers(("Content-Length", "9" * 5000)))

    @pytest.mark.parametrize(
        "reader_path",
        [
            "geno._serve._read_exact_http_request_body",
            "geno._runtime_support._read_exact_http_request_body",
        ],
    )
    def test_short_request_body_is_rejected(self, reader_path):
        import importlib
        import io

        module_name, function_name = reader_path.rsplit(".", 1)
        reader = getattr(importlib.import_module(module_name), function_name)
        with pytest.raises(ValueError, match="Incomplete request body"):
            reader(io.BytesIO(b"abc"), 4)


class TestCompiledHttpRouteLimit:
    """H-03: the compiled http_route must bound the route registry."""

    def test_route_registry_is_bounded(self, monkeypatch):
        import geno._runtime_support as rt

        monkeypatch.setattr(rt, "_GENO_CAPS", {"serve"})
        monkeypatch.setattr(rt, "_MAX_COLLECTION_SIZE", 3)
        monkeypatch.setattr(rt, "_http_routes", [])

        for i in range(3):
            rt.http_route("GET", f"/r{i}", lambda req: None)
        with pytest.raises(RuntimeError, match="Route registry size exceeds limit"):
            rt.http_route("GET", "/overflow", lambda req: None)


class TestCompiledHttpListenHardening:
    """H-03: end-to-end hardening of the compiled http_listen server —
    handler exceptions become 500s (no dropped connections / leaked
    tracebacks), invalid UTF-8 bodies become 400s, and CRLF header injection
    is blocked."""

    @contextmanager
    def _serve(self, monkeypatch, routes, *, request_deadline=None):
        import http.server as _http_server_mod
        import time
        import urllib.error
        import urllib.request

        import geno._runtime_support as rt

        captured: dict = {}

        class CapturingServer(_http_server_mod.HTTPServer):
            def __init__(self, *a, **k):
                super().__init__(*a, **k)
                captured["server"] = self

        monkeypatch.setattr(_http_server_mod, "HTTPServer", CapturingServer)
        monkeypatch.setattr(rt, "_GENO_CAPS", {"serve"})
        monkeypatch.setattr(rt, "_http_routes", list(routes))
        if request_deadline is not None:
            monkeypatch.setattr(
                rt, "_HTTP_LISTEN_REQUEST_DEADLINE_SECONDS", request_deadline
            )

        thread = Thread(target=lambda: rt.http_listen(0), daemon=True)
        thread.start()
        deadline = time.time() + 5
        while "server" not in captured and time.time() < deadline:
            time.sleep(0.01)
        assert "server" in captured, "compiled http_listen never bound a server"
        server = captured["server"]
        port = server.server_port
        try:
            yield f"http://127.0.0.1:{port}", urllib.request, urllib.error
        finally:
            server.shutdown()
            server.server_close()

    def test_handler_exception_returns_500_not_dropped_connection(self, monkeypatch):
        def boom(_request):
            raise IndexError("handler blew up")

        with self._serve(monkeypatch, [("GET", "/boom", boom)]) as (
            base,
            request,
            error,
        ):
            with pytest.raises(error.HTTPError) as exc_info:
                request.urlopen(base + "/boom", timeout=5)
            assert exc_info.value.code == 500
            body = exc_info.value.read().decode("utf-8")
            # Generic message only — no Python traceback leaked to the client.
            assert "Internal Server Error" in body
            assert "IndexError" not in body
            assert "Traceback" not in body

    def test_crlf_header_injection_is_blocked(self, monkeypatch):
        from geno._runtime_support import HttpResponse

        def inject(_request):
            return HttpResponse(
                status=200, body="ok", headers=[("X-Evil", "a\r\nInjected: yes")]
            )

        with self._serve(monkeypatch, [("GET", "/inject", inject)]) as (
            base,
            request,
            error,
        ):
            # The CRLF header makes _validate_http_response_headers raise, which
            # is caught and turned into a 500 — the injected header never
            # reaches the wire.
            with pytest.raises(error.HTTPError) as exc_info:
                request.urlopen(base + "/inject", timeout=5)
            assert exc_info.value.code == 500
            assert exc_info.value.headers.get("Injected") is None

    def test_invalid_utf8_body_returns_400(self, monkeypatch):
        def echo(_request):
            from geno._runtime_support import HttpResponse

            return HttpResponse(status=200, body="ok", headers=[])

        with self._serve(monkeypatch, [("POST", "/echo", echo)]) as (
            base,
            request,
            error,
        ):
            req = request.Request(base + "/echo", data=b"\xff\xfe\xfa", method="POST")
            with pytest.raises(error.HTTPError) as exc_info:
                request.urlopen(req, timeout=5)
            assert exc_info.value.code == 400
            assert "valid UTF-8" in exc_info.value.read().decode("utf-8")

    def test_valid_request_succeeds(self, monkeypatch):
        def ok(_request):
            from geno._runtime_support import HttpResponse

            return HttpResponse(status=201, body="created", headers=[("X-Ok", "yes")])

        with self._serve(monkeypatch, [("GET", "/ok", ok)]) as (base, request, _err):
            with request.urlopen(base + "/ok", timeout=5) as resp:
                assert resp.status == 201
                assert resp.headers.get("X-Ok") == "yes"
                assert resp.headers.get("Content-Length") == "7"
                assert resp.headers.get("Connection") == "close"
                assert resp.read().decode("utf-8") == "created"

    @pytest.mark.parametrize("method", ["OPTIONS", "PATCH"])
    def test_options_and_patch_routes_are_dispatched(self, monkeypatch, method):
        from geno._runtime_support import HttpResponse

        def preflight(_request):
            return HttpResponse(
                status=204, body="", headers=[("Access-Control-Allow-Origin", "*")]
            )

        with self._serve(monkeypatch, [(method, "/api", preflight)]) as (
            base,
            request,
            _error,
        ):
            req = request.Request(base + "/api", method=method)
            with request.urlopen(req, timeout=5) as resp:
                assert resp.status == 204
                assert resp.headers.get("Access-Control-Allow-Origin") == "*"

    def test_unrouted_options_is_not_found(self, monkeypatch):
        with self._serve(monkeypatch, []) as (base, request, error):
            req = request.Request(base + "/api", method="OPTIONS")
            with pytest.raises(error.HTTPError) as exc_info:
                request.urlopen(req, timeout=5)
            assert exc_info.value.code == 404

    def test_dns_rebinding_host_is_rejected(self, monkeypatch):
        import http.client
        from urllib.parse import urlsplit

        with self._serve(monkeypatch, []) as (base, _request, _error):
            parsed = urlsplit(base)
            conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=5)
            conn.request("GET", "/", headers={"Host": "attacker.example"})
            response = conn.getresponse()
            response.read()
            conn.close()
            assert response.status == 421

    def test_request_collection_limit_is_enforced(self, monkeypatch):
        import http.client
        from urllib.parse import urlsplit

        import geno._runtime_support as rt

        called = False

        def route(_request):
            nonlocal called
            called = True
            return rt.HttpResponse(status=200, body="ok", headers=[])

        monkeypatch.setattr(rt, "_MAX_COLLECTION_SIZE", 8)
        with self._serve(monkeypatch, [("GET", "/too-long", route)]) as (
            base,
            _request,
            _error,
        ):
            parsed = urlsplit(base)
            conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=5)
            conn.request("GET", "/too-long")
            response = conn.getresponse()
            response.read()
            conn.close()
            assert response.status == 413
            assert called is False

    def test_absolute_request_deadline_closes_slow_header_client(self, monkeypatch):
        import socket
        import time
        from urllib.parse import urlsplit

        with self._serve(monkeypatch, [], request_deadline=0.1) as (
            base,
            _request,
            _error,
        ):
            parsed = urlsplit(base)
            client = socket.create_connection((parsed.hostname, parsed.port), timeout=2)
            client.settimeout(2)
            started = time.monotonic()
            try:
                client.sendall(b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\nX-Slow: partial")
                assert client.recv(1) == b""
            finally:
                client.close()
            assert time.monotonic() - started < 1.0

    def test_non_int_status_returns_500(self, monkeypatch):
        def bad_status(_request):
            from geno._runtime_support import HttpResponse

            # A non-int status (reachable via an Any-typed value) must be caught
            # by the handler guard and become a 500, not drop the connection.
            return HttpResponse(status=cast(Any, "200"), body="x", headers=[])

        with self._serve(monkeypatch, [("GET", "/bad", bad_status)]) as (
            base,
            request,
            error,
        ):
            with pytest.raises(error.HTTPError) as exc_info:
                request.urlopen(base + "/bad", timeout=5)
            assert exc_info.value.code == 500

    @pytest.mark.parametrize("status", [99, 100, 199, 600, 999])
    def test_out_of_range_status_returns_500(self, monkeypatch, status):
        from geno._runtime_support import HttpResponse

        def bad_status(_request):
            return HttpResponse(status=status, body="", headers=[])

        with self._serve(monkeypatch, [("GET", "/bad", bad_status)]) as (
            base,
            request,
            error,
        ):
            with pytest.raises(error.HTTPError) as exc_info:
                request.urlopen(base + "/bad", timeout=5)
            assert exc_info.value.code == 500

    def test_204_response_omits_body_and_content_length(self, monkeypatch):
        from geno._runtime_support import HttpResponse

        def no_content(_request):
            return HttpResponse(status=204, body="", headers=[])

        with self._serve(monkeypatch, [("GET", "/empty", no_content)]) as (
            base,
            request,
            _error,
        ):
            with request.urlopen(base + "/empty", timeout=5) as response:
                assert response.status == 204
                assert response.headers.get("Content-Length") is None
                assert response.read() == b""

    def test_204_response_with_body_returns_500(self, monkeypatch):
        from geno._runtime_support import HttpResponse

        def invalid(_request):
            return HttpResponse(status=204, body="unexpected", headers=[])

        with self._serve(monkeypatch, [("GET", "/bad", invalid)]) as (
            base,
            request,
            error,
        ):
            with pytest.raises(error.HTTPError) as exc_info:
                request.urlopen(base + "/bad", timeout=5)
            assert exc_info.value.code == 500

    def test_bind_failure_raises_runtime_error(self, monkeypatch):
        import socket

        import geno._runtime_support as rt

        monkeypatch.setattr(rt, "_GENO_CAPS", {"serve"})
        monkeypatch.setattr(rt, "_http_routes", [])

        # Occupy an ephemeral port, then ask http_listen to bind the same one:
        # the OSError must surface as a RuntimeError, not an uncaught traceback.
        occupied = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        occupied.bind(("127.0.0.1", 0))
        occupied.listen(1)
        try:
            port = occupied.getsockname()[1]
            with pytest.raises(RuntimeError, match="failed to bind port"):
                rt.http_listen(port)
        finally:
            occupied.close()


_EARLY_HINTS = b"HTTP/1.1 103 Early Hints\r\nLocation: /ssh\r\n\r\n"
_FINAL = b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\nfinal"
# The end of a response whose body is shorter than its Content-Length.
_LONGER = b"\r\nContent-Length: 100\r\n\r\nabc"

_ONE_CHUNK = b"\r\n\r\n3\r\nabc\r\n0\r\n\r\n"

# Raw responses of ``_raw_http_server`` by path; every other path echoes the
# request line, its headers in name order and its body.
_RAW_RESPONSES = {
    b"/103": _EARLY_HINTS + _FINAL,
    b"/1xx": b"HTTP/1.1 100 Continue\r\n\r\nHTTP/1.1 102 Processing\r\n\r\n" + _FINAL,
    b"/103-to-103": _EARLY_HINTS
    + b"HTTP/1.1 302 Found\r\nLocation: /103\r\nContent-Length: 0\r\n\r\n",
    b"/103-only": _EARLY_HINTS,
    b"/100-interim": _EARLY_HINTS * 100 + _FINAL,
    b"/101-interim": _EARLY_HINTS * 101 + _FINAL,
    b"/101-continue": b"HTTP/1.1 100 Continue\r\n\r\n" * 101 + _FINAL,
    b"/ssh": b"SSH-2.0-x\r\n",
    b"/chunk": b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n5\r\nab",
    b"/short": b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\npart",
    b"/long": b"HTTP/1.1 200 OK\r\nX: " + b"a" * 70_000 + b"\r\n\r\n",
    b"/close": b"HTTP/1.1 200 OK\r\n\r\nuntil close",
    b"/bom": b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\n\xef\xbb\xbfhi",
    b"/upgrade": b"HTTP/1.1 101 X\r\nConnection: Upgrade\r\nUpgrade: x\r\n\r\n",
    b"/to-file": b"HTTP/1.1 302 Found\r\nLocation: file:///etc/passwd\r\n"
    b"Content-Length: 4\r\n\r\nbody",
    b"/no-location": b"HTTP/1.1 302 Found\r\nContent-Length: 4\r\n\r\nbody",
    b"/to-utf8": b"HTTP/1.1 302 Found\r\nLocation: /echo/\xc3\xa9\r\n\r\n",
    b"/303": b"HTTP/1.1 303 See Other\r\nLocation: /echo\r\n\r\n",
    b"/307": b"HTTP/1.1 307 Moved\r\nLocation: /echo\r\n\r\n",
    b"/to-blank": b"HTTP/1.1 302 Found\r\nLocation: /echo \t\r\n\r\n",
    b"/to-empty-query": b"HTTP/1.1 302 Found\r\nLocation: /echo?#x\r\n\r\n",
    b"/drop-query?q=1": b"HTTP/1.1 302 Found\r\nLocation: ?\r\n\r\n",
    b"/drop-query?": b"HTTP/1.1 200 OK\r\nContent-Length: 7\r\n\r\ndropped",
    b"/length-negative": b"HTTP/1.1 200 OK\r\nContent-Length: -5\r\n\r\nabc",
    b"/length-text": b"HTTP/1.1 200 OK\r\nContent-Length: abc\r\n\r\nabc",
    b"/length-underscore": b"HTTP/1.1 200 OK\r\nContent-Length: 0_3\r\n\r\nabc",
    b"/length-twice": b"HTTP/1.1 200 OK\r\nContent-Length: 1\r\nContent-Length: 3"
    b"\r\n\r\nabc",
    b"/length-blank": b"HTTP/1.1 200 OK\r\nContent-Length: 3 \r\n\r\nabc",
    b"/chunked-blank": b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked \r\n"
    b"\r\n3\r\nabc\r\n0\r\n\r\n",
    b"/chunked-last": b"HTTP/1.1 200 OK\r\nTransfer-Encoding: gzip, Chunked"
    + _ONE_CHUNK,
    b"/chunked-last-line": b"HTTP/1.1 200 OK\r\nTransfer-Encoding: gzip\r\n"
    b"Transfer-Encoding: chunked" + _ONE_CHUNK,
    b"/chunked-first": b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n"
    b"Transfer-Encoding: gzip\r\n\r\nabc",
    b"/chunked-length": b"HTTP/1.1 200 OK\r\nContent-Length: 1\r\n"
    b"Transfer-Encoding: gzip, chunked" + _ONE_CHUNK,
    b"/chunked-empty-line": b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n"
    b"Transfer-Encoding:" + _ONE_CHUNK,
    b"/chunked-204": b"HTTP/1.1 204 None\r\nTransfer-Encoding: chunked \r\n\r\n",
    b"/chunked-304": b"HTTP/1.1 304 Same\r\nTransfer-Encoding: chunked\r\n\r\n",
    b"/chunked-101": b"HTTP/1.1 101 Up\r\nTransfer-Encoding: gzip, chunked"
    + _ONE_CHUNK,
    b"/blank-value": b"HTTP/1.1 200 OK\r\nX-A: a b \t\r\nX-B:\r\n"
    b"Content-Length: 0\r\n\r\n",
    b"/folded-value": b"HTTP/1.1 200 OK\r\nX-A: a \r\n  b\r\n\tc\r\n"
    b"Content-Length: 0\r\n\r\n",
    b"/bare-lf": b"HTTP/1.1 200 OK\nX-A: a\nContent-Length: 0\n\n",
    b"/multipart": b"HTTP/1.1 200 OK\r\nContent-Type: multipart/mixed\r\n"
    b"Content-Length: 3\r\n\r\nabc",
    b"/line-without-colon": b"HTTP/1.1 200 OK\r\nbroken line" + _LONGER,
    b"/line-without-name": b"HTTP/1.1 200 OK\r\n: a" + _LONGER,
    b"/line-blank-before-colon": b"HTTP/1.1 200 OK\r\nX-A : a" + _LONGER,
    b"/line-bare-cr": b"HTTP/1.1 200 OK\r\nX-A: a\rb" + _LONGER,
    b"/line-control": b"HTTP/1.1 200 OK\r\nX-A: a\0b" + _LONGER,
    b"/line-indented": b"HTTP/1.1 200 OK\r\n X-A: a" + _LONGER,
    b"/line-status": b"HTTP/1.1 200 OK\rX-A: a" + _LONGER,
    b"/line-interim": b"HTTP/1.1 103 Early Hints\r\nbroken line\r\n\r\n" + _FINAL,
    b"/reason-control": b"HTTP/1.1 200 O\0\x1b\x7fK\r\nContent-Length: 3\r\n\r\nabc",
    b"/cut-head": b"HTTP/1.1 200 OK\r\nX-A: a\r\n",
    b"/cut-line": b"HTTP/1.1 200 OK\r\nContent-Length: 0",
}


@contextmanager
def _raw_http_server():
    def respond(data: bytes) -> bytes:
        head, _, body = data.partition(b"\r\n\r\n")
        request_line, *lines = head.split(b"\r\n")
        raw = _RAW_RESPONSES.get(request_line.split(b" ")[1])
        if raw is not None:
            return raw
        shown = [
            line
            for line in lines
            if line.lower().startswith((b"content-", b"cookie", b"host: x", b"x-"))
        ]
        shown.sort(key=lambda line: line.split(b":")[0].lower())
        echo = b" | ".join([request_line[:-9], *shown, body])
        return b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n%s" % (len(echo), echo)

    def serve(connection: socket.socket) -> None:
        with connection:
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = connection.recv(65536)
                if not chunk:
                    return
                data += chunk
            length = re.search(rb"(?i)\r\ncontent-length: (\d+)", data)
            expected = data.index(b"\r\n\r\n") + 4 + int(length[1] if length else 0)
            while len(data) < expected:
                data += connection.recv(65536)
            connection.sendall(respond(data))

    def accept() -> None:
        while True:
            try:
                connection, _ = server.accept()
            except OSError:
                return
            Thread(target=serve, args=(connection,), daemon=True).start()

    server = socket.create_server(("127.0.0.1", 0))
    Thread(target=accept, daemon=True).start()
    try:
        yield server.getsockname()[1]
    finally:
        server.close()


def _http_request_call(method: str, path: str, headers: str = "[]", body: str = ""):
    return (
        f'http_request(method: "{method}", url: "{{base}}{path}", '
        f'headers: {headers}, body: "{body}")'
    )


_BAD_LENGTH = "ERR http_fetch: invalid HTTP response: bad Content-Length header"
_BAD_LINE = "ERR http_fetch: invalid HTTP response: malformed header line"
_CUT_HEAD = "ERR http_fetch: invalid HTTP response: incomplete headers"
_TWICE = '[("X-A", "1"), ("Content-Type", "t"), ("X-A", "2")]'

# (call, the line every backend prints); an "ERR" line's text is the Python
# lanes'. {base} is the server, {port} its port and {wrapped} its port + 65536.
_HTTP_CLIENT_CASES = [
    # Malformed and incomplete responses.
    ('http_fetch("{base}/ssh")', "ERR http_fetch: invalid HTTP response: SSH-2.0-x"),
    ('http_fetch("{base}/chunk")', "ERR http_fetch: incomplete response body"),
    ('http_fetch("{base}/short")', "ERR http_fetch: incomplete response body"),
    (
        'http_fetch("{base}/long")',
        "ERR http_fetch: invalid HTTP response: "
        "got more than 65536 bytes when reading header line",
    ),
    ('http_post("{base}/short", "b")', "ERR http_post: incomplete response body"),
    (
        _http_request_call("GET", "/short"),
        "ERR http_request: incomplete response body",
    ),
    ('http_fetch("{base}/length-negative")', _BAD_LENGTH),
    ('http_fetch("{base}/length-text")', _BAD_LENGTH),
    ('http_fetch("{base}/length-underscore")', _BAD_LENGTH),
    ('http_fetch("{base}/length-twice")', _BAD_LENGTH),
    ('http_fetch("{base}/length-blank")', "OK abc"),
    ('http_fetch("{base}/chunked-blank")', "OK abc"),
    ('http_fetch("{base}/chunked-last")', "OK abc"),
    ('http_fetch("{base}/chunked-last-line")', "OK abc"),
    ('http_fetch("{base}/chunked-first")', "OK abc"),
    (_http_request_call("GET", "/chunked-204"), "OK 204 "),
    (_http_request_call("GET", "/chunked-304"), "OK 304 "),
    (_http_request_call("GET", "/chunked-101"), "OK 101 "),
    ('http_fetch("{base}/close")', "OK until close"),
    ('http_fetch("{base}/bom")', "OK \ufeffhi"),
    (_http_request_call("GET", "/upgrade"), "OK 101 "),
    ('http_fetch("{base}/multipart")', "OK abc"),
    ('http_fetch("{base}/line-without-colon")', _BAD_LINE),
    ('http_fetch("{base}/line-without-name")', _BAD_LINE),
    ('http_fetch("{base}/line-blank-before-colon")', _BAD_LINE),
    ('http_fetch("{base}/line-bare-cr")', _BAD_LINE),
    ('http_fetch("{base}/line-control")', _BAD_LINE),
    ('http_fetch("{base}/line-indented")', _BAD_LINE),
    ('http_fetch("{base}/line-status")', _BAD_LINE),
    ('http_fetch("{base}/line-interim")', _BAD_LINE),
    ('http_fetch("{base}/reason-control")', "OK abc"),
    ('http_fetch("{base}/cut-head")', _CUT_HEAD),
    ('http_fetch("{base}/cut-line")', _CUT_HEAD),
    # Interim responses.
    ('http_fetch("{base}/103")', "OK final"),
    ('http_post("{base}/103", "b")', "OK final"),
    (_http_request_call("GET", "/103"), "OK 200 final"),
    (_http_request_call("GET", "/1xx"), "OK 200 final"),
    (_http_request_call("GET", "/103-to-103"), "OK 200 final"),
    (
        _http_request_call("GET", "/103-only"),
        "ERR http_request: invalid HTTP response: "
        "Remote end closed connection without response",
    ),
    (_http_request_call("GET", "/100-interim"), "OK 200 final"),
    ('http_fetch("{base}/101-interim")', "ERR http_fetch: too many interim responses"),
    ('http_fetch("{base}/101-continue")', "ERR http_fetch: too many interim responses"),
    # Redirects.
    (
        'http_fetch("{base}/to-file")',
        "ERR http_fetch: scheme 'file' is not allowed, only http and https",
    ),
    ('http_fetch("{base}/no-location")', "OK body"),
    ('http_fetch("{base}/to-utf8")', "OK GET /echo/%C3%A9 | "),
    ('http_fetch("{base}/to-blank")', "OK GET /echo | "),
    ('http_fetch("{base}/to-empty-query")', "OK GET /echo? | "),
    ('http_fetch("{base}/drop-query?q=1")', "OK dropped"),
    (
        _http_request_call("POST", "/303", _TWICE, "b"),
        "OK 200 GET /echo | X-A: 1 | X-A: 2 | ",
    ),
    (
        _http_request_call("POST", "/307", _TWICE, "b"),
        "OK 200 POST /echo | Content-Length: 1 | Content-Type: t | X-A: 1 | X-A: 2 | b",
    ),
    # URLs.
    ('http_fetch("{base}/a b?q=é")', "OK GET /a%20b?q=%C3%A9 | "),
    ('http_fetch("{base}/a\\rb#c")', "OK GET /ab | "),
    ('http_fetch("{base}/a/../b/./%2e%2E/c/..")', "OK GET / | "),
    ('http_fetch("{base}?q=%41")', "OK GET /?q=%41 | "),
    ('http_fetch("{base}/a?#b")', "OK GET /a? | "),
    ('http_fetch("{base}/a#b?")', "OK GET /a | "),
    (
        'http_fetch("http://127.0.0.1:{wrapped}/")',
        "ERR http_fetch: invalid port in URL",
    ),
    (
        'http_fetch("http://user:pw@127.0.0.1:{port}/")',
        "ERR http_fetch: URL must not include credentials, use an Authorization header",
    ),
    (
        'http_fetch("http://%31%32%37.0.0.1:{port}/")',
        "ERR http_fetch: invalid host in URL",
    ),
    ('http_fetch("http:/127.0.0.1/")', "ERR http_fetch: URL must include a hostname"),
    # Methods and headers.
    (
        _http_request_call("POST", "/e", '[("X-A", "1"), ("X-A", "2")]', "b"),
        "OK 200 POST /e | Content-Length: 1 | X-A: 1 | X-A: 2 | b",
    ),
    (
        _http_request_call("patch", "/e", '[("Host", "x.test")]', "é"),
        "OK 200 PATCH /e | Content-Length: 2 | Host: x.test | é",
    ),
    (
        _http_request_call("GET", "/e", '[("Cookie", "a=b"), ("Cookie", "c=d")]'),
        "OK 200 GET /e | Cookie: a=b | Cookie: c=d | ",
    ),
    (
        _http_request_call("GET", "/e", '[("Host", "x.a"), ("host", "x.b")]'),
        "OK 200 GET /e | Host: x.a | host: x.b | ",
    ),
    # Header values are Latin-1, whatever the body: these two characters are
    # the UTF-8 bytes of the echoed "é".
    (_http_request_call("GET", "/e", '[("X-A", "Ã©")]'), "OK 200 GET /e | X-A: é | "),
    (
        _http_request_call("POST", "/e", '[("X-A", "Ã©")]'),
        "OK 200 POST /e | Content-Length: 0 | X-A: é | ",
    ),
    (
        _http_request_call("POST", "/e", '[("X-A", "Ã©")]', "é"),
        "OK 200 POST /e | Content-Length: 2 | X-A: é | é",
    ),
    (
        _http_request_call("GET", "/e", '[("X-A", "€")]'),
        "ERR http_request: invalid value for header 'X-A'",
    ),
    (_http_request_call("", "/e"), "ERR http_request: invalid HTTP method ''"),
    (_http_request_call("G T", "/e"), "ERR http_request: invalid HTTP method 'G T'"),
    (
        _http_request_call("CONNECT", "/e"),
        "ERR http_request: HTTP method 'CONNECT' is not supported",
    ),
    (
        _http_request_call("GET", "/e", '[("X A", "1")]'),
        "ERR http_request: invalid header name 'X A'",
    ),
    (
        _http_request_call("GET", "/e", '[("X-A", "1\\nY: 2")]'),
        "ERR http_request: invalid value for header 'X-A'",
    ),
]


def _run_http_client_lane(lane: str, directory) -> list[str]:
    geno = [sys.executable, "-m", "geno"]
    env = {**os.environ, "GENO_HTTP_ALLOW_PRIVATE": "1", "PYTHONIOENCODING": "utf-8"}

    def execute(command: list[str]) -> str:
        result = subprocess.run(
            command,
            capture_output=True,
            encoding="utf-8",
            cwd=directory,
            env=env,
            timeout=120,
        )
        assert result.returncode == 0, result.stderr
        return result.stdout

    caps = ["--cap", "http,print"]
    if lane in {"isolated", "unsafe"}:
        flags = ["--unsafe"] if lane == "unsafe" else []
        output = execute([*geno, "run", *flags, "--timeout", "100", *caps, "c.geno"])
    else:
        target, compiled, runner = {
            "python": ("python", "c.py", sys.executable),
            "node": ("js", "c.js", "node"),
        }[lane]
        execute([*geno, "compile", "--target", target, "-o", compiled, "c.geno"])
        output = execute([runner, compiled, *caps])
    return output.splitlines()


_NODE_LANE = pytest.param(
    "node",
    marks=pytest.mark.skipif(
        shutil.which("node") is None, reason="Node.js not available"
    ),
)


@pytest.mark.parametrize("lane", ["isolated", "unsafe", "python", _NODE_LANE])
def test_http_client_results_agree_on_every_backend(tmp_path, lane):
    with _raw_http_server() as port:
        lines = []
        for call, _ in _HTTP_CLIENT_CASES:
            call = (
                call.replace("{base}", f"http://127.0.0.1:{port}")
                .replace("{port}", str(port))
                .replace("{wrapped}", str(port + 65536))
            )
            shown = "body"
            if call.startswith("http_request"):
                shown = 'to_string(body.status) + " " + body.body'
            lines.append(
                f"    match {call} with\n"
                f'        | Ok(body) -> print("OK " + {shown})\n'
                '        | Err(error) -> print("ERR " + error)\n'
                "    end match\n"
            )
        source = f"func main() -> Unit\n{''.join(lines)}end func\n"
        (tmp_path / "c.geno").write_text(source, encoding="utf-8")
        actual = _run_http_client_lane(lane, tmp_path)

    expected = [line for _, line in _HTTP_CLIENT_CASES]
    if lane == "node":
        # Node words transport and URL failures itself.
        actual = ["ERR" if line.startswith("ERR ") else line for line in actual]
        expected = ["ERR" if line.startswith("ERR ") else line for line in expected]
    assert actual == expected


@pytest.mark.parametrize("lane", ["isolated", "unsafe", "python", _NODE_LANE])
def test_response_header_values_have_no_surrounding_blanks(tmp_path, lane):
    with _raw_http_server() as port:
        calls = "".join(
            f"""    match {_http_request_call("GET", path)} with
        | Ok(response) -> print(response.headers)
        | Err(error) -> print("ERR")
    end match
""".replace("{base}", f"http://127.0.0.1:{port}")
            for path in ("/blank-value", "/folded-value", "/bare-lf")
        )
        source = f"func main() -> Unit\n{calls}end func\n"
        (tmp_path / "c.geno").write_text(source, encoding="utf-8")
        blank, folded, bare_lf = _run_http_client_lane(lane, tmp_path)
    assert blank == '[("X-A", "a b"), ("X-B", ""), ("Content-Length", "0")]'
    # Node's parser refuses a folded value and a bare line feed.
    if lane == "node":
        assert (folded, bare_lf) == ("ERR", "ERR")
    else:
        assert folded == '[("X-A", "a b c"), ("Content-Length", "0")]'
        assert bare_lf == '[("X-A", "a"), ("Content-Length", "0")]'


@pytest.mark.parametrize("lane", ["unsafe", "python"])
@pytest.mark.parametrize("path", ["/chunked-length", "/chunked-empty-line"])
def test_chunks_that_node_refuses_are_decoded(tmp_path, lane, path):
    """A Content-Length or an empty Transfer-Encoding does not frame the body."""
    with _raw_http_server() as port:
        source = f"""func main() -> Unit
    print(http_fetch("http://127.0.0.1:{port}{path}"))
end func
"""
        (tmp_path / "c.geno").write_text(source, encoding="utf-8")
        assert _run_http_client_lane(lane, tmp_path) == ['Ok(value: "abc")']


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js not available")
@pytest.mark.parametrize("builtin", ["http_fetch", "http_fetch_bytes"])
def test_a_node_request_that_times_out_says_so(tmp_path, builtin):
    """Not that Geno's own child process was stopped."""
    with socket.create_server(("127.0.0.1", 0)) as silent:
        url = f"http://127.0.0.1:{silent.getsockname()[1]}/"
        source = f'func main() -> Unit\n    print({builtin}("{url}"))\nend func\n'
        code = compile_to_js(source)
        assert "timeout: 30000," in code
        program = tmp_path / "app.js"
        program.write_text(
            code.replace("timeout: 30000,", "timeout: 1000,"), encoding="utf-8"
        )
        result = subprocess.run(
            ["node", str(program), "--cap", "http,print"],
            capture_output=True,
            text=True,
            env={**os.environ, "GENO_HTTP_ALLOW_PRIVATE": "1"},
            timeout=60,
        )
    assert result.stdout == 'Err(error: "timed out")\n', result.stderr


@pytest.mark.parametrize("lane", ["interpreter", "compiled"])
def test_interim_responses_do_not_extend_the_timeout(monkeypatch, lane):
    from geno import _runtime_support, _serve

    monkeypatch.setenv("GENO_HTTP_ALLOW_PRIVATE", "1")

    def drip() -> None:
        connection, _ = server.accept()
        with connection, suppress(OSError):
            connection.recv(65536)
            while True:
                connection.sendall(_EARLY_HINTS)
                time.sleep(0.05)

    with socket.create_server(("127.0.0.1", 0)) as server:
        Thread(target=drip, daemon=True).start()
        request = _serve._http_client_request(
            "GET", f"http://127.0.0.1:{server.getsockname()[1]}/", [], None, "f"
        )
        with pytest.raises(TimeoutError, match="timed out"):
            if lane == "interpreter":
                _serve._open_validated_http_request(
                    request, "f", allow_private_networks=True, timeout=lambda: 0.3
                )
            else:
                _runtime_support._open_http_url(request, timeout=0.3, fn_name="f")


_SERVE_PROGRAM = """
@untested("never returns")
func deep(n: Int) -> Int
  if n < 0 then
    return 0
  end if
  return 1 + deep(n + 1)
end func

@untested("server")
func main() -> Unit
  http_route(method: "GET", path: "/deep", handler: fn(q: HttpRequest) -> http_respond(status: 200, headers: [], body: to_string(deep(0))))
  http_route(method: "GET", path: "/ok", handler: fn(q: HttpRequest) -> http_respond(status: 200, headers: [], body: "fine"))
  http_route(method: "HEAD", path: "/ok", handler: fn(q: HttpRequest) -> http_respond(status: 201, headers: [("X-A", "b")], body: "fine"))
  http_route(method: "PURGE", path: "/ok", handler: fn(q: HttpRequest) -> http_respond(status: 200, headers: [], body: q.method))
  http_listen(PORT)
end func
"""


class _Listening(NamedTuple):
    """A program that is serving, and what it printed so far."""

    port: int
    process: subprocess.Popen
    stdout: Path
    stderr: Path

    def send(self, request: bytes) -> bytes:
        """The whole answer to the raw *request*."""
        with socket.create_connection(("127.0.0.1", self.port), timeout=60) as conn:
            conn.sendall(request)
            response = b""
            while chunk := conn.recv(65_536):
                response += chunk
        return response

    def exchange(self, method: str, path: str) -> tuple[int, bytes]:
        """Return the status and every byte after the head of the response."""
        response = self.send(
            f"{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n\r\n".encode()
        )
        head, _, rest = response.partition(b"\r\n\r\n")
        assert b"Content-Length: " in head, (method, path, response)
        return int(head.split()[1]), rest


def _serve_command(directory: Path, lane: str, source: str) -> list[str]:
    """The command that runs the server *source* on *lane* in *directory*."""
    (directory / "s.geno").write_text(source)
    geno = [sys.executable, "-m", "geno"]
    caps = ["--cap", "serve,http,print,fs"]
    if lane == "unsafe":
        return [*geno, "run", "--unsafe", *caps, "s.geno"]
    subprocess.run(
        [*geno, "compile", "--target", "python", "-o", "s.py", "s.geno"],
        cwd=directory,
        check=True,
        capture_output=True,
        timeout=60,
    )
    return [sys.executable, "s.py", *caps]


@contextmanager
def _listening(directory, lane: str, source: str, **env: str):
    """Serve the program *source*, which listens on ``PORT``, in its own process."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    command = _serve_command(directory, lane, source.replace("PORT", str(port)))
    environment = {**os.environ, **env}
    environment.pop("PYTHONUNBUFFERED", None)
    out, err = directory / "out", directory / "err"
    with out.open("wb") as stdout, err.open("wb") as stderr:
        server = subprocess.Popen(
            command, cwd=directory, stdout=stdout, stderr=stderr, env=environment
        )
        try:
            deadline = time.monotonic() + 60
            while server.poll() is None and time.monotonic() < deadline:
                try:
                    socket.create_connection(("127.0.0.1", port), timeout=1).close()
                    break
                except OSError:
                    time.sleep(0.05)
            yield _Listening(port, server, out, err)
        finally:
            server.kill()
            server.wait(timeout=10)


@pytest.mark.parametrize("lane", ["unsafe", "python"])
def test_http_listen_serves_every_method_and_survives_handler_limits(tmp_path, lane):
    with _listening(tmp_path, lane, _SERVE_PROGRAM) as server:
        assert server.exchange("GET", "/deep") == (500, b"Internal Server Error")
        assert server.exchange("GET", "/ok") == (200, b"fine")
        assert server.exchange("HEAD", "/ok") == (201, b"")
        assert server.exchange("HEAD", "/missing") == (404, b"")
        assert server.exchange("PURGE", "/ok") == (200, b"PURGE")


_EFFECTFUL_HANDLERS = """
@untested("handler")
func read_file(req: HttpRequest) -> HttpResponse
  print("read " + req.path)
  return http_respond(status: 200, headers: [], body: fs_read_text("data.txt").unwrap_or("none"))
end func

@untested("server")
func main() -> Unit with http, io, fs, mutation
  var hits: MutableMap[String, Int] = mutable_map_new()
  http_route(method: "GET", path: "/file", handler: read_file)
  http_route(method: "GET", path: "/count", handler: fn(req: HttpRequest) do
    hits[req.path] = hits.get(req.path).unwrap_or(0) + 1
    return http_respond(status: 200, headers: [], body: to_string(hits.length() + hits.get(req.path).unwrap_or(0)))
  end fn)
  http_listen(PORT)
end func
"""


@pytest.mark.parametrize("lane", ["unsafe", "python"])
def test_http_handlers_may_print_read_files_and_keep_state(tmp_path, lane):
    (tmp_path / "data.txt").write_text("from disk")
    with _listening(tmp_path, lane, _EFFECTFUL_HANDLERS) as server:
        assert server.exchange("GET", "/file") == (200, b"from disk")
        assert server.exchange("GET", "/count") == (200, b"2")
        assert server.exchange("GET", "/count") == (200, b"3")


_FAILING_HANDLER = """@untested("handler")
func boom(req: HttpRequest) -> HttpResponse
  let n = req.path.length() - 5
  return http_respond(status: 200 / n, headers: [], body: "x")
end func

@untested("server")
func main() -> Unit
  http_route(method: "GET", path: "/boom", handler: boom)
  http_listen(PORT)
end func
"""


@pytest.mark.parametrize("switch", ["", "host"])
@pytest.mark.parametrize("lane", ["unsafe", "python"])
def test_a_failing_handler_is_logged_as_a_geno_report(tmp_path, lane, switch):
    """The host traceback needs the documented GENO_TRACEBACK=host (0018)."""
    with _listening(tmp_path, lane, _FAILING_HANDLER, GENO_TRACEBACK=switch) as server:
        # The query is the client's text, here with a terminal control sequence.
        assert server.exchange("GET", "/boom?\x1b[2J")[0] == 500
        assert server.exchange("GET", "/boom") == (500, b"Internal Server Error")
        log = server.stderr.read_text(encoding="utf-8")

    assert "\x1b" not in log
    log = log[log.rindex("Unhandled error") :]
    report, header, host = log.partition("Host traceback (GENO_TRACEBACK=host):\n")
    lines = report.splitlines()
    assert lines[:2] == [
        "Unhandled error in serve handler for GET /boom",
        "Stack trace (most recent call last):",
    ]
    assert re.fullmatch(r"  (.*/)?s\.geno:4:31 in boom", lines[3 - (lane == "python")])
    assert lines[-1].startswith("Runtime Error: Division by zero")
    assert "Traceback" not in report
    if switch:
        assert header and host.startswith("Traceback (most recent call last):\n")
    else:
        assert not header


@pytest.mark.parametrize("lane", ["unsafe", "python"])
def test_a_request_line_without_a_version_is_a_bad_request(tmp_path, lane):
    with _listening(tmp_path, lane, _SERVE_PROGRAM) as server:
        host = f"Host: 127.0.0.1:{server.port}\r\n\r\n".encode()
        response = server.send(b"GET /ok\r\n" + host)
        assert response.startswith(b"HTTP/1.0 400 Bad Request\r\n"), response
        assert response.endswith(b"\r\n\r\nRequest line has no HTTP version")
        assert server.exchange("GET", "/ok") == (200, b"fine")
        assert server.stderr.read_bytes() == b""


@pytest.mark.parametrize("lane", ["unsafe", "python"])
def test_a_client_that_goes_away_is_not_logged(tmp_path, lane):
    """Each reset connection logged some 30 lines of Python traceback."""
    with _listening(tmp_path, lane, _SERVE_PROGRAM) as server:
        for request in (b"", b"GET /ok", b"GET /ok HTTP/1.1\r\n"):
            with socket.create_connection(("127.0.0.1", server.port)) as conn:
                conn.sendall(request)
                # Closing with a linger time of zero sends a reset.
                conn.setsockopt(
                    socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0)
                )
        assert server.exchange("GET", "/ok") == (200, b"fine")
        assert server.stderr.read_bytes() == b""


def _wait_for_output(path: Path, expected: bytes) -> bytes:
    """What *path* holds once it holds *expected*, or after ten seconds."""
    deadline = time.monotonic() + 10
    while (content := path.read_bytes()) != expected and time.monotonic() < deadline:
        time.sleep(0.05)
    return content


@pytest.mark.parametrize("lane", ["unsafe", "python"])
def test_a_server_writes_its_output_while_it_runs(tmp_path, lane):
    """Not only at exit: a log file would stay empty, and a signal loses it."""
    source = """@untested("server")
func main() -> Unit
  print("starting")
  http_listen(PORT)
end func
"""
    with _listening(tmp_path, lane, source) as server:
        banner = f"starting\nListening on http://127.0.0.1:{server.port}\n".encode()
        assert _wait_for_output(server.stdout, banner) == banner


_PRINTING_HANDLERS = """@untested("handler")
func log(req: HttpRequest) -> HttpResponse
  print("request " + req.path)
  let n = 4 - req.path.length()
  return http_respond(status: 200 / n, headers: [], body: "x")
end func

@untested("server")
func main() -> Unit
  http_route(method: "GET", path: "/ok", handler: log)
  http_route(method: "GET", path: "/bad", handler: log)
  http_listen(PORT)
end func
"""


@pytest.mark.parametrize("lane", ["unsafe", "python"])
def test_what_a_handler_prints_is_written_before_its_response(tmp_path, lane):
    with _listening(tmp_path, lane, _PRINTING_HANDLERS) as server:
        expected = f"Listening on http://127.0.0.1:{server.port}\n".encode()
        for path, status in (("/ok", 200), ("/bad", 500)):
            assert server.exchange("GET", path)[0] == status
            expected += f"request {path}\n".encode()
            assert server.stdout.read_bytes() == expected


@pytest.mark.parametrize("lane", ["unsafe", "python"])
def test_port_zero_announces_the_port_it_got(tmp_path, lane):
    source = "func main() -> Unit\n    http_listen(0)\nend func\n"
    server = subprocess.Popen(
        _serve_command(tmp_path, lane, source),
        cwd=tmp_path,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert server.stdout is not None
        banner = server.stdout.readline()
        assert banner.startswith("Listening on http://127.0.0.1:")
        port = int(banner.rpartition(":")[2])
        socket.create_connection(("127.0.0.1", port), timeout=30).close()
    finally:
        server.kill()
        server.communicate(timeout=30)


@pytest.mark.parametrize("port", [-1, 65536])
@pytest.mark.parametrize("lane", ["unsafe", "python"])
def test_an_impossible_port_is_a_geno_error(tmp_path, lane, port):
    source = f"func main() -> Unit\n    http_listen({port})\nend func\n"
    result = subprocess.run(
        _serve_command(tmp_path, lane, source),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 1
    assert result.stderr.endswith(
        "\nRuntime Error: http_listen: port must be between 0 and 65535\n"
    )


@pytest.mark.parametrize(
    "wait",
    [
        "sleep_ms(60000)",
        'match http_fetch("http://127.0.0.1:PORT/") with\n'
        "        | _ -> ()\n"
        "    end match",
        'match spawn("PYTHON", ["-c", "import time; time.sleep(60)"]) with\n'
        "        | _ -> ()\n"
        "    end match",
        "match stdin_read_all() with\n        | _ -> ()\n    end match",
        "match stdin_each_line(fn(line: String) -> Ok(true)) with\n"
        "        | _ -> ()\n"
        "    end match",
    ],
    ids=["sleep", "http", "process", "stdin", "stdin-lines"],
)
def test_compiled_python_writes_its_output_before_it_waits(tmp_path, wait):
    out = tmp_path / "out"
    with socket.create_server(("127.0.0.1", 0)) as silent, out.open("wb") as stdout:
        wait = wait.replace("PORT", str(silent.getsockname()[1]))
        source = f"""func main() -> Unit
    print("before")
    {wait.replace("PYTHON", Path(sys.executable).as_posix())}
end func
"""
        program = tmp_path / "app.py"
        program.write_text(compile_to_python(source), encoding="utf-8")
        env = {**os.environ, "GENO_HTTP_ALLOW_PRIVATE": "1"}
        env.pop("PYTHONUNBUFFERED", None)
        caps = "print,clock,http,process,stdin"
        process = subprocess.Popen(
            [sys.executable, str(program), "--cap", caps],
            stdin=subprocess.PIPE,
            stdout=stdout,
            stderr=subprocess.PIPE,
            env=env,
        )
        try:
            assert _wait_for_output(out, b"before\n") == b"before\n"
            assert process.poll() is None, process.communicate()[1]
        finally:
            process.kill()
            process.communicate()
