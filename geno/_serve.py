"""
Runtime callback installers for interpreter capabilities.

These functions install real I/O, HTTP, process, and server builtins
onto an interpreter instance when the corresponding ``--cap`` flags
are enabled at the CLI.

Extracted from ``__main__.py`` to keep the CLI module focused on
argument parsing and dispatch.
"""

import io
import logging
import os
import re
import sys
from collections.abc import Callable, Iterable
from typing import Any, cast

logger = logging.getLogger(__name__)


def _checked_callback_result(interpreter, value: Any) -> Any:
    interpreter._check_collection_limits([value], None)
    return value


def _time_left(interpreter: Any, longest: float) -> float:
    """How long a host call may block: *longest*, or less near the run's deadline.

    Raises the run's own timeout error once the deadline has passed.
    """
    import time

    interpreter._check_timeout()
    deadline = interpreter._deadline
    if deadline is None:
        return longest
    # A socket takes 0 for "do not block".
    return max(min(longest, deadline - time.perf_counter()), 0.001)


def _call_within_deadline(interpreter: Any, call: Callable[[], Any]) -> Any:
    """*call*'s result, waiting for it no longer than the run may take.

    *call* runs in a thread of its own, which is left behind at the deadline:
    nothing can interrupt the open of a FIFO that has no other end.
    """
    import queue
    import threading

    outcomes: queue.SimpleQueue[tuple[Any, Exception | None]] = queue.SimpleQueue()

    def _work() -> None:
        try:
            outcomes.put((call(), None))
        except (OSError, ValueError) as error:
            outcomes.put((None, error))

    threading.Thread(target=_work, daemon=True).start()
    while True:
        try:
            value, error = outcomes.get(timeout=_time_left(interpreter, 60.0))
        except queue.Empty:
            continue
        if error is not None:
            raise error
        return value


class _DeadlineFile(io.RawIOBase):
    """An open FIFO or device whose reads and writes end with the run's deadline."""

    def __init__(self, interpreter: Any, raw: Any) -> None:
        self._interpreter = interpreter
        self._raw = raw

    def readable(self) -> bool:
        return bool(self._raw.readable())

    def writable(self) -> bool:
        return bool(self._raw.writable())

    def readinto(self, buffer: Any) -> int:
        size = len(buffer)
        data = _call_within_deadline(self._interpreter, lambda: self._raw.read(size))
        buffer[: len(data)] = data
        return len(data)

    def write(self, data: Any) -> int:
        content = bytes(data)
        return cast(
            int,
            _call_within_deadline(self._interpreter, lambda: self._raw.write(content)),
        )

    def close(self) -> None:
        self._raw.close()
        super().close()


def _open_within_deadline(interpreter: Any, path: str, mode: str) -> Any:
    """``open(path, mode)`` for a binary *mode*, bounded by the run's deadline.

    Opening, reading and writing a FIFO or a device can wait without end.
    """
    import os
    import stat

    try:
        regular = stat.S_ISREG(os.stat(path).st_mode)
    except OSError:
        regular = True  # Missing, so a write creates it and a read reports it.
    if regular or interpreter._deadline is None:
        return open(path, mode)
    raw = _call_within_deadline(interpreter, lambda: io.FileIO(path, mode))
    handle: Any = _DeadlineFile(interpreter, raw)
    if "r" in mode:
        return io.BufferedReader(handle)
    return io.BufferedWriter(handle)


class _DeadlineSocketReader(io.RawIOBase):
    """A response's socket stream; *timeout* gives the limit of its next read."""

    def __init__(self, raw: Any, sock: Any, timeout: Callable[[], float]) -> None:
        self._raw = raw
        self._sock = sock
        self._timeout = timeout

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> Any:
        self._sock.settimeout(self._timeout())
        return self._raw.readinto(buffer)

    def close(self) -> None:
        self._raw.close()
        super().close()


def _env_truthy(name: str) -> bool:
    import os

    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _roots_from_env(name: str):
    import os

    raw = os.environ.get(name)
    if raw is None:
        return None
    return [item for item in raw.split(os.pathsep) if item]


def _resolve_fs_roots(roots: Iterable[str] | None) -> list[str]:
    import os

    raw_roots = list(roots) if roots is not None else _roots_from_env("GENO_FS_ROOTS")
    if not raw_roots:
        raw_roots = [os.getcwd()]
    return [os.path.realpath(os.fspath(root)) for root in raw_roots]


def _is_under_root(path: str, root: str) -> bool:
    import os

    try:
        return os.path.commonpath([root, path]) == root
    except ValueError:
        return False


def _resolve_scoped_path(
    path,
    fn_name: str,
    roots: list[str],
    *,
    allow_absolute_paths: bool,
) -> str:
    import os

    if not isinstance(path, str):
        raise RuntimeError(f"{fn_name}: path must be String")
    if os.path.isabs(path):
        if not allow_absolute_paths:
            raise RuntimeError(f"{fn_name}: absolute paths are not allowed")
        resolved = os.path.realpath(path)
        if any(_is_under_root(resolved, root) for root in roots):
            return resolved
        raise RuntimeError(f"{fn_name}: path escapes configured filesystem roots")

    for root in roots:
        resolved = os.path.realpath(os.path.join(root, path))
        if _is_under_root(resolved, root):
            return resolved
    raise RuntimeError(f"{fn_name}: path escapes configured filesystem roots")


def _resolve_scoped_lstat_path(
    path: Any,
    fn_name: str,
    roots: list[str],
    *,
    allow_absolute_paths: bool,
) -> str:
    """Resolve parent components while preserving the final path component."""
    import os

    if not isinstance(path, str):
        raise RuntimeError(f"{fn_name}: path must be String")

    def resolve_parent(parent: str) -> str:
        absolute = parent
        drive, tail = os.path.splitdrive(absolute)
        if os.path.altsep:
            tail = tail.replace(os.path.altsep, os.path.sep)
        current = drive + os.path.sep if tail.startswith(os.path.sep) else drive
        for component in tail.split(os.path.sep):
            if not component or component == ".":
                continue
            if component == "..":
                current = os.path.dirname(current)
            else:
                current = os.path.realpath(os.path.join(current, component))
        return current

    def resolve_candidate(candidate: str) -> str:
        parent, name = os.path.split(candidate)
        if not name:
            return resolve_parent(candidate)
        return os.path.normpath(os.path.join(resolve_parent(parent), name))

    if os.path.isabs(path):
        if not allow_absolute_paths:
            raise RuntimeError(f"{fn_name}: absolute paths are not allowed")
        resolved = resolve_candidate(path)
        if any(_is_under_root(resolved, root) for root in roots):
            return resolved
        raise RuntimeError(f"{fn_name}: path escapes configured filesystem roots")

    for root in roots:
        resolved = resolve_candidate(os.path.join(root, path))
        if _is_under_root(resolved, root):
            return resolved
    raise RuntimeError(f"{fn_name}: path escapes configured filesystem roots")


def _read_limited_utf8_stream(interpreter, reader, fn_name: str) -> str:
    import codecs

    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    parts: list[str] = []
    total = 0
    while True:
        interpreter._check_timeout()
        chunk = reader.read(8192)
        if not chunk:
            break
        text = decoder.decode(chunk)
        if not text:
            continue
        total += len(text)
        interpreter._check_collection_size("String", total, None)
        parts.append(text)
    tail = decoder.decode(b"", final=True)
    if tail:
        total += len(tail)
        interpreter._check_collection_size("String", total, None)
        parts.append(tail)
    return "".join(parts)


def _read_limited_text_stream(interpreter, reader, fn_name: str) -> str:
    parts: list[str] = []
    total = 0
    while True:
        interpreter._check_timeout()
        text = reader.read(8192)
        if not text:
            break
        total += len(text)
        interpreter._check_collection_size("String", total, None)
        parts.append(text)
    return "".join(parts)


def _read_limited_bytes_stream(interpreter: Any, reader: Any, fn_name: str) -> bytes:
    parts: list[bytes] = []
    total = 0
    while True:
        interpreter._check_timeout()
        chunk = reader.read(8192)
        if not chunk:
            break
        total += len(chunk)
        interpreter._check_collection_size("Bytes", total, None)
        parts.append(chunk)
    return b"".join(parts)


def _stream_limited_text_lines(
    interpreter: Any, reader: Any, callback: Any, fn_name: str
) -> Any:
    from .values import ConstructorValue, GenoRuntimeError

    limit = interpreter.sandbox_config.max_collection_size
    while True:
        try:
            raw_line = reader.readline(limit + 2)
        except (OSError, RuntimeError, ValueError) as exc:
            return ConstructorValue("Err", {"error": str(exc)})
        if not raw_line:
            break
        if raw_line.endswith("\r\n"):
            line = raw_line[:-2]
        elif raw_line.endswith("\n") or raw_line.endswith("\r"):
            line = raw_line[:-1]
        else:
            line = raw_line
        interpreter._check_collection_size("String", len(line), None)
        outcome = interpreter._call_function(callback, [line])
        if isinstance(outcome, ConstructorValue) and outcome.constructor == "Ok":
            if outcome.fields.get("value") is False:
                break
        elif isinstance(outcome, ConstructorValue) and outcome.constructor == "Err":
            return outcome
        else:
            raise GenoRuntimeError(
                f"{fn_name}: callback must return Result[Bool, String]"
            )
    return ConstructorValue("Ok", {"value": None})


def _stream_limited_bytes_chunks(
    interpreter: Any,
    reader: Any,
    chunk_size: int,
    callback: Any,
    fn_name: str,
) -> Any:
    from .values import ConstructorValue, GenoRuntimeError

    while True:
        try:
            chunk = reader.read(chunk_size)
        except (OSError, RuntimeError, ValueError) as exc:
            return ConstructorValue("Err", {"error": str(exc)})
        if not chunk:
            break
        interpreter._check_collection_size("Bytes", len(chunk), None)
        outcome = interpreter._call_function(callback, [chunk])
        if isinstance(outcome, ConstructorValue) and outcome.constructor == "Ok":
            if outcome.fields.get("value") is False:
                break
        elif isinstance(outcome, ConstructorValue) and outcome.constructor == "Err":
            return outcome
        else:
            raise GenoRuntimeError(
                f"{fn_name}: callback must return Result[Bool, String]"
            )
    return ConstructorValue("Ok", {"value": None})


def _normalized_http_url(url: str, fn_name: str) -> str:
    """Check *url* and return it as it is requested: as Node's URL parser writes it.

    Surrounding blanks, line breaks and the fragment are dropped, dot segments
    are resolved, and characters a request line cannot carry are
    percent-encoded. ``%`` escapes stay as they are.
    """
    from urllib.parse import quote, urlsplit

    text = re.sub(r"[\t\r\n]", "", url.strip(bytes(range(33)).decode()))
    text = text.split("#", 1)[0]
    scheme_match = re.match(r"([A-Za-z][A-Za-z0-9+.-]*):", text)
    scheme = scheme_match.group(1).lower() if scheme_match else ""
    if scheme not in ("http", "https"):
        raise RuntimeError(
            f"{fn_name}: scheme '{scheme}' is not allowed, only http and https"
        )
    target = re.fullmatch(
        r"[/\\]{2}([^/\\?]+)([^?]*)(.*)", text[len(scheme) + 1 :], re.DOTALL
    )
    if target is None:
        raise RuntimeError(f"{fn_name}: URL must include a hostname")
    authority, path, query = target.groups()
    if "@" in authority:
        raise RuntimeError(
            f"{fn_name}: URL must not include credentials, use an Authorization header"
        )
    # urllib decodes escapes in a host, which would undo the checks below; only
    # an IPv6 zone may have one.
    if re.search(r"[\x00-\x20\x7f]|^(?!\[).*%", authority):
        raise RuntimeError(f"{fn_name}: invalid host in URL")
    parsed = urlsplit(f"{scheme}://{authority}")
    try:
        _ = parsed.port
    except ValueError as exc:
        raise RuntimeError(f"{fn_name}: invalid port in URL") from exc
    if not parsed.hostname:
        raise RuntimeError(f"{fn_name}: URL must include a hostname")

    segments: list[str] = []
    dots = ""
    for segment in path.replace("\\", "/").split("/")[1:]:
        dots = segment.lower().replace("%2e", ".")
        if dots == "..":
            del segments[-1:]
        elif dots != ".":
            segments.append(segment)
    if dots in {".", ".."}:
        segments.append("")
    safe = "!$%&()*+,/:;=@[]^|"
    path = "/" + quote("/".join(segments), safe=safe + "'")
    return f"{scheme}://{authority}{path}{quote(query, safe=safe + '?`{}' + chr(92))}"


def _validate_http_target(
    url: str,
    fn_name: str,
    *,
    allow_private_networks: bool,
) -> None:
    from urllib.parse import urlsplit

    parsed = urlsplit(_normalized_http_url(url, fn_name))
    if allow_private_networks:
        return

    _resolve_validated_http_addresses(
        parsed.hostname or "",
        parsed.port or (443 if parsed.scheme == "https" else 80),
        fn_name,
        allow_private_networks=allow_private_networks,
    )


def _is_public_http_ipv4(address: Any) -> bool:
    """Use a version-stable denylist for IANA special-purpose IPv4 space."""
    import ipaddress

    denied = (
        "0.0.0.0/8",
        "10.0.0.0/8",
        "100.64.0.0/10",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "172.16.0.0/12",
        "192.0.0.0/24",
        "192.0.2.0/24",
        "192.88.99.0/24",
        "192.168.0.0/16",
        "198.18.0.0/15",
        "198.51.100.0/24",
        "203.0.113.0/24",
        "224.0.0.0/4",
        "240.0.0.0/4",
    )
    return not any(address in ipaddress.IPv4Network(network) for network in denied)


def _is_public_native_http_ipv6(address: Any) -> bool:
    """Reject native IPv6 special-use space consistently on Python 3.10-3.13."""
    import ipaddress

    denied = (
        "::/128",
        "::1/128",
        "100::/64",
        "5f00::/16",
        "2001::/23",
        "2001:20::/28",
        "2001:30::/28",
        "2001:db8::/32",
        "3fff::/20",
        "fc00::/7",
        "fe80::/10",
        "fec0::/10",
        "ff00::/8",
    )
    return not any(address in ipaddress.IPv6Network(network) for network in denied)


def _validate_http_address(
    host: str,
    fn_name: str,
    *,
    allow_private_networks: bool,
) -> None:
    if allow_private_networks:
        return
    import ipaddress

    try:
        address = ipaddress.ip_address(host)
    except ValueError as exc:
        raise RuntimeError(
            f"{fn_name}: cannot validate resolved host {host!r}"
        ) from exc

    embedded_ipv4: list[Any] = []
    if isinstance(address, ipaddress.IPv6Address):
        local_nat64 = ipaddress.IPv6Network("64:ff9b:1::/48")
        ipv4_translated = ipaddress.IPv6Network("::ffff:0:0:0/96")
        well_known_nat64 = ipaddress.IPv6Network("64:ff9b::/96")
        if address in local_nat64 or address.teredo is not None:
            raise RuntimeError(f"{fn_name}: non-public network targets are not allowed")
        if address.ipv4_mapped is not None:
            embedded_ipv4.append(address.ipv4_mapped)
        if address.packed[:12] == bytes(12):
            embedded_ipv4.append(ipaddress.IPv4Address(address.packed[-4:]))
        if address.sixtofour is not None:
            embedded_ipv4.append(address.sixtofour)
        if address in well_known_nat64:
            embedded_ipv4.append(ipaddress.IPv4Address(address.packed[-4:]))
        if address in ipv4_translated:
            embedded_ipv4.append(ipaddress.IPv4Address(address.packed[-4:]))

    if embedded_ipv4:
        if any(not _is_public_http_ipv4(item) for item in embedded_ipv4):
            raise RuntimeError(f"{fn_name}: non-public network targets are not allowed")
        return

    if isinstance(address, ipaddress.IPv4Address):
        public = _is_public_http_ipv4(address)
    else:
        public = _is_public_native_http_ipv6(address)
    if not public:
        raise RuntimeError(f"{fn_name}: non-public network targets are not allowed")


def _http_origin(url: str) -> tuple[str, str, int | None]:
    from urllib.parse import urlparse

    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    default_port = 443 if scheme == "https" else 80 if scheme == "http" else None
    return (
        scheme,
        (parsed.hostname or "").lower().rstrip("."),
        parsed.port or default_port,
    )


def _strip_cross_origin_redirect_headers(
    source_url: str, target_url: str, redirected_request: Any
) -> None:
    if _http_origin(source_url) == _http_origin(target_url):
        return
    redirected_request.headers.clear()
    redirected_request.unredirected_hdrs.clear()


def _resolve_validated_http_addresses(
    hostname: str,
    port: int,
    fn_name: str,
    *,
    allow_private_networks: bool,
) -> list[Any]:
    import socket

    try:
        infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise RuntimeError(f"{fn_name}: cannot resolve host {hostname!r}") from exc
    for info in infos:
        resolved_host = info[4][0]
        if not isinstance(resolved_host, str):
            raise RuntimeError(f"{fn_name}: cannot validate resolved host")
        _validate_http_address(
            resolved_host,
            fn_name,
            allow_private_networks=allow_private_networks,
        )
    return infos


def _create_validated_http_connection(
    hostname: str,
    port: int,
    timeout: Callable[[], Any],
    source_address: Any,
    fn_name: str,
    *,
    allow_private_networks: bool,
) -> Any:
    import socket

    infos = _resolve_validated_http_addresses(
        hostname,
        port,
        fn_name,
        allow_private_networks=allow_private_networks,
    )
    last_error = None
    for family, socktype, proto, _canonname, sockaddr in infos:
        sock = socket.socket(family, socktype, proto)
        try:
            sock.settimeout(timeout())
            if source_address:
                sock.bind(source_address)
            sock.connect(sockaddr)
            return sock
        except OSError as exc:
            last_error = exc
            sock.close()
    if last_error is not None:
        raise last_error
    raise OSError(f"{fn_name}: cannot resolve host {hostname!r}")


def _resolve_executable_allowlist(allowed_executables: Iterable[str] | None):
    import os

    raw = (
        list(allowed_executables)
        if allowed_executables is not None
        else _roots_from_env("GENO_PROCESS_EXECUTABLES")
    )
    if raw is None:
        return None
    return {os.path.realpath(os.fspath(path)) for path in raw}


def _validate_process_argv(
    argv,
    fn_name: str,
    *,
    process_env,
    allow_path_search: bool,
    allowed_executables: set[str] | None,
):
    import os
    import shutil

    if not argv:
        return None, f"{fn_name}: command must not be empty"
    program = argv[0]
    if not isinstance(program, str):
        return None, f"{fn_name}: program must be String"
    if not allow_path_search and not os.path.isabs(program):
        return None, f"{fn_name}: executable must be an absolute path"

    resolved = program
    if os.path.isabs(program):
        resolved = os.path.realpath(program)
    elif allow_path_search:
        path_env = None if process_env is None else process_env.get("PATH")
        found = shutil.which(program, path=path_env)
        if found is None:
            return None, f"{fn_name}: executable not found: {program}"
        resolved = os.path.realpath(found)

    if allowed_executables is not None and resolved not in allowed_executables:
        return None, f"{fn_name}: executable is not in the configured allowlist"
    return [resolved, *argv[1:]], None


def file_kind_name(mode: int) -> str:
    """Classify a stat mode as ``"file"``, ``"directory"``, ``"symlink"`` or ``"other"``.

    The isolated ``geno run`` facade (``geno.isolated_host.IsolatedFs``) uses
    this too, so the worker's runtime prelude receives an already-classified
    kind and never needs the ``stat`` module itself.
    """
    import stat

    if stat.S_ISREG(mode):
        return "file"
    if stat.S_ISDIR(mode):
        return "directory"
    if stat.S_ISLNK(mode):
        return "symlink"
    return "other"


_FILE_KIND_CONSTRUCTORS = {
    "file": "FileKindFile",
    "directory": "FileKindDirectory",
    "symlink": "FileKindSymlink",
    "other": "FileKindOther",
}


def _metadata_value_from_parts(
    kind: str, size: int, mtime_ns: int, fn_name: str
) -> Any:
    """Build the interpreter's ``FileMetadata`` from a classified stat result.

    *kind* is a :func:`file_kind_name` result. Sizes and times outside
    JavaScript's safe integer range are rejected, as on every backend.
    """
    from .values import ConstructorValue

    kind_name = _FILE_KIND_CONSTRUCTORS[kind]
    modified_ms = mtime_ns // 1_000_000
    max_safe_int = 2**53 - 1
    if not (-max_safe_int <= size <= max_safe_int):
        raise RuntimeError(f"{fn_name} size exceeds JavaScript safe integer range")
    if not (-max_safe_int <= modified_ms <= max_safe_int):
        raise RuntimeError(
            f"{fn_name} modified_ms exceeds JavaScript safe integer range"
        )
    return ConstructorValue(
        "FileMetadata",
        {
            "kind": ConstructorValue(kind_name, {}),
            "size": size,
            "modified_ms": modified_ms,
        },
    )


# `explicit_fs_roots` reads GENO_FS_ROOTS itself unless told otherwise.
_ROOTS_FROM_ENVIRON: Any = object()


def explicit_fs_roots(
    filename: str,
    project_root: Any,
    program_args: list[str] | None,
    *,
    configured_roots: Any = _ROOTS_FROM_ENVIRON,
) -> list[str]:
    """Honor configured roots, otherwise grant the CLI's explicit input scope.

    ``--unsafe`` reads the configured roots from ``GENO_FS_ROOTS`` here. The
    isolated worker passes *configured_roots* instead: the parent's split of
    that variable from the trusted run policy, or ``None`` when it was unset.
    """
    if configured_roots is _ROOTS_FROM_ENVIRON:
        raw_roots = os.environ.get("GENO_FS_ROOTS")
        configured_roots = (
            None
            if raw_roots is None
            else [root for root in raw_roots.split(os.pathsep) if root]
        )
    if configured_roots is not None:
        roots = list(configured_roots)
        if not roots:
            raise RuntimeError(
                "GENO_FS_ROOTS must contain at least one filesystem root"
            )
        return roots

    roots = [os.getcwd(), os.path.dirname(os.path.abspath(filename))]
    if project_root is not None:
        roots.append(os.fspath(project_root))

    for arg in program_args or []:
        if not isinstance(arg, str) or "\x00" in arg:
            continue
        if os.path.isabs(arg):
            candidate = os.path.realpath(arg)
        elif os.sep in arg or (os.altsep and os.altsep in arg):
            candidate = os.path.realpath(os.path.abspath(arg))
        else:
            continue
        roots.append(
            candidate if os.path.isdir(candidate) else os.path.dirname(candidate)
        )
    return roots


def install_fs_callbacks(
    interpreter,
    *,
    roots: Iterable[str] | None = None,
    allow_absolute_paths: bool | None = None,
    allow_write: bool | None = None,
):
    """Install real file I/O callbacks on an interpreter instance."""
    import os

    from .values import BuiltinFunction, ConstructorValue

    fs_roots = _resolve_fs_roots(roots)
    absolute_ok = (
        _env_truthy("GENO_FS_ALLOW_ABSOLUTE")
        if allow_absolute_paths is None
        else allow_absolute_paths
    )
    writes_ok = (
        not _env_truthy("GENO_FS_READ_ONLY") if allow_write is None else allow_write
    )

    def _fs_read_text(path):
        try:
            path = _resolve_scoped_path(
                path, "fs_read_text", fs_roots, allow_absolute_paths=absolute_ok
            )
            with io.TextIOWrapper(
                _open_within_deadline(interpreter, path, "rb"), encoding="utf-8"
            ) as f:
                result = _read_limited_text_stream(interpreter, f, "fs_read_text")
        except (OSError, RuntimeError, ValueError) as e:
            return ConstructorValue("Err", {"error": str(e)})
        return _checked_callback_result(
            interpreter, ConstructorValue("Ok", {"value": result})
        )

    def _fs_write_text(path, content):
        if not writes_ok:
            raise RuntimeError("fs_write_text: filesystem writes are not allowed")
        try:
            path = _resolve_scoped_path(
                path, "fs_write_text", fs_roots, allow_absolute_paths=absolute_ok
            )
            # Opening the file truncates it, so text UTF-8 cannot encode fails first.
            data = content.replace("\n", os.linesep).encode("utf-8")
            with _open_within_deadline(interpreter, path, "wb") as f:
                f.write(data)
        except (OSError, RuntimeError, ValueError) as e:
            return ConstructorValue("Err", {"error": str(e)})
        return ConstructorValue("Ok", {"value": None})

    def _fs_read_bytes(path: Any) -> Any:
        try:
            resolved = _resolve_scoped_path(
                path, "fs_read_bytes", fs_roots, allow_absolute_paths=absolute_ok
            )
            with _open_within_deadline(interpreter, resolved, "rb") as f:
                result = _read_limited_bytes_stream(interpreter, f, "fs_read_bytes")
        except (OSError, RuntimeError, ValueError) as e:
            return ConstructorValue("Err", {"error": str(e)})
        return _checked_callback_result(
            interpreter, ConstructorValue("Ok", {"value": result})
        )

    def _fs_write_bytes(path: Any, content: Any) -> Any:
        if not writes_ok:
            raise RuntimeError("fs_write_bytes: filesystem writes are not allowed")
        if not isinstance(content, bytes):
            return ConstructorValue(
                "Err", {"error": "fs_write_bytes: content must be Bytes"}
            )
        try:
            resolved = _resolve_scoped_path(
                path, "fs_write_bytes", fs_roots, allow_absolute_paths=absolute_ok
            )
            with _open_within_deadline(interpreter, resolved, "wb") as f:
                f.write(content)
        except (OSError, RuntimeError, ValueError) as e:
            return ConstructorValue("Err", {"error": str(e)})
        return ConstructorValue("Ok", {"value": None})

    def _fs_each_line(path: Any, callback: Any) -> Any:
        try:
            resolved = _resolve_scoped_path(
                path, "fs_each_line", fs_roots, allow_absolute_paths=absolute_ok
            )
        except (OSError, RuntimeError, ValueError) as e:
            return ConstructorValue("Err", {"error": str(e)})
        try:
            with io.TextIOWrapper(
                _open_within_deadline(interpreter, resolved, "rb"), encoding="utf-8"
            ) as handle:
                return _stream_limited_text_lines(
                    interpreter, handle, callback, "fs_each_line"
                )
        except OSError as e:
            return ConstructorValue("Err", {"error": str(e)})

    def _fs_each_chunk(path: Any, chunk_size: Any, callback: Any) -> Any:
        if isinstance(chunk_size, bool) or not isinstance(chunk_size, int):
            return ConstructorValue(
                "Err", {"error": "fs_each_chunk: chunk_size must be Int"}
            )
        if chunk_size <= 0:
            return ConstructorValue(
                "Err", {"error": "fs_each_chunk: chunk_size must be positive"}
            )
        interpreter._check_collection_size("Bytes", chunk_size, None)
        try:
            resolved = _resolve_scoped_path(
                path, "fs_each_chunk", fs_roots, allow_absolute_paths=absolute_ok
            )
        except (OSError, RuntimeError, ValueError) as e:
            return ConstructorValue("Err", {"error": str(e)})
        try:
            with _open_within_deadline(interpreter, resolved, "rb") as handle:
                return _stream_limited_bytes_chunks(
                    interpreter, handle, chunk_size, callback, "fs_each_chunk"
                )
        except OSError as e:
            return ConstructorValue("Err", {"error": str(e)})

    def _fs_list_dir(path):
        try:
            path = _resolve_scoped_path(
                path, "fs_list_dir", fs_roots, allow_absolute_paths=absolute_ok
            )
            entries = sorted(os.listdir(path))
            result = ConstructorValue("Ok", {"value": entries})
            return _checked_callback_result(interpreter, result)
        except (OSError, RuntimeError, ValueError) as e:
            return ConstructorValue("Err", {"error": str(e)})

    def _fs_exists(path):
        try:
            path = _resolve_scoped_path(
                path, "fs_exists", fs_roots, allow_absolute_paths=absolute_ok
            )
            return os.path.exists(path)
        except ValueError:
            # No file has a name with a NUL or an unpaired surrogate in it.
            return False

    def _metadata_value(stat_result: Any, fn_name: str) -> Any:
        return _metadata_value_from_parts(
            file_kind_name(stat_result.st_mode),
            stat_result.st_size,
            stat_result.st_mtime_ns,
            fn_name,
        )

    def _fs_metadata(path: Any) -> Any:
        try:
            resolved = _resolve_scoped_path(
                path, "fs_metadata", fs_roots, allow_absolute_paths=absolute_ok
            )
            stat_result = os.stat(resolved)
        except (OSError, RuntimeError, ValueError) as exc:
            return ConstructorValue("Err", {"error": str(exc)})
        result = ConstructorValue(
            "Ok", {"value": _metadata_value(stat_result, "fs_metadata")}
        )
        return _checked_callback_result(interpreter, result)

    def _fs_symlink_metadata(path: Any) -> Any:
        try:
            resolved = _resolve_scoped_lstat_path(
                path,
                "fs_symlink_metadata",
                fs_roots,
                allow_absolute_paths=absolute_ok,
            )
            stat_result = os.lstat(resolved)
        except (OSError, RuntimeError, ValueError) as exc:
            return ConstructorValue("Err", {"error": str(exc)})
        result = ConstructorValue(
            "Ok",
            {"value": _metadata_value(stat_result, "fs_symlink_metadata")},
        )
        return _checked_callback_result(interpreter, result)

    def _fs_canonicalize(path: Any) -> Any:
        try:
            resolved = _resolve_scoped_path(
                path, "fs_canonicalize", fs_roots, allow_absolute_paths=absolute_ok
            )
            if not os.path.exists(resolved):
                raise FileNotFoundError(f"fs_canonicalize: path does not exist: {path}")
        except (OSError, RuntimeError, ValueError) as exc:
            return ConstructorValue("Err", {"error": str(exc)})
        result = ConstructorValue("Ok", {"value": resolved.replace("\\", "/")})
        return _checked_callback_result(interpreter, result)

    interpreter.global_env.bind(
        "fs_read_text", BuiltinFunction("fs_read_text", _fs_read_text, 1, ["path"])
    )
    interpreter.global_env.bind(
        "fs_write_text",
        BuiltinFunction("fs_write_text", _fs_write_text, 2, ["path", "content"]),
    )
    interpreter.global_env.bind(
        "fs_read_bytes",
        BuiltinFunction("fs_read_bytes", _fs_read_bytes, 1, ["path"]),
    )
    interpreter.global_env.bind(
        "fs_write_bytes",
        BuiltinFunction("fs_write_bytes", _fs_write_bytes, 2, ["path", "content"]),
    )
    interpreter.global_env.bind(
        "fs_each_line",
        BuiltinFunction("fs_each_line", _fs_each_line, 2, ["path", "callback"]),
    )
    interpreter.global_env.bind(
        "fs_each_chunk",
        BuiltinFunction(
            "fs_each_chunk", _fs_each_chunk, 3, ["path", "chunk_size", "callback"]
        ),
    )
    interpreter.global_env.bind(
        "fs_list_dir", BuiltinFunction("fs_list_dir", _fs_list_dir, 1, ["path"])
    )
    interpreter.global_env.bind(
        "fs_exists", BuiltinFunction("fs_exists", _fs_exists, 1, ["path"])
    )
    interpreter.global_env.bind(
        "fs_metadata", BuiltinFunction("fs_metadata", _fs_metadata, 1, ["path"])
    )
    interpreter.global_env.bind(
        "fs_symlink_metadata",
        BuiltinFunction("fs_symlink_metadata", _fs_symlink_metadata, 1, ["path"]),
    )
    interpreter.global_env.bind(
        "fs_canonicalize",
        BuiltinFunction("fs_canonicalize", _fs_canonicalize, 1, ["path"]),
    )


# The per-operation timeout of an outgoing HTTP request: each connection
# attempt (one per redirect hop) and each blocking socket operation. The
# isolated `geno run` lane also bounds it by the time the run has left.
HTTP_REQUEST_TIMEOUT_SECONDS = 30.0


def _default_http_timeout() -> float:
    return HTTP_REQUEST_TIMEOUT_SECONDS


def _checked_http_request_parts(
    method: str, headers: Any, fn_name: str
) -> list[tuple[str, str]]:
    """The header pairs, unless one or the method would malform the request."""
    if not _HEADER_NAME_RE.fullmatch(method):
        raise ValueError(f"{fn_name}: invalid HTTP method '{method}'")
    if method == "CONNECT":
        raise ValueError(f"{fn_name}: HTTP method 'CONNECT' is not supported")
    pairs = []
    for name, value in headers:
        if not _HEADER_NAME_RE.fullmatch(name):
            raise ValueError(f"{fn_name}: invalid header name '{name}'")
        if not _HEADER_VALUE_RE.fullmatch(value):
            raise ValueError(f"{fn_name}: invalid value for header '{name}'")
        pairs.append((name, value))
    return pairs


def _write_http_request(
    connection: Any,
    method: str,
    target: str,
    headers: list[tuple[str, str]],
    data: bytes | None,
) -> None:
    """Write one request with exactly the caller's header pairs, in order.

    urllib keeps one value per name and adds a form ``Content-Type``.
    """
    import sys

    given = {name.lower(): value.lower() for name, value in headers}
    connection.putrequest(
        method,
        target,
        skip_host="host" in given,
        skip_accept_encoding="accept-encoding" in given,
    )
    for name, value in headers:
        connection.putheader(name, value)
    if data is not None and not {"content-length", "transfer-encoding"} & set(given):
        connection.putheader("Content-Length", str(len(data)))
    if "user-agent" not in given:
        version = f"{sys.version_info[0]}.{sys.version_info[1]}"
        connection.putheader("User-Agent", f"Python-urllib/{version}")
    if "connection" not in given:
        connection.putheader("Connection", "close")
    connection.endheaders(
        data, encode_chunked="chunked" in given.get("transfer-encoding", "")
    )


class _HttpHeadLines:
    """The stream of a response while ``http.client`` reads its head.

    ``http.client`` drops every header after a line it cannot parse and takes a
    bare CR for a line end, which can lose the length of the body.
    """

    def __init__(self, stream: Any) -> None:
        self.stream = stream
        self._line_number = 0

    def close(self) -> None:
        self.stream.close()

    def readline(self, limit: int) -> bytes:
        from http.client import HTTPException

        line = cast(bytes, self.stream.readline(limit))
        self._line_number += 1
        if len(line) == limit or (not line and self._line_number == 1):
            return line  # http.client refuses both.
        if not line.endswith(b"\n"):
            raise HTTPException("incomplete headers")
        text = line[:-1].removesuffix(b"\r").decode("latin-1")
        valid = bool(_HEADER_VALUE_RE.fullmatch(text))
        if self._line_number == 1:
            # http.client checks the fields of the status line, and Node lets the
            # reason phrase contain any character but a line end.
            valid = "\r" not in text
        elif not text:
            self._line_number = 0  # Another head follows an interim response.
        elif text[0] in " \t":
            valid = valid and self._line_number > 2  # Folds the line before it.
        else:
            name, colon, _ = text.partition(":")
            named = colon and _HEADER_NAME_RE.fullmatch(name)
            valid = valid and bool(named)
        if not valid:
            raise HTTPException("malformed header line")
        return line


class _HttpResponseReader:
    """A received response whose read failures the builtins return as ``Err``.

    ``http.client`` raises its own exception type for a malformed body and
    reports a body shorter than its Content-Length as a normal end.
    """

    def __init__(self, response: Any, fn_name: str) -> None:
        self._response = response
        self._fn_name = fn_name
        self.status = response.status

    def getheaders(self) -> Any:
        return self._response.getheaders()

    def read(self, size: int = -1) -> bytes:
        from http.client import HTTPException

        try:
            chunk = cast(bytes, self._response.read(size))
        except HTTPException as exc:
            raise RuntimeError(f"{self._fn_name}: incomplete response body") from exc
        if not chunk and size and getattr(self._response, "length", None):
            raise RuntimeError(f"{self._fn_name}: incomplete response body")
        return chunk

    def __enter__(self) -> "_HttpResponseReader":
        self._response.__enter__()
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self._response.__exit__(*exc_info)


def _open_validated_http_request(
    req: Any,
    fn_name: str,
    *,
    allow_private_networks: bool,
    timeout: Callable[[], float] = _default_http_timeout,
    read_timeout: Callable[[], float] | None = None,
) -> Any:
    """Open *req* through the validated client and return the response.

    Every connection, including each redirect hop's, resolves and validates
    its destination and connects only to the validated addresses
    (``_create_validated_http_connection``); every redirect target passes the
    same scheme and destination checks, at most ten redirects are followed,
    and caller headers are dropped across origins. ``ProxyHandler({})`` keeps
    proxy variables from routing a request anywhere else, and TLS keeps its
    certificate and hostname checks. *timeout* returns the longest the next
    connection attempt may take; it is called again for every hop, so a
    caller can bound each hop by the time it has left. *read_timeout*, when
    given, is called again for every read and write, so a server that keeps
    sending a few bytes cannot outlast that time either. ``HTTPError`` (a
    response with an error status) propagates to the caller.
    """
    import http.client
    import ssl
    import time
    from urllib.parse import urljoin
    from urllib.request import (
        HTTPHandler,
        HTTPRedirectHandler,
        HTTPSHandler,
        ProxyHandler,
        build_opener,
    )

    def _connection_timeout(current: Any) -> Any:
        bound = timeout()
        if isinstance(current, (int, float)) and not isinstance(current, bool):
            return min(current, bound)
        return bound

    class _FinalResponse(http.client.HTTPResponse):
        """Skips interim (1xx) responses; ``http.client`` skips only 100."""

        def __init__(self, sock: Any, *args: Any, **kwargs: Any) -> None:
            super().__init__(sock, *args, **kwargs)
            self._interim_seconds = sock.gettimeout()
            if read_timeout is not None:
                stream = cast(Any, self.fp).detach()
                self.fp = io.BufferedReader(
                    cast(Any, _DeadlineSocketReader(stream, sock, read_timeout))
                )

        def _read_status(self) -> Any:
            started = time.monotonic()
            for _ in range(101):
                status_line = cast(Any, super())._read_status()
                if status_line[1] == 101 or status_line[1] >= 200:
                    return status_line
                http.client.parse_headers(self.fp)
                # The socket timeout restarts with every read.
                if time.monotonic() - started > self._interim_seconds:
                    raise TimeoutError("timed out")
            raise RuntimeError(f"{fn_name}: too many interim responses")

        def begin(self) -> None:
            stream = self.fp
            self.fp: Any = _HttpHeadLines(stream)
            try:
                super().begin()
            finally:
                if self.fp is not None:  # http.client closed it otherwise.
                    self.fp = stream
            # http.client keeps the line breaks and trailing blanks of a value,
            # and reads past a Content-Length it cannot parse.
            fields = [
                (name, re.sub(r"[ \t]*\r?\n[ \t]*", " ", value).strip(" \t"))
                for name, value in self.headers.items()
            ]
            lengths = {v for name, v in fields if name.lower() == "content-length"}
            if len(lengths) > 1 or not all(re.fullmatch("[0-9]+", v) for v in lengths):
                raise http.client.HTTPException("bad Content-Length header")
            for name, _ in fields:
                del self.headers[name]
            for name, value in fields:
                self.headers.add_header(name, value)
            # The last transfer coding frames the body. http.client compares the
            # whole value of the first header, and also expects chunks after a
            # status that never has a body.
            codings = ",".join(
                v for name, v in fields if v and name.lower() == "transfer-encoding"
            )
            last_coding = codings.rpartition(",")[2].strip(" \t").lower()
            bodyless = self.status in (101, 204, 304)
            self.chunked = last_coding == "chunked" and not bodyless
            if self.chunked:
                self.chunk_left = self.length = None

    class _ExactRequest:
        response_class: Any = _FinalResponse

        def __init__(self, *args: Any, header_pairs: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self._header_pairs = header_pairs

        def request(
            self, method: str, url: str, body: Any = None, *_args: Any, **_kwargs: Any
        ) -> None:
            _write_http_request(self, method, url, self._header_pairs, body)

        def send(self, data: Any) -> None:
            if read_timeout is not None:
                connection = cast(Any, self)
                if connection.sock is None:
                    connection.connect()
                connection.sock.settimeout(read_timeout())
            cast(Any, super()).send(data)

    class _ValidatedHTTPConnection(_ExactRequest, http.client.HTTPConnection):
        def connect(self) -> None:
            self.sock = _create_validated_http_connection(
                self.host,
                self.port,
                lambda: _connection_timeout(self.timeout),
                getattr(self, "source_address", None),
                fn_name,
                allow_private_networks=allow_private_networks,
            )

    class _ValidatedHTTPSConnection(_ExactRequest, http.client.HTTPSConnection):
        def connect(self) -> None:
            self.sock = _create_validated_http_connection(
                self.host,
                self.port,
                lambda: _connection_timeout(self.timeout),
                getattr(self, "source_address", None),
                fn_name,
                allow_private_networks=allow_private_networks,
            )
            if read_timeout is not None:
                self.sock.settimeout(read_timeout())
            server_hostname = self.host
            context = getattr(self, "_context", None) or ssl.create_default_context()
            self.sock = context.wrap_socket(
                self.sock,
                server_hostname=server_hostname,
            )

    class _ValidatedHTTPHandler(HTTPHandler):
        def http_request(self, request: Any) -> Any:
            return request  # urllib's own step only adds headers

        def http_open(self, request: Any) -> Any:
            return self.do_open(
                cast(Any, _ValidatedHTTPConnection),
                request,
                header_pairs=request._geno_headers,
            )

    class _ValidatedHTTPSHandler(HTTPSHandler):
        def https_request(self, request: Any) -> Any:
            return request

        def https_open(self, request: Any) -> Any:
            return self.do_open(
                cast(Any, _ValidatedHTTPSConnection),
                request,
                header_pairs=request._geno_headers,
            )

    class _HttpOnlyRedirectHandler(HTTPRedirectHandler):
        def http_error_302(
            self,
            request: Any,
            fp: Any,
            code: int,
            msg: str,
            headers: Any,
        ) -> Any:
            location = headers.get("Location")
            if not location:
                return None
            fp.close()
            redirect_count = request._geno_redirect_count + 1
            if redirect_count > 10:
                raise RuntimeError(f"{fn_name}: too many redirects")
            # http.client decodes header bytes as Latin-1.
            location = re.sub(
                r"[\x80-\xff]", lambda match: f"%{ord(match[0]):02X}", location
            )
            target_url = urljoin(request.full_url, location)
            if re.match(r"[^?#]*\?(#|$)", location):
                # urljoin ignores an empty query, which replaces the old one.
                target_url = re.sub(r"(\?[^#]*)?(#.*)?$", r"?\2", target_url, count=1)
            _validate_http_target(
                target_url, fn_name, allow_private_networks=allow_private_networks
            )
            method = request.get_method()
            data = request.data
            header_pairs = request._geno_headers
            if _http_origin(request.full_url) != _http_origin(target_url):
                header_pairs = []
            if (code == 303 and method not in {"GET", "HEAD"}) or (
                code in {301, 302} and method == "POST"
            ):
                method, data = "GET", None
                header_pairs = [
                    (name, value)
                    for name, value in header_pairs
                    if name.lower()
                    not in {"content-length", "content-type", "transfer-encoding"}
                ]
            return self.parent.open(
                _http_client_request(
                    method, target_url, header_pairs, data, fn_name, redirect_count
                ),
                timeout=request.timeout,
            )

        # Python 3.10 does not register 308 as a redirect status.
        http_error_301 = http_error_303 = cast(Any, http_error_302)
        http_error_307 = http_error_308 = cast(Any, http_error_302)

    return build_opener(
        ProxyHandler({}),
        _ValidatedHTTPHandler,
        _ValidatedHTTPSHandler,
        _HttpOnlyRedirectHandler,
    ).open(req, timeout=timeout())


def _http_client_request(
    method: str,
    url: str,
    headers: Any,
    data: bytes | None,
    fn_name: str,
    redirect_count: int = 0,
) -> Any:
    """A urllib request carrying the header pairs ``_write_http_request`` sends."""
    from urllib.request import Request

    header_pairs = _checked_http_request_parts(method, headers, fn_name)
    req: Any = Request(_normalized_http_url(url, fn_name), data=data, method=method)
    req._geno_headers = header_pairs
    req._geno_redirect_count = redirect_count
    return req


def _http_request_data(method: str, body: str | None) -> tuple[str, bytes | None]:
    """``http_request``'s method and request body: none for an empty GET/HEAD."""
    normalized_method = method.upper()
    data = (
        None
        if normalized_method in {"GET", "HEAD"} and body == ""
        else body.encode("utf-8")
        if body is not None
        else None
    )
    return normalized_method, data


def _send_http_request(
    method: str,
    url: str,
    headers: Any,
    data: bytes | None,
    fn_name: str,
    *,
    allow_private_networks: bool,
    timeout: Callable[[], float] = _default_http_timeout,
    read_timeout: Callable[[], float] | None = None,
) -> Any:
    """Send one request through the validated client; return its response.

    The caller has validated *url* (``_validate_http_target``). *headers* is
    an iterable of ``(name, value)`` pairs. A response with an error status is
    still a response: its ``HTTPError`` is returned as the response handle.
    The caller reads and closes the handle.
    """
    from http.client import HTTPException
    from urllib.error import HTTPError

    req = _http_client_request(method, url, headers, data, fn_name)
    response: Any
    try:
        response = _open_validated_http_request(
            req,
            fn_name,
            allow_private_networks=allow_private_networks,
            timeout=timeout,
            read_timeout=read_timeout,
        )
    except HTTPError as http_error:
        response = http_error
    except HTTPException as exc:
        reason = str(exc).strip()
        raise RuntimeError(f"{fn_name}: invalid HTTP response: {reason}") from exc
    return _HttpResponseReader(response, fn_name)


def install_http_callbacks(
    interpreter,
    *,
    allow_private_networks: bool | None = None,
    timeout: Callable[[], float] | None = None,
) -> None:
    """Install real HTTP implementations for --cap http.

    *allow_private_networks* defaults to ``GENO_HTTP_ALLOW_PRIVATE``.
    *timeout* bounds each connection attempt (see
    ``_open_validated_http_request``). By default the limit is
    ``HTTP_REQUEST_TIMEOUT_SECONDS`` or the time the run has left, for each
    connection attempt and for each read.
    """
    from .values import BuiltinFunction, ConstructorValue

    private_networks_ok = (
        _env_truthy("GENO_HTTP_ALLOW_PRIVATE")
        if allow_private_networks is None
        else allow_private_networks
    )

    def _request_time_left() -> float:
        return _time_left(interpreter, HTTP_REQUEST_TIMEOUT_SECONDS)

    request_timeout = _request_time_left if timeout is None else timeout
    read_timeout = _request_time_left if timeout is None else None

    def _http_error(error: Exception) -> ConstructorValue:
        if timeout is None:
            # A request that the run's deadline cut off ends the run.
            interpreter._check_timeout()
        return ConstructorValue("Err", {"error": str(error)})

    def _check_scheme(url, fn_name):
        _validate_http_target(url, fn_name, allow_private_networks=private_networks_ok)

    def _http_body(method: str, url: str, body: bytes | None, fn_name: str) -> Any:
        """One request whose body is the result; see ``_http_request``."""
        try:
            _check_scheme(url, fn_name)
            response_handle = _send_http_request(
                method,
                url,
                [] if body is None else [("Content-Type", "application/json")],
                body,
                fn_name,
                allow_private_networks=private_networks_ok,
                timeout=request_timeout,
                read_timeout=read_timeout,
            )
            with response_handle as resp:
                result = _read_limited_utf8_stream(interpreter, resp, fn_name)
        except (OSError, ValueError, TypeError, RuntimeError) as e:
            return _http_error(e)
        return _checked_callback_result(
            interpreter, ConstructorValue("Ok", {"value": result})
        )

    def _http_fetch(url):
        return _http_body("GET", url, None, "http_fetch")

    def _http_fetch_bytes(url: Any) -> Any:
        try:
            _check_scheme(url, "http_fetch_bytes")
            response_handle = _send_http_request(
                "GET",
                url,
                [],
                None,
                "http_fetch_bytes",
                allow_private_networks=private_networks_ok,
                timeout=request_timeout,
                read_timeout=read_timeout,
            )
            with response_handle as resp:
                result = _read_limited_bytes_stream(
                    interpreter, resp, "http_fetch_bytes"
                )
        except (OSError, ValueError, TypeError, RuntimeError) as e:
            return _http_error(e)
        return _checked_callback_result(
            interpreter, ConstructorValue("Ok", {"value": result})
        )

    def _http_post(url, body):
        try:
            data = body.encode("utf-8")
        except UnicodeEncodeError as e:
            return ConstructorValue("Err", {"error": str(e)})
        return _http_body("POST", url, data, "http_post")

    def _http_request(method, url, headers, body):
        try:
            _check_scheme(url, "http_request")
            normalized_method, data = _http_request_data(method, body)
            response_handle = _send_http_request(
                normalized_method,
                url,
                headers,
                data,
                "http_request",
                allow_private_networks=private_networks_ok,
                timeout=request_timeout,
                read_timeout=read_timeout,
            )
            with response_handle as resp:
                resp_headers = [(k, v) for k, v in resp.getheaders()]
                body_text = _read_limited_utf8_stream(interpreter, resp, "http_request")
                result = ConstructorValue(
                    "Ok",
                    {
                        "value": ConstructorValue(
                            "HttpResponse",
                            {
                                "status": resp.status,
                                "body": body_text,
                                "headers": resp_headers,
                            },
                        )
                    },
                )
                return _checked_callback_result(interpreter, result)
        except (OSError, ValueError, TypeError, RuntimeError) as e:
            return _http_error(e)

    interpreter.global_env.bind(
        "http_fetch", BuiltinFunction("http_fetch", _http_fetch, 1, ["url"])
    )
    interpreter.global_env.bind(
        "http_fetch_bytes",
        BuiltinFunction("http_fetch_bytes", _http_fetch_bytes, 1, ["url"]),
    )
    interpreter.global_env.bind(
        "http_post", BuiltinFunction("http_post", _http_post, 2, ["url", "body"])
    )
    interpreter.global_env.bind(
        "http_request",
        BuiltinFunction(
            "http_request", _http_request, 4, ["method", "url", "headers", "body"]
        ),
    )


def _minimal_process_env():
    import os

    env = {}
    for key in (
        "PATH",
        "Path",
        "SystemRoot",
        "SYSTEMROOT",
        "WINDIR",
        "windir",
        "COMSPEC",
        "ComSpec",
        "PATHEXT",
    ):
        if key in os.environ:
            env[key] = os.environ[key]
    return env


def install_process_callbacks(
    interpreter,
    *,
    inherit_env: bool = False,
    allow_path_search: bool | None = None,
    allowed_executables: Iterable[str] | None = None,
) -> None:
    """Install real process execution callbacks for --cap process."""
    import shlex
    import subprocess
    import time

    from ._runtime_support import _capture_process_output
    from .sandbox import TimeoutError as SandboxTimeout
    from .values import BuiltinFunction, ConstructorValue
    from .values import RuntimeError as GenoRuntimeError

    TIMEOUT = 30
    process_env = None if inherit_env else _minimal_process_env()
    path_search_ok = (
        _env_truthy("GENO_PROCESS_ALLOW_PATH_SEARCH")
        if allow_path_search is None
        else allow_path_search
    )
    executable_allowlist = _resolve_executable_allowlist(allowed_executables)

    def _timeout_error():
        return SandboxTimeout(
            f"Execution timed out after {interpreter.sandbox_config.timeout} seconds"
        )

    def _bounded_process_timeout():
        deadline = interpreter._deadline
        if deadline is None:
            return TIMEOUT, False
        remaining = deadline - time.perf_counter()
        if remaining <= 0:
            raise _timeout_error()
        return min(TIMEOUT, remaining), remaining < TIMEOUT

    def _run_process(argv, *, input_text=None):
        argv, err = _validate_process_argv(
            argv,
            "process",
            process_env=process_env,
            allow_path_search=path_search_ok,
            allowed_executables=executable_allowlist,
        )
        if err is not None:
            raise ValueError(err)
        timeout, bounded_by_deadline = _bounded_process_timeout()
        try:
            return _capture_process_output(
                argv,
                input_text=input_text,
                env=process_env,
                timeout=timeout,
                limit=interpreter.sandbox_config.max_collection_size,
                limit_error=GenoRuntimeError,
            )
        except subprocess.TimeoutExpired:
            if bounded_by_deadline:
                raise _timeout_error()
            raise

    def _process_result(result):
        value = ConstructorValue(
            "Ok",
            {
                "value": ConstructorValue(
                    "ProcessResult",
                    {
                        "exit_code": result.returncode,
                        "stdout": result.stdout,
                        "stderr": result.stderr,
                    },
                )
            },
        )
        return _checked_callback_result(interpreter, value)

    def _exec(command):
        try:
            if not isinstance(command, str):
                return ConstructorValue(
                    "Err", {"error": "exec: command must be String"}
                )
            result = _run_process(shlex.split(command))
            return _process_result(result)
        except subprocess.TimeoutExpired:
            return ConstructorValue("Err", {"error": "Process timed out"})
        except (OSError, ValueError, AttributeError, IndexError) as e:
            return ConstructorValue("Err", {"error": str(e)})

    def _exec_with_input(command, stdin_text):
        try:
            if not isinstance(command, str):
                return ConstructorValue(
                    "Err", {"error": "exec_with_input: command must be String"}
                )
            if not isinstance(stdin_text, str):
                return ConstructorValue(
                    "Err", {"error": "exec_with_input: stdin must be String"}
                )
            result = _run_process(shlex.split(command), input_text=stdin_text)
            return _process_result(result)
        except subprocess.TimeoutExpired:
            return ConstructorValue("Err", {"error": "Process timed out"})
        except (OSError, ValueError, AttributeError, IndexError) as e:
            return ConstructorValue("Err", {"error": str(e)})

    def _validate_argv(program, args, fn_name):
        if not isinstance(program, str):
            return f"{fn_name}: program must be String"
        if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
            return f"{fn_name}: args must be List[String]"
        return None

    def _spawn(program, args):
        err = _validate_argv(program, args, "spawn")
        if err is not None:
            return ConstructorValue("Err", {"error": err})
        try:
            result = _run_process([program, *args])
            return _process_result(result)
        except subprocess.TimeoutExpired:
            return ConstructorValue("Err", {"error": "Process timed out"})
        except (OSError, ValueError) as e:
            return ConstructorValue("Err", {"error": str(e)})

    def _spawn_with_input(program, args, stdin_text):
        err = _validate_argv(program, args, "spawn_with_input")
        if err is not None:
            return ConstructorValue("Err", {"error": err})
        if not isinstance(stdin_text, str):
            return ConstructorValue(
                "Err", {"error": "spawn_with_input: stdin must be String"}
            )
        try:
            result = _run_process([program, *args], input_text=stdin_text)
            return _process_result(result)
        except subprocess.TimeoutExpired:
            return ConstructorValue("Err", {"error": "Process timed out"})
        except (OSError, ValueError) as e:
            return ConstructorValue("Err", {"error": str(e)})

    interpreter.global_env.bind("exec", BuiltinFunction("exec", _exec, 1, ["command"]))
    interpreter.global_env.bind(
        "exec_with_input",
        BuiltinFunction("exec_with_input", _exec_with_input, 2, ["command", "stdin"]),
    )
    interpreter.global_env.bind(
        "spawn", BuiltinFunction("spawn", _spawn, 2, ["program", "args"])
    )
    interpreter.global_env.bind(
        "spawn_with_input",
        BuiltinFunction(
            "spawn_with_input", _spawn_with_input, 3, ["program", "args", "stdin"]
        ),
    )


def sleep_callback(
    deadline_of: Callable[[], float | None], timeout: float | None
) -> Callable[[Any], None]:
    """A real ``sleep_ms`` that refuses to sleep past ``deadline_of()``.

    The deadline is a ``time.perf_counter()`` value, or None for no deadline;
    *timeout* is the limit in seconds that the refusal names.
    """
    import time

    from .sandbox import TimeoutError as SandboxTimeout
    from .values import int_text

    def _sleep_ms(ms):
        if not isinstance(ms, int) or isinstance(ms, bool):
            raise RuntimeError("sleep_ms: ms must be Int")
        if ms < 0:
            raise RuntimeError(
                f"sleep_ms: negative duration not allowed ({int_text(ms)})"
            )
        if ms == 0:
            return None
        sleep_seconds = ms / 1000.0
        deadline = deadline_of()
        if deadline is not None and sleep_seconds > deadline - time.perf_counter():
            raise SandboxTimeout(f"Execution timed out after {timeout} seconds")
        time.sleep(sleep_seconds)
        return None

    return _sleep_ms


def install_clock_callbacks(interpreter) -> None:
    """Install real clock builtins that need side-effectful operations (sleep)."""
    from .values import BuiltinFunction

    sleep_ms = sleep_callback(
        lambda: interpreter._deadline, interpreter.sandbox_config.timeout
    )
    interpreter.global_env.bind(
        "sleep_ms", BuiltinFunction("sleep_ms", sleep_ms, 1, ["ms"])
    )


def install_stdin_callbacks(interpreter) -> None:
    """Install stdin_read_all for --cap stdin."""
    import sys

    from .values import BuiltinFunction, ConstructorValue

    def _stdin_read_all():
        if sys.stdin is None:
            return ConstructorValue("Err", {"error": "stdin is not available"})
        try:
            buffered = getattr(sys.stdin, "buffer", None)
            data = buffered.read() if buffered is not None else sys.stdin.read()
        except OSError as e:
            return ConstructorValue("Err", {"error": str(e)})
        except UnicodeDecodeError as e:
            return ConstructorValue("Err", {"error": f"stdin is not valid UTF-8: {e}"})
        if isinstance(data, bytes):
            try:
                data = data.decode("utf-8")
            except UnicodeDecodeError as e:
                return ConstructorValue(
                    "Err", {"error": f"stdin is not valid UTF-8: {e}"}
                )
        if not isinstance(data, str):
            return ConstructorValue(
                "Err",
                {"error": f"stdin returned unsupported type: {type(data).__name__}"},
            )
        return _checked_callback_result(
            interpreter, ConstructorValue("Ok", {"value": data})
        )

    def _stdin_each_line(callback: Any) -> Any:
        if sys.stdin is None:
            return ConstructorValue("Err", {"error": "stdin is not available"})
        buffered = getattr(sys.stdin, "buffer", None)
        if buffered is not None:
            from .values import GenoRuntimeError

            limit = interpreter.sandbox_config.max_collection_size
            max_raw = limit * 4 + 2
            while True:
                try:
                    raw_line = buffered.readline(max_raw)
                except (OSError, RuntimeError, ValueError) as exc:
                    return ConstructorValue("Err", {"error": str(exc)})
                if not raw_line:
                    break
                import codecs

                truncated = not raw_line.endswith(b"\n") and len(raw_line) == max_raw
                try:
                    decoded, _ = codecs.utf_8_decode(raw_line, "strict", not truncated)
                except UnicodeDecodeError as exc:
                    return ConstructorValue(
                        "Err", {"error": f"stdin is not valid UTF-8: {exc}"}
                    )
                if decoded.endswith("\r\n"):
                    line = decoded[:-2]
                elif decoded.endswith("\n") or decoded.endswith("\r"):
                    line = decoded[:-1]
                else:
                    line = decoded
                interpreter._check_collection_size("String", len(line), None)
                outcome = interpreter._call_function(callback, [line])
                if (
                    isinstance(outcome, ConstructorValue)
                    and outcome.constructor == "Ok"
                ):
                    if outcome.fields.get("value") is False:
                        break
                elif (
                    isinstance(outcome, ConstructorValue)
                    and outcome.constructor == "Err"
                ):
                    return outcome
                else:
                    raise GenoRuntimeError(
                        "stdin_each_line: callback must return Result[Bool, String]"
                    )
            return ConstructorValue("Ok", {"value": None})
        return _stream_limited_text_lines(
            interpreter, sys.stdin, callback, "stdin_each_line"
        )

    interpreter.global_env.bind(
        "stdin_read_all", BuiltinFunction("stdin_read_all", _stdin_read_all, 0, [])
    )
    interpreter.global_env.bind(
        "stdin_each_line",
        BuiltinFunction("stdin_each_line", _stdin_each_line, 1, ["callback"]),
    )


_HEADER_NAME_RE = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
_HEADER_VALUE_RE = re.compile(r"[\t\x20-\x7e\x80-\xff]*")


_HTTP_LISTEN_REQUEST_DEADLINE_SECONDS = 30.0
_HTTP_LISTEN_MAX_BODY_BYTES = 1_048_576
_HTTP_FORBIDDEN_RESPONSE_HEADERS = frozenset(
    {
        "connection",
        "content-length",
        "keep-alive",
        "proxy-connection",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)


def _http_request_header_values(headers: Any, name: str) -> tuple[str, ...]:
    get_all = getattr(headers, "get_all", None)
    if callable(get_all):
        return tuple(get_all(name) or ())
    items = getattr(headers, "items", None)
    if callable(items):
        normalized = name.casefold()
        return tuple(
            value
            for key, value in items()
            if isinstance(key, str) and key.casefold() == normalized
        )
    value = headers.get(name)
    return () if value is None else (value,)


def _validated_http_request_content_length(headers: Any) -> int:
    if _http_request_header_values(headers, "Transfer-Encoding"):
        raise ValueError("Transfer-Encoding is not supported")
    values = _http_request_header_values(headers, "Content-Length")
    if not values:
        return 0
    if len(values) != 1 or "," in values[0]:
        raise ValueError("Ambiguous Content-Length header")
    raw = values[0]
    if raw.startswith("-"):
        raise ValueError("Invalid Content-Length: must not be negative")
    if raw != "0" and (
        not raw
        or raw[0] not in "123456789"
        or any(character not in "0123456789" for character in raw[1:])
    ):
        raise ValueError("Invalid Content-Length header")
    limit_text = str(_HTTP_LISTEN_MAX_BODY_BYTES)
    if len(raw) > len(limit_text) or (len(raw) == len(limit_text) and raw > limit_text):
        raise OverflowError("Request body too large")
    length = int(raw)
    if length > _HTTP_LISTEN_MAX_BODY_BYTES:  # defensive if the limit changes
        raise OverflowError("Request body too large")
    return length


def _read_exact_http_request_body(reader: Any, length: int) -> bytes:
    body = reader.read(length)
    if not isinstance(body, bytes):
        raise ValueError("Invalid request body stream")
    if len(body) != length:
        raise ValueError("Incomplete request body")
    return body


def _decode_request_body(raw_body: bytes) -> str:
    try:
        return raw_body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("Request body must be valid UTF-8") from exc


def _build_checked_http_request(interpreter, method, raw_path, headers, body):
    from .values import ConstructorValue

    path_parts = raw_path.split("?", 1)
    path = path_parts[0]
    query = path_parts[1] if len(path_parts) > 1 else ""
    request = ConstructorValue(
        "HttpRequest",
        {
            "method": method,
            "path": path,
            "query": query,
            "headers": headers,
            "body": body,
        },
    )
    return _checked_callback_result(interpreter, request)


def _plain_response(handler, status: int, body: str) -> None:
    encoded = body.encode("utf-8", errors="replace")
    handler.send_response(status)
    handler.send_header("Content-Type", "text/plain; charset=utf-8")
    handler.send_header("Content-Length", str(len(encoded)))
    handler.send_header("Connection", "close")
    handler.close_connection = True
    handler.end_headers()
    if handler.command != "HEAD":
        handler.wfile.write(encoded)


def _validate_response_headers(headers):
    """Validate response headers before passing them to BaseHTTPRequestHandler."""
    if headers is None:
        return []
    validated = []
    for header in headers:
        try:
            name, value = header
        except (TypeError, ValueError) as exc:
            raise RuntimeError("Invalid response header entry") from exc
        if not isinstance(name, str) or not _HEADER_NAME_RE.fullmatch(name):
            raise RuntimeError(f"Invalid response header name: {name!r}")
        if not isinstance(value, str) or any(
            (ord(char) < 32 and char != "\t") or ord(char) == 127 for char in value
        ):
            raise RuntimeError(f"Invalid response header value for {name!r}")
        try:
            value.encode("latin-1", errors="strict")
        except UnicodeEncodeError as exc:
            raise RuntimeError(f"Invalid response header value for {name!r}") from exc
        if name.casefold() in _HTTP_FORBIDDEN_RESPONSE_HEADERS:
            raise RuntimeError(f"Response header is managed by the server: {name!r}")
        validated.append((name, value))
    return validated


def _validate_http_response_status(status: Any, response_body: bytes) -> bool:
    """Validate final response status and return whether it forbids a body."""
    if (
        not isinstance(status, int)
        or isinstance(status, bool)
        or not 200 <= status <= 599
    ):
        raise RuntimeError("Invalid response status")
    bodyless = status in {204, 205, 304}
    if bodyless and response_body:
        raise RuntimeError(f"HTTP status {status} must not include a response body")
    return bodyless


def _run_serve_handler(interp: Any, handler: Any, request: Any) -> Any:
    """Invoke a serve route handler with a fresh per-request execution budget.

    ``http_listen`` runs inside the program's own execution, which carries a
    program-wide wall-clock deadline (``sandbox_config.timeout``, default 30s)
    and a cumulative step counter. If each request reused those, the server would
    reject every request with a timeout / step-limit error once the program
    deadline passed or the step budget was exhausted — a few seconds after
    startup the server stays alive but is permanently broken (every request
    fails with no useful response).

    Give each request its own budget instead: clear the inherited deadline and
    reset the step counter and the cumulative output length, then run the handler
    under a fresh ``sandbox_config.timeout`` deadline so it is still individually
    bounded by the same limits (no unbounded execution). The output counter is
    reset too — otherwise a handler that prints would eventually exceed
    ``max_output_length`` and 500 every subsequent request, the same zombie-server
    failure through the output channel. The interpreter's prior state is restored
    afterwards so nothing leaks between requests.

    A handler that the host of the embedding API calls during the run is the
    exception: what it prints is part of the run's output, and of its limit.

    This save/reset/restore of shared interpreter state is only correct because
    the serve HTTP server is single-threaded (``HTTPServer``, requests handled
    serially). A threaded server would need per-request interpreter state.
    """
    saved_deadline = interp._deadline
    saved_steps = interp.steps
    saved_output = list(interp.output_buffer)
    saved_output_length = interp._output_length
    own_output = interp.output_sink is not None or not interp.is_running
    interp._deadline = None
    interp.steps = 0
    if own_output:
        interp.output_buffer.clear()
        interp._output_length = 0
    try:
        return interp.call_function(
            handler, [request], timeout=interp.sandbox_config.timeout
        )
    finally:
        interp._deadline = saved_deadline
        interp.steps = saved_steps
        if own_output:
            interp.output_buffer[:] = saved_output
            interp._output_length = saved_output_length


def install_serve_callbacks(interpreter):
    """Install HTTP server builtins (http_listen, http_route) for --cap serve.

    Note: http_respond is registered as a standalone builtin in interpreter.py
    since it's a pure data constructor that doesn't need the serve capability.
    """
    import socket
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from .cli._util import (
        end_without_stdout,
        host_traceback_requested,
        runtime_report_lines,
    )
    from .sandbox import SandboxError, StepLimitExceeded, TimeoutError
    from .values import BuiltinFunction, GenoRuntimeError

    routes: list[tuple[str, str, Any]] = []

    def _http_route(method, path, handler):
        route_count = len(routes) + 1
        route_limit = interpreter.sandbox_config.max_collection_size
        if route_count > route_limit:
            raise GenoRuntimeError(
                f"Route registry size exceeds limit ({route_count} > {route_limit})"
            )
        routes.append((method.upper(), path, handler))
        return None

    def _http_listen(port):
        interp = interpreter

        class Handler(BaseHTTPRequestHandler):
            # Per-connection socket read timeout (StreamRequestHandler applies
            # this to the accepted connection). Without it a single client that
            # opens a connection and sends nothing wedges this single-threaded
            # server indefinitely (H-05). Threading is intentionally not used —
            # the per-request budget save/restore in _run_serve_handler relies
            # on serial handling.
            timeout = 30

            def setup(self) -> None:
                super().setup()
                self.request.settimeout(self.timeout)
                self._absolute_request_deadline = threading.Timer(
                    _HTTP_LISTEN_REQUEST_DEADLINE_SECONDS,
                    self._expire_request,
                )
                self._absolute_request_deadline.daemon = True
                self._absolute_request_deadline.start()

            def _expire_request(self) -> None:
                try:
                    self.request.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

            def finish(self) -> None:
                try:
                    super().finish()
                finally:
                    deadline = getattr(self, "_absolute_request_deadline", None)
                    if deadline is not None:
                        deadline.cancel()

            def handle(self) -> None:
                try:
                    super().handle()
                except OSError:
                    pass  # The client went away, which is no failure of the server.

            def _handle(self):
                host_values = self.headers.get_all("Host", failobj=[]) or []
                bound_port = int(cast(Any, self.server).server_port)
                allowed_hosts = {
                    f"127.0.0.1:{bound_port}",
                    f"localhost:{bound_port}",
                }
                if bound_port == 80:
                    allowed_hosts.update({"127.0.0.1", "localhost"})
                if (
                    len(host_values) != 1
                    or host_values[0].casefold() not in allowed_hosts
                ):
                    _plain_response(self, 421, "Misdirected Request")
                    return
                try:
                    content_length = _validated_http_request_content_length(
                        self.headers
                    )
                except OverflowError as exc:
                    _plain_response(self, 413, str(exc))
                    return
                except ValueError as exc:
                    _plain_response(self, 400, str(exc))
                    return
                try:
                    body = (
                        _decode_request_body(
                            _read_exact_http_request_body(self.rfile, content_length)
                        )
                        if content_length
                        else ""
                    )
                except ValueError as exc:
                    _plain_response(self, 400, str(exc))
                    return
                headers = [(k, v) for k, v in self.headers.items()]
                try:
                    request = _build_checked_http_request(
                        interp, self.command, self.path, headers, body
                    )
                except GenoRuntimeError as exc:
                    _plain_response(self, 413, exc.message)
                    return

                path = self.path.split("?", 1)[0]
                for r_method, r_path, handler in routes:
                    if r_method == self.command and r_path == path:
                        try:
                            response = _run_serve_handler(interp, handler, request)
                            status = response.fields["status"]
                            response_headers = _validate_response_headers(
                                response.fields.get("headers")
                            )
                            body_value = response.fields["body"]
                            if not isinstance(body_value, str):
                                raise RuntimeError("Invalid response body")
                            response_body = body_value.encode("utf-8")
                            bodyless = _validate_http_response_status(
                                status, response_body
                            )
                        except Exception as exc:
                            # Log the failure server-side as `geno run` reports
                            # one (proposal 0018) but return a generic 500 —
                            # never leak handler internals (exception
                            # message/type) to the HTTP client (M-05).
                            if isinstance(exc, (TimeoutError, StepLimitExceeded)):
                                label = "Limit Error"
                            elif isinstance(exc, SandboxError):
                                label = "Sandbox Error"
                            else:
                                label = "Runtime Error"
                            report = runtime_report_lines(exc, label)
                            host_traceback = host_traceback_requested()
                            if host_traceback:
                                report.append("Host traceback (GENO_TRACEBACK=host):")
                            logger.error(
                                "Unhandled error in serve handler for %s %s\n%s",
                                self.command,
                                path,
                                "\n".join(report),
                                exc_info=host_traceback,
                            )
                            _plain_response(self, 500, "Internal Server Error")
                            return
                        self.send_response(status)
                        for hk, hv in response_headers:
                            self.send_header(hk, hv)
                        if not bodyless:
                            self.send_header("Content-Length", str(len(response_body)))
                        self.send_header("Connection", "close")
                        self.close_connection = True
                        self.end_headers()
                        if not bodyless and self.command != "HEAD":
                            self.wfile.write(response_body)
                        return
                _plain_response(self, 404, "Not Found")

            def do_GET(self):
                if self.request_version == "HTTP/0.9":
                    # No version, so no headers to check either. Answer with a
                    # status line, as http.server does for a malformed request.
                    self.request_version = ""
                    _plain_response(self, 400, "Request line has no HTTP version")
                    return
                self._handle()

            def do_POST(self):
                self._handle()

            def do_PUT(self):
                self._handle()

            def do_DELETE(self):
                self._handle()

            def do_PATCH(self) -> None:
                self._handle()

            def do_OPTIONS(self) -> None:
                self._handle()

            def do_HEAD(self) -> None:
                self._handle()

            def send_error(self, code: int, message: Any = None, explain: Any = None):
                # http_route accepts any method. BaseHTTPRequestHandler reports one
                # without a do_METHOD as 501, and uses that status for nothing else.
                if code == 501:
                    self._handle()
                else:
                    super().send_error(code, message, explain)

            def log_message(self, format, *args):
                pass  # Suppress default logging

        if not 0 <= port <= 65535:
            raise GenoRuntimeError("http_listen: port must be between 0 and 65535")
        try:
            server = HTTPServer(("127.0.0.1", port), Handler)
        except OSError as e:
            raise RuntimeError(f"http_listen: failed to bind port {port}: {e}") from e
        # Port 0 asks the system for a free one.
        try:
            print(f"Listening on http://127.0.0.1:{server.server_port}", flush=True)
        except OSError as exc:
            sys.exit(end_without_stdout(exc))
        server.serve_forever()
        return None

    interpreter.global_env.bind(
        "http_route",
        BuiltinFunction("http_route", _http_route, 3, ["method", "path", "handler"]),
    )
    interpreter.global_env.bind(
        "http_listen",
        BuiltinFunction("http_listen", _http_listen, 1, ["port"]),
    )
