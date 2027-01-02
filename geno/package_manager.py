"""
Package Manager
===============

Manages git-based dependencies: install, add, update.
Dependencies are cloned into ``geno_modules/<name>/`` relative to the
project root (the directory containing ``geno.toml``).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import math
import os
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from types import TracebackType
from typing import Any, Callable, Collection, Iterator, Mapping, NoReturn, cast
from urllib.parse import urlsplit

from .lockfile import (
    LockedDependency,
    Lockfile,
    compute_content_hash,
    compute_legacy_content_hash,
    parse_lockfile,
    save_lockfile,
)
from .manifest import (
    Dependency,
    Manifest,
    atomic_write_text,
    parse_manifest,
    parse_manifest_text,
    read_manifest_bytes,
    validate_dependency_name,
)
from .manifest_edit import remove_dependency, set_dependency
from .project_graph import _parse_dependency_manifest
from .workspace_boundary import project_ancestors


def find_project_root(start: Path | None = None) -> Path:
    """Walk up from *start* looking for geno.toml. Raise if not found."""
    current = (start or Path.cwd()).resolve()
    for parent in project_ancestors(current):
        if (parent / "geno.toml").exists():
            return parent
    raise FileNotFoundError("No geno.toml found in current directory or any parent")


def find_package_lock_roots(start: Path) -> tuple[Path, ...]:
    """Return every project lock that can publish content containing *start*."""
    lexical = Path(os.path.abspath(start))
    candidates = tuple(dict.fromkeys((lexical, lexical.resolve())))
    owners: set[Path] = set()
    for current in candidates:
        nearest: Path | None = None
        for parent in project_ancestors(current):
            if not (parent / "geno.toml").exists():
                continue
            resolved_parent = parent.resolve()
            if nearest is None:
                nearest = resolved_parent
            modules_root = Path(os.path.abspath(parent / "geno_modules"))
            try:
                current.relative_to(modules_root)
            except ValueError:
                continue
            owners.add(resolved_parent)
        if nearest is not None:
            owners.add(nearest)
    return tuple(
        sorted(owners, key=lambda path: (len(path.parts), os.path.normcase(str(path))))
    )


def find_package_owner_root(start: Path) -> Path | None:
    """Return the outermost project whose publication can replace *start*."""
    roots = find_package_lock_roots(start)
    return roots[0] if roots else None


_PACKAGE_LOCK_DIRECTORY_PREFIX = "geno-package-locks-v1"
_PACKAGE_LOCK_TIMEOUT_SECONDS = 30.0
_PROJECT_THREAD_LOCKS: dict[Path, threading.RLock] = {}
_PROJECT_THREAD_LOCKS_GUARD = threading.Lock()
_PROJECT_LOCK_DEPTHS = threading.local()
_LOGGER = logging.getLogger(__name__)
_TRANSACTION_JOURNAL_VERSION = 2
# Version 3 adds the ``manifest`` record of a transaction that also replaces
# geno.toml (``geno add``). A transaction that leaves geno.toml alone still
# writes version 2, which releases without that record can recover.
_MANIFEST_JOURNAL_VERSION = 3
_TRANSACTION_NAME_RE = re.compile(r"^\.geno-package-txn-[A-Za-z0-9_-]+$")
_TRANSACTION_LOCKFILE_SUFFIX = ".lock.next"
# Beside geno.toml while a transaction replaces it: the manifest to publish,
# and a copy of the one it replaces for recovery to put back.
_TRANSACTION_MANIFEST_SUFFIX = ".toml.next"
_TRANSACTION_MANIFEST_BACKUP_SUFFIX = ".toml.orig"
_TRANSACTION_ROOT_SUFFIXES = (
    _TRANSACTION_LOCKFILE_SUFFIX,
    _TRANSACTION_MANIFEST_SUFFIX,
    _TRANSACTION_MANIFEST_BACKUP_SUFFIX,
)
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
# What packages may pull in, so that the transaction journal keeps its bound.
_MAX_NEEDED_PACKAGES = 256


class PackageLockSetupError(RuntimeError):
    """Raised when the private package-lock state directory cannot be prepared.

    This is an environment problem (a read-only or foreign-owned state
    directory, a sandbox that forbids chmod), not a problem with the user's
    program, so callers report it as a setup diagnostic instead of letting a
    raw traceback escape.
    """


def _lock_setup_error(directory: Path, reason: str) -> PackageLockSetupError:
    """Build a setup diagnostic naming the directory and the supported fix."""
    return PackageLockSetupError(
        f"cannot prepare the package lock directory {directory}: {reason}. "
        "Geno needs a private, user-owned directory for package lock and "
        "journal state. Set XDG_RUNTIME_DIR to a writable directory that you "
        "own with mode 0700, or make the path above satisfy those conditions."
    )


def _thread_lock_for(root: Path) -> threading.RLock:
    with _PROJECT_THREAD_LOCKS_GUARD:
        return _PROJECT_THREAD_LOCKS.setdefault(root, threading.RLock())


def _current_uid() -> int | None:
    """Return the current POSIX uid without assuming it exists on Windows."""
    getuid = getattr(os, "getuid", None)
    if getuid is None:
        return None
    return int(cast(Any, getuid)())


def _secure_lock_directory() -> Path:
    """Return a private external directory for package locks and journals."""
    uid = _current_uid()
    if os.name == "nt":
        directory = Path(tempfile.gettempdir()) / (
            f"{_PACKAGE_LOCK_DIRECTORY_PREFIX}-user"
        )
    else:
        runtime_value = os.environ.get("XDG_RUNTIME_DIR")
        runtime_root = Path(runtime_value) if runtime_value else None
        runtime_secure = False
        if runtime_root is not None and runtime_root.is_absolute():
            try:
                runtime_info = runtime_root.lstat()
                runtime_secure = (
                    stat.S_ISDIR(runtime_info.st_mode)
                    and not runtime_root.is_symlink()
                    and (uid is None or runtime_info.st_uid == uid)
                    and stat.S_IMODE(runtime_info.st_mode) & 0o077 == 0
                )
            except OSError:
                pass
        if runtime_secure:
            assert runtime_root is not None
            state_root = runtime_root
        else:
            state_root = Path.home() / ".local" / "state"
        directory = state_root / "geno" / _PACKAGE_LOCK_DIRECTORY_PREFIX
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError as exc:
        raise _lock_setup_error(directory, str(exc)) from exc
    if directory.is_symlink() or not directory.is_dir():
        raise _lock_setup_error(directory, "it is a symlink or not a directory")
    try:
        info = directory.stat()
    except OSError as exc:
        raise _lock_setup_error(directory, str(exc)) from exc
    if uid is not None:
        if info.st_uid != uid:
            raise _lock_setup_error(directory, "it is owned by another user")
        # Tighten the mode rather than trusting it. A sandbox may forbid the
        # chmod outright; that is a setup failure, never a reason to relax the
        # privacy requirement or fall back to unrelated lock state.
        try:
            os.chmod(directory, 0o700)
            mode = stat.S_IMODE(directory.stat().st_mode)
        except OSError as exc:
            raise _lock_setup_error(directory, str(exc)) from exc
        if mode != 0o700:
            raise _lock_setup_error(directory, "it is not private (mode 0700)")
    return directory.resolve()


def _project_state_paths(root: Path) -> tuple[Path, Path]:
    normalized = os.path.normcase(str(root.resolve()))
    key = hashlib.sha256(
        normalized.encode("utf-8", errors="surrogateescape")
    ).hexdigest()
    state_dir = _secure_lock_directory()
    return state_dir / f"{key}.lock", state_dir / f"{key}.journal"


def _fsync_directory(directory: Path) -> None:
    """Persist directory entry changes where the platform supports it."""
    if os.name == "nt":
        return
    flags = os.O_RDONLY
    if hasattr(os, "O_DIRECTORY"):
        flags |= os.O_DIRECTORY
    fd = os.open(directory, flags)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _validate_state_file(path: Path, fd: int) -> None:
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or path.is_symlink():
        raise RuntimeError(f"Package state path is not a regular file: {path}")
    uid = _current_uid()
    if uid is not None and info.st_uid != uid:
        raise RuntimeError(f"Package state file is owned by another user: {path}")


def _open_project_lock(path: Path) -> int:
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise RuntimeError(f"Package lock path is not a regular file: {path}")
    flags = os.O_RDWR | os.O_CREAT
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(path, flags, 0o600)
    try:
        _validate_state_file(path, fd)
        if os.name == "nt" and os.fstat(fd).st_size == 0:
            os.write(fd, b"\0")
            os.fsync(fd)
            os.lseek(fd, 0, os.SEEK_SET)
        if os.name != "nt":
            cast(Any, os).fchmod(fd, 0o600)
        return fd
    except BaseException:
        os.close(fd)
        raise


def _try_lock_project_file(fd: int) -> None:
    os.lseek(fd, 0, os.SEEK_SET)
    if os.name == "nt":
        import msvcrt

        msvcrt_api = cast(Any, msvcrt)
        msvcrt_api.locking(fd, msvcrt_api.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl_api = cast(Any, fcntl)
        fcntl_api.flock(fd, fcntl_api.LOCK_EX | fcntl_api.LOCK_NB)


def _unlock_project_file(fd: int) -> None:
    os.lseek(fd, 0, os.SEEK_SET)
    if os.name == "nt":
        import msvcrt

        msvcrt_api = cast(Any, msvcrt)
        msvcrt_api.locking(fd, msvcrt_api.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl_api = cast(Any, fcntl)
        fcntl_api.flock(fd, fcntl_api.LOCK_UN)


@contextlib.contextmanager
def _project_transaction_lock(
    project_root: Path, timeout: float = _PACKAGE_LOCK_TIMEOUT_SECONDS
) -> Iterator[None]:
    """Serialize package mutations and dependency readers for one project."""
    if not math.isfinite(timeout) or timeout < 0:
        raise ValueError("Package lock timeout must be finite and non-negative")
    root = project_root.resolve()
    thread_lock = _thread_lock_for(root)
    if not thread_lock.acquire(timeout=timeout):
        raise TimeoutError(f"Timed out waiting for package lock in {root}")

    depths = getattr(_PROJECT_LOCK_DEPTHS, "depths", None)
    if depths is None:
        depths = {}
        _PROJECT_LOCK_DEPTHS.depths = depths
    depth = depths.get(root, 0)
    if depth:
        depths[root] = depth + 1
        try:
            yield
        finally:
            remaining = depths[root] - 1
            if remaining:
                depths[root] = remaining
            else:
                depths.pop(root, None)
            thread_lock.release()
        return

    depths[root] = 1
    fd: int | None = None
    file_locked = False
    try:
        lock_path, journal_path = _project_state_paths(root)
        fd = _open_project_lock(lock_path)
        deadline = time.monotonic() + timeout
        while True:
            try:
                _try_lock_project_file(fd)
                file_locked = True
                break
            except (BlockingIOError, OSError) as exc:
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        f"Timed out waiting for package lock in {root}"
                    ) from exc
                time.sleep(0.05)
        _recover_project_transaction(root, journal_path)
        if not journal_path.exists() and not journal_path.is_symlink():
            _scavenge_orphan_transactions(root)
        yield
    finally:
        depths.pop(root, None)
        if fd is not None:
            if file_locked:
                try:
                    _unlock_project_file(fd)
                except OSError:
                    pass
            os.close(fd)
        thread_lock.release()


@contextlib.contextmanager
def _package_transaction_locks(
    start: Path, timeout: float = _PACKAGE_LOCK_TIMEOUT_SECONDS
) -> Iterator[None]:
    """Acquire the complete publication-owner chain in canonical order."""
    if not math.isfinite(timeout) or timeout < 0:
        raise ValueError("Package lock timeout must be finite and non-negative")
    deadline = time.monotonic() + timeout
    acquired: list[Path] = []
    with contextlib.ExitStack() as stack:
        while True:
            roots = find_package_lock_roots(start)
            if tuple(acquired) != roots[: len(acquired)]:
                raise RuntimeError("Package owner chain changed while acquiring locks")
            if len(acquired) == len(roots):
                break
            root = roots[len(acquired)]
            remaining = max(0.0, deadline - time.monotonic())
            stack.enter_context(_project_transaction_lock(root, timeout=remaining))
            acquired.append(root)
        yield


@dataclass
class _PreparedCheckout:
    name: str
    destination: Path
    staged: Path
    locked: LockedDependency
    backup: Path | None = None
    had_destination: bool = False


@dataclass
class _Request:
    """A dependency, and the package that asks for it (``None`` for geno.toml)."""

    dep: Dependency
    package: str | None = None

    def __str__(self) -> str:
        asker = f"package '{self.package}'" if self.package else "geno.toml"
        ref = f"tag {self.dep.tag}" if self.dep.tag else f"branch {self.dep.branch}"
        return f"{asker} asks for {self.dep.git} ({ref})"

    def agrees_with(self, other: _Request) -> bool:
        """Whether both ask for one ref of one repository, however it is spelled."""
        first, second = self.dep, other.dep
        return (
            _same_git_url(first.git, second.git)
            and first.tag == second.tag
            and (first.tag is not None or first.branch == second.branch)
        )


@dataclass
class _ManifestChange:
    """The geno.toml a transaction publishes together with its checkouts.

    ``original`` is the file's bytes when ``text`` was derived from it, and
    ``manifest`` is what ``text`` says.
    """

    text: str
    path: Path
    original: bytes

    @cached_property
    def manifest(self) -> Manifest:
        return parse_manifest_text(self.text.removeprefix("\ufeff"))


def _remove_checkout_tree(path: Path) -> None:
    """Remove a validated tree, retrying Windows read-only Git object files."""
    root = path.resolve()

    def retry_readonly(
        function: Callable[..., Any],
        filename: str,
        exc_info: tuple[type[BaseException], BaseException, TracebackType | None],
    ) -> None:
        error = exc_info[1]
        if (
            os.name != "nt"
            or function not in (os.unlink, os.remove)
            or not isinstance(error, PermissionError)
            or getattr(error, "winerror", None) != 5
        ):
            raise error
        failed = Path(filename)
        info = failed.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_mode & stat.S_IWRITE
            or info.st_nlink != 1
            or getattr(info, "st_file_attributes", 0)
            & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
            or not failed.resolve().is_relative_to(root)
        ):
            # Do not follow links or change permissions on a shared object,
            # or reinterpret ACL/sharing errors as read-only-file failures.
            raise error
        os.chmod(failed, info.st_mode | stat.S_IWRITE)
        try:
            function(filename)
        except OSError:
            with contextlib.suppress(OSError):
                os.chmod(failed, info.st_mode)
            raise

    # onerror remains supported by every supported Python (3.10-3.13).
    shutil.rmtree(path, onerror=retry_readonly)


def _remove_checkout(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    elif path.exists():
        _remove_checkout_tree(path)


def _cleanup_transaction(transaction_root: Path) -> None:
    try:
        _remove_checkout_tree(transaction_root)
    except OSError as exc:
        _LOGGER.warning(
            "Could not clean package transaction directory %s: %s",
            transaction_root,
            exc,
        )


def _create_transaction_root(modules_dir: Path) -> Path:
    if modules_dir.exists() or modules_dir.is_symlink():
        _ensure_modules_dir_safe(modules_dir)
    modules_dir.mkdir(parents=True, exist_ok=True)
    return Path(
        tempfile.mkdtemp(prefix=".geno-package-txn-", dir=modules_dir)
    ).resolve()


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _fsync_tree(root: Path) -> None:
    """Durably flush a staged checkout before its lockfile can commit."""
    if root.is_symlink() or not root.is_dir():
        raise RuntimeError(f"Staged dependency tree is unsafe: {root}")
    directories: list[Path] = []
    for current_root, dir_names, file_names in os.walk(root, followlinks=False):
        current = Path(current_root)
        dir_names[:] = [
            name
            for name in dir_names
            if name != ".git" and not (current / name).is_symlink()
        ]
        directories.append(current)
        for name in file_names:
            if name == ".git":
                continue
            path = current / name
            mode = path.lstat().st_mode
            if stat.S_ISLNK(mode):
                continue
            if not stat.S_ISREG(mode):
                raise RuntimeError(f"Unsupported staged filesystem entry: {path}")
            flags = os.O_RDWR if os.name == "nt" else os.O_RDONLY
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            fd = os.open(path, flags)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    for directory in reversed(directories):
        _fsync_directory(directory)


def _remove_transaction_journal(journal_path: Path) -> None:
    journal_path.unlink(missing_ok=True)
    _fsync_directory(journal_path.parent)


def _write_transaction_journal(journal_path: Path, payload: dict[str, Any]) -> None:
    if journal_path.exists() or journal_path.is_symlink():
        raise RuntimeError(
            f"Package transaction journal already exists: {journal_path}"
        )
    atomic_write_text(
        journal_path,
        json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n",
    )
    os.chmod(journal_path, 0o600)
    flags = os.O_RDWR
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(journal_path, flags)
    try:
        _validate_state_file(journal_path, fd)
        os.fsync(fd)
    finally:
        os.close(fd)
    _fsync_directory(journal_path.parent)


def _manifest_is_unchanged(change: _ManifestChange) -> bool:
    """Whether geno.toml still holds the bytes the change was derived from."""
    try:
        return read_manifest_bytes(change.path) == change.original
    except ValueError:
        return False


def _manifest_changed_error(change: _ManifestChange) -> RuntimeError:
    return RuntimeError(
        f"{change.path.name} changed while the command ran, so it was left as it "
        "is and nothing was changed. Run the command again."
    )


def _write_file_durably(path: Path, data: bytes, mode: int) -> None:
    """Create ``path`` with ``data``, flushed to disk; it must not exist."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(path, flags, mode)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(path, mode)


def _replace_keeping_mode(source: Path, destination: Path) -> None:
    """Rename ``source`` over ``destination``, which keeps its own permissions."""
    mode = stat.S_IMODE(destination.stat().st_mode)
    os.replace(source, destination)
    if stat.S_IMODE(destination.stat().st_mode) != mode:
        os.chmod(destination, mode)


def _stage_manifest_change(
    change: _ManifestChange, transaction_name: str
) -> dict[str, str]:
    """Stage the new geno.toml and a copy of the current one beside it.

    Returns the journal record that lets recovery tell the two apart. Neither
    file replaces geno.toml here: that happens only once the journal is durable.
    """
    root = change.path.parent
    staged = root / (transaction_name + _TRANSACTION_MANIFEST_SUFFIX)
    backup = root / (transaction_name + _TRANSACTION_MANIFEST_BACKUP_SUFFIX)
    if not _manifest_is_unchanged(change):
        raise _manifest_changed_error(change)
    # geno.toml's own permissions, so neither file is readable by anyone the
    # manifest is not, plus owner write, so both can always be replaced and
    # removed. Publication gives geno.toml back its exact permissions.
    mode = stat.S_IMODE(change.path.stat().st_mode) | stat.S_IWUSR
    _write_file_durably(staged, change.text.encode("utf-8"), mode)
    # A copy, not a rename: geno.toml stays in place for readers until the
    # staged manifest replaces it in one step.
    _write_file_durably(backup, change.original, mode)
    return {
        "new_sha256": _hash_file(staged),
        "old_sha256": hashlib.sha256(change.original).hexdigest(),
    }


def _begin_transaction_journal(
    prepared: list[_PreparedCheckout],
    lockfile: Lockfile,
    lockfile_path: Path,
    transaction_root: Path,
    manifest_change: _ManifestChange | None = None,
) -> tuple[Path, Path]:
    """Durably describe a transaction before the first checkout rename."""
    checkouts: list[dict[str, Any]] = []
    for index, checkout in enumerate(prepared):
        _fsync_tree(checkout.staged)
        staged_hash = compute_content_hash(checkout.staged)
        if staged_hash != checkout.locked.content_hash:
            raise RuntimeError(
                f"Dependency '{checkout.name}' changed while preparing publication"
            )
        checkout.had_destination = (
            checkout.destination.exists() or checkout.destination.is_symlink()
        )
        old_content_hash = None
        if checkout.had_destination:
            _ensure_dependency_dir_contained(
                checkout.destination,
                checkout.destination.parent,
                checkout.name,
            )
            old_content_hash = compute_content_hash(checkout.destination)
        checkout.backup = (
            transaction_root / "backups" / f"{index}-{checkout.name}"
            if checkout.had_destination
            else None
        )
        checkouts.append(
            {
                "content_hash": checkout.locked.content_hash,
                "had_destination": checkout.had_destination,
                "old_content_hash": old_content_hash,
                "index": index,
                "name": checkout.name,
            }
        )

    next_lockfile = lockfile_path.parent / (
        transaction_root.name + _TRANSACTION_LOCKFILE_SUFFIX
    )
    save_lockfile(lockfile, next_lockfile)
    payload: dict[str, Any] = {
        "checkouts": checkouts,
        "lockfile_sha256": _hash_file(next_lockfile),
        "transaction": transaction_root.name,
        "version": _TRANSACTION_JOURNAL_VERSION,
    }
    if manifest_change is not None:
        payload["manifest"] = _stage_manifest_change(
            manifest_change, transaction_root.name
        )
        payload["version"] = _MANIFEST_JOURNAL_VERSION
    _fsync_directory(lockfile_path.parent)
    _lock_path, journal_path = _project_state_paths(lockfile_path.parent)
    _write_transaction_journal(journal_path, payload)
    return journal_path, next_lockfile


def _read_transaction_journal(journal_path: Path) -> dict[str, Any]:
    if journal_path.is_symlink() or not journal_path.is_file():
        raise RuntimeError(
            f"Package transaction journal is not regular: {journal_path}"
        )
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(journal_path, flags)
    try:
        _validate_state_file(journal_path, fd)
        info = os.fstat(fd)
        if info.st_size > 128 * 1024:
            raise RuntimeError("Package transaction journal is too large")
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            fd = -1
            payload = json.load(handle)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("Package transaction journal is invalid") from exc
    finally:
        if fd >= 0:
            os.close(fd)
    if not isinstance(payload, dict):
        raise RuntimeError("Package transaction journal is invalid")
    return payload


def _validated_manifest_record(payload: dict[str, Any]) -> tuple[str, str] | None:
    """The (new, old) geno.toml digests of a version 3 journal, else ``None``."""
    if payload["version"] != _MANIFEST_JOURNAL_VERSION:
        return None
    record = payload.get("manifest")
    if isinstance(record, dict):
        new_sha256 = record.get("new_sha256")
        old_sha256 = record.get("old_sha256")
        if (
            isinstance(new_sha256, str)
            and isinstance(old_sha256, str)
            and _SHA256_RE.fullmatch(new_sha256)
            and _SHA256_RE.fullmatch(old_sha256)
        ):
            return new_sha256, old_sha256
    raise RuntimeError("Package transaction journal has an invalid manifest record")


def _validated_journal_records(
    payload: dict[str, Any],
) -> tuple[
    str, str, list[tuple[int, str, bool, str, str | None]], tuple[str, str] | None
]:
    if type(payload.get("version")) is not int or payload["version"] not in (
        _TRANSACTION_JOURNAL_VERSION,
        _MANIFEST_JOURNAL_VERSION,
    ):
        raise RuntimeError("Unsupported package transaction journal version")
    manifest_record = _validated_manifest_record(payload)
    transaction = payload.get("transaction")
    lockfile_sha256 = payload.get("lockfile_sha256")
    raw_checkouts = payload.get("checkouts")
    if not isinstance(transaction, str) or not _TRANSACTION_NAME_RE.fullmatch(
        transaction
    ):
        raise RuntimeError("Package transaction journal has an invalid directory")
    if not isinstance(lockfile_sha256, str) or not _SHA256_RE.fullmatch(
        lockfile_sha256
    ):
        raise RuntimeError("Package transaction journal has an invalid lock digest")
    if not isinstance(raw_checkouts, list) or len(raw_checkouts) > 1024:
        raise RuntimeError("Package transaction journal has invalid checkouts")

    records: list[tuple[int, str, bool, str, str | None]] = []
    names: set[str] = set()
    for expected_index, item in enumerate(raw_checkouts):
        if not isinstance(item, dict):
            raise RuntimeError("Package transaction journal has invalid checkouts")
        index = item.get("index")
        name = item.get("name")
        had_destination = item.get("had_destination")
        content_hash = item.get("content_hash")
        old_content_hash = item.get("old_content_hash")
        if type(index) is not int or index != expected_index:
            raise RuntimeError("Package transaction journal has invalid checkout order")
        if not isinstance(name, str):
            raise RuntimeError(
                "Package transaction journal has invalid dependency name"
            )
        try:
            validate_dependency_name(name)
        except ValueError as exc:
            raise RuntimeError(
                "Package transaction journal has invalid dependency name"
            ) from exc
        if name in names or type(had_destination) is not bool:
            raise RuntimeError("Package transaction journal has invalid checkouts")
        if not isinstance(content_hash, str) or not _SHA256_RE.fullmatch(content_hash):
            raise RuntimeError("Package transaction journal has invalid content hash")
        if had_destination:
            if not isinstance(old_content_hash, str) or not _SHA256_RE.fullmatch(
                old_content_hash
            ):
                raise RuntimeError("Package transaction journal has invalid old hash")
        elif old_content_hash is not None:
            raise RuntimeError("Package transaction journal has unexpected old hash")
        names.add(name)
        records.append((index, name, had_destination, content_hash, old_content_hash))
    return transaction, lockfile_sha256, records, manifest_record


def _safe_transaction_root(root: Path, transaction_name: str) -> Path | None:
    modules_dir = root / "geno_modules"
    _ensure_modules_dir_safe(modules_dir)
    transaction_root = modules_dir / transaction_name
    if transaction_root.is_symlink():
        raise RuntimeError("Package recovery data is unsafe")
    if not transaction_root.exists():
        return None
    if not transaction_root.is_dir():
        raise RuntimeError("Package recovery data is unsafe")
    resolved = transaction_root.resolve()
    if not resolved.is_relative_to(modules_dir.resolve()):
        raise RuntimeError("Package recovery data escapes geno_modules")
    return resolved


def _scavenge_orphan_transactions(root: Path) -> None:
    """Remove crash leftovers while the external project lock is held."""
    uid = _current_uid()
    changed_root = False
    for candidate in root.iterdir():
        suffix = next(
            (
                suffix
                for suffix in _TRANSACTION_ROOT_SUFFIXES
                if candidate.name.endswith(suffix)
            ),
            None,
        )
        if suffix is None:
            continue
        transaction_name = candidate.name[: -len(suffix)]
        if not _TRANSACTION_NAME_RE.fullmatch(transaction_name):
            continue
        if candidate.is_symlink() or not candidate.is_file():
            raise RuntimeError(f"Orphan package marker is unsafe: {candidate}")
        info = candidate.stat()
        if not stat.S_ISREG(info.st_mode) or (uid is not None and info.st_uid != uid):
            raise RuntimeError(f"Orphan package marker is unsafe: {candidate}")
        candidate.unlink()
        changed_root = True

    modules_dir = root / "geno_modules"
    if modules_dir.exists() or modules_dir.is_symlink():
        _ensure_modules_dir_safe(modules_dir)
        changed_modules = False
        for candidate in modules_dir.iterdir():
            if not _TRANSACTION_NAME_RE.fullmatch(candidate.name):
                continue
            if candidate.is_symlink() or not candidate.is_dir():
                raise RuntimeError(f"Orphan package transaction is unsafe: {candidate}")
            info = candidate.stat()
            if uid is not None and info.st_uid != uid:
                raise RuntimeError(f"Orphan package transaction is unsafe: {candidate}")
            if not candidate.resolve().is_relative_to(modules_dir.resolve()):
                raise RuntimeError(f"Orphan package transaction escapes: {candidate}")
            _cleanup_transaction(candidate)
            changed_modules = True
        if changed_modules:
            _fsync_directory(modules_dir)
    if changed_root:
        _fsync_directory(root)


def _restore_manifest(
    manifest_path: Path, backup: Path, new_sha256: str, old_sha256: str
) -> None:
    """Put back the geno.toml that an uncommitted transaction replaced.

    Only the manifest the transaction published is replaced. Anything else is
    the previous manifest already, or an edit made since, and is kept.
    """
    if new_sha256 == old_sha256:
        return
    current = (
        _hash_file(manifest_path)
        if manifest_path.is_file() and not manifest_path.is_symlink()
        else None
    )
    if current != new_sha256:
        if current != old_sha256:
            _LOGGER.warning(
                "%s changed after an interrupted package transaction; keeping "
                "it as it is. Check its dependencies.",
                manifest_path,
            )
        return
    if backup.is_symlink() or not backup.is_file() or _hash_file(backup) != old_sha256:
        raise RuntimeError(
            f"Package transaction cannot restore {manifest_path.name}: its saved "
            "copy is missing or corrupt"
        )
    _replace_keeping_mode(backup, manifest_path)
    _fsync_directory(manifest_path.parent)


def _remove_transaction_root_files(root: Path, transaction_name: str) -> None:
    """Remove what a finished transaction left beside geno.toml, best effort."""
    try:
        for suffix in _TRANSACTION_ROOT_SUFFIXES:
            (root / (transaction_name + suffix)).unlink(missing_ok=True)
        _fsync_directory(root)
    except OSError as exc:
        _LOGGER.warning(
            "Could not clean package transaction files %s in %s: %s",
            transaction_name,
            root,
            exc,
        )


def _recover_project_transaction(root: Path, journal_path: Path) -> bool:
    """Roll back an uncommitted publish or finalize a committed one."""
    if not journal_path.exists() and not journal_path.is_symlink():
        return False
    payload = _read_transaction_journal(journal_path)
    transaction_name, target_digest, records, manifest_record = (
        _validated_journal_records(payload)
    )
    transaction_root = _safe_transaction_root(root, transaction_name)
    next_lockfile = root / (transaction_name + _TRANSACTION_LOCKFILE_SUFFIX)
    lockfile_path = root / "geno.lock"
    target_is_current = (
        lockfile_path.is_file()
        and not lockfile_path.is_symlink()
        and _hash_file(lockfile_path) == target_digest
    )

    # os.replace(next_lockfile, lockfile_path) is the commit point. Checking the
    # staged file as well as the target digest distinguishes a same-lockfile
    # reinstall that crashed before the replace from a committed transaction.
    next_exists = next_lockfile.exists() or next_lockfile.is_symlink()
    if next_exists:
        if next_lockfile.is_symlink() or not next_lockfile.is_file():
            raise RuntimeError("Package transaction lockfile is unsafe")
        if _hash_file(next_lockfile) != target_digest:
            raise RuntimeError("Package transaction lockfile is corrupt")

    commit_marker_consumed = not next_exists
    committed = target_is_current and commit_marker_consumed
    if commit_marker_consumed and not committed:
        raise RuntimeError("Package transaction commit state is inconsistent")
    modules_dir = root / "geno_modules"

    if committed:
        for _index, name, _had_destination, content_hash, _old_hash in records:
            destination = modules_dir / name
            _ensure_dependency_dir_contained(destination, modules_dir, name)
            if (
                not destination.is_dir()
                or compute_content_hash(destination) != content_hash
            ):
                raise RuntimeError(
                    f"Committed package transaction is incomplete for '{name}'"
                )
        _fsync_directory(modules_dir)
        _fsync_directory(root)
        _remove_transaction_journal(journal_path)
        # geno.toml was replaced before the commit point, so it is already the
        # committed one; only the saved copy of its predecessor is left over.
        _remove_transaction_root_files(root, transaction_name)
        if transaction_root is not None:
            _cleanup_transaction(transaction_root)
        return True

    if transaction_root is None:
        raise RuntimeError("Package recovery data is missing")

    staged_dir = transaction_root / "staged"
    backups_dir = transaction_root / "backups"
    if staged_dir.is_symlink() or backups_dir.is_symlink():
        raise RuntimeError("Package recovery directories are unsafe")
    for index, name, had_destination, content_hash, old_content_hash in reversed(
        records
    ):
        destination = modules_dir / name
        staged = staged_dir / name
        backup = backups_dir / f"{index}-{name}"
        for candidate in (destination, staged, backup):
            if candidate.is_symlink():
                raise RuntimeError("Package recovery path is a symlink")
        destination_exists = destination.exists()
        staged_exists = staged.exists()
        backup_exists = backup.exists()
        if staged_exists and compute_content_hash(staged) != content_hash:
            raise RuntimeError(
                f"Package transaction staged data is corrupt for '{name}'"
            )
        if had_destination:
            assert old_content_hash is not None
            if backup_exists:
                if compute_content_hash(backup) != old_content_hash:
                    raise RuntimeError(
                        f"Package transaction backup is corrupt for '{name}'"
                    )
                if destination_exists and staged_exists:
                    raise RuntimeError(
                        f"Package transaction has ambiguous dependency '{name}'"
                    )
                if destination_exists:
                    _remove_checkout(destination)
                backup.rename(destination)
            elif not destination_exists:
                raise RuntimeError(
                    f"Package transaction cannot restore dependency '{name}'"
                )
            elif compute_content_hash(destination) != old_content_hash:
                raise RuntimeError(
                    f"Package transaction restored data is corrupt for '{name}'"
                )
        elif backup_exists:
            raise RuntimeError(
                f"Package transaction has unexpected backup for '{name}'"
            )
        elif destination_exists:
            if staged_exists:
                raise RuntimeError(
                    f"Package transaction has ambiguous dependency '{name}'"
                )
            _remove_checkout(destination)
    _fsync_directory(modules_dir)
    staged_manifest = root / (transaction_name + _TRANSACTION_MANIFEST_SUFFIX)
    if manifest_record is not None and not staged_manifest.exists():
        # Publishing consumes the staged file. Until then the live manifest
        # belongs to the editor, even if its bytes happen to match our proposal.
        new_sha256, old_sha256 = manifest_record
        _restore_manifest(
            root / "geno.toml",
            root / (transaction_name + _TRANSACTION_MANIFEST_BACKUP_SUFFIX),
            new_sha256,
            old_sha256,
        )
    _remove_transaction_journal(journal_path)
    _remove_transaction_root_files(root, transaction_name)
    _cleanup_transaction(transaction_root)
    return False


def _prepare_dependency_checkout(
    *,
    name: str,
    dep: Dependency,
    destination: Path,
    transaction_root: Path,
    locked: LockedDependency | None,
) -> _PreparedCheckout:
    ref = dep.tag or dep.branch
    _validate_git_url(dep.git)
    _validate_git_ref(ref, "git tag" if dep.tag else "git branch")
    staged_parent = transaction_root / "staged"
    staged_parent.mkdir(parents=True, exist_ok=True)
    staged = staged_parent / name
    clone_ref = _TAG_REF_PREFIX + dep.tag if dep.tag else dep.branch

    if _lock_matches_manifest(dep, locked):
        assert locked is not None
        _validate_git_commit(locked.commit)
        _git_clone(dep.git, staged, clone_ref, depth=None)
        _git_checkout_commit(staged, locked.commit)
    else:
        _git_clone(dep.git, staged, clone_ref)

    commit = _git_head_commit(staged)
    _validate_git_commit(commit)
    if locked is not None and _lock_matches_manifest(dep, locked):
        if commit.casefold() != locked.commit.casefold():
            raise RuntimeError(
                f"Dependency '{name}' checked-out commit does not match geno.lock"
            )

    content_hash = compute_content_hash(staged)
    expected_content_hash = content_hash
    if locked is not None and locked.content_hash_version == 1:
        expected_content_hash = compute_legacy_content_hash(staged)
    if (
        locked is not None
        and _lock_matches_manifest(dep, locked)
        and locked.content_hash
        and expected_content_hash != locked.content_hash
    ):
        # The commit was checked above, so an old lock written under a setting
        # that converts line endings is the likely innocent cause.
        raise RuntimeError(
            f"Dependency '{name}' content does not match geno.lock. If the lock "
            "was written by an older Geno with core.autocrlf enabled, "
            f"'geno update {name}' rewrites its entry."
        )

    return _PreparedCheckout(
        name=name,
        destination=destination,
        staged=staged,
        locked=LockedDependency(
            name=name,
            git=dep.git,
            commit=commit,
            branch=dep.branch,
            tag=dep.tag or "",
            content_hash=content_hash,
            content_hash_version=2,
        ),
    )


def _publish_transaction(
    prepared: list[_PreparedCheckout],
    lockfile: Lockfile,
    lockfile_path: Path,
    transaction_root: Path,
    manifest_change: _ManifestChange | None = None,
) -> None:
    """Publish staged checkouts, the lockfile and, for an add, geno.toml.

    Replacing geno.lock is the commit point. Everything before it, including
    the new geno.toml, is undone by recovery from the journal, whether this
    call fails or the process dies.
    """
    for checkout in prepared:
        lockfile.dependencies[checkout.name] = checkout.locked

    backups = transaction_root / "backups"
    backups.mkdir(parents=True, exist_ok=True)
    root = lockfile_path.parent
    _lock_path, journal_path = _project_state_paths(root)
    next_lockfile = root / (transaction_root.name + _TRANSACTION_LOCKFILE_SUFFIX)
    try:
        returned_journal_path, returned_next_lockfile = _begin_transaction_journal(
            prepared,
            lockfile,
            lockfile_path,
            transaction_root,
            manifest_change,
        )
        assert returned_journal_path == journal_path
        assert returned_next_lockfile == next_lockfile
        if manifest_change is not None:
            # The journal is durable, so recovery can now put the old one back.
            if not _manifest_is_unchanged(manifest_change):
                raise _manifest_changed_error(manifest_change)
            _replace_keeping_mode(
                root / (transaction_root.name + _TRANSACTION_MANIFEST_SUFFIX),
                manifest_change.path,
            )
            _fsync_directory(root)
        for index, checkout in enumerate(prepared):
            if checkout.had_destination:
                assert checkout.backup == backups / f"{index}-{checkout.name}"
                checkout.destination.rename(checkout.backup)
            checkout.staged.rename(checkout.destination)
        _fsync_directory(backups)
        _fsync_directory(transaction_root / "staged")
        _fsync_directory(lockfile_path.parent / "geno_modules")
        os.replace(next_lockfile, lockfile_path)
        _fsync_directory(root)
    except BaseException:
        if journal_path.exists() or journal_path.is_symlink():
            try:
                _recover_project_transaction(root, journal_path)
            except BaseException as recovery_error:
                raise RuntimeError(
                    "Package transaction failed and automatic recovery could not "
                    f"complete; recovery data remains in {transaction_root}"
                ) from recovery_error
        else:
            # No journal, so geno.toml and the checkouts were never touched.
            _remove_transaction_root_files(root, transaction_root.name)
            _cleanup_transaction(transaction_root)
        raise
    _remove_transaction_journal(journal_path)
    _remove_transaction_root_files(root, transaction_root.name)
    _cleanup_transaction(transaction_root)


def _remove_unneeded_dependencies(
    needed: Collection[str], lockfile: Lockfile, modules_dir: Path, *, asked: bool
) -> None:
    """Drop what ``lockfile`` has and neither geno.toml nor a package needs.

    A package directory without a lock entry was not installed by Geno, and one
    whose contents changed holds someone's work, so both are left alone. A
    checkout goes before the caller saves the lockfile: if that is interrupted,
    the entry is still there for the next install. What is removed is not
    mentioned if it was ``asked`` for.
    """

    def is_as_installed(directory: Path, locked: LockedDependency) -> bool:
        try:
            return _locked_content_hash_matches(directory, locked)
        except (OSError, RuntimeError):
            return False  # A tree that cannot be hashed was changed too.

    declared = [modules_dir / name for name in needed if (modules_dir / name).exists()]
    for name in list(lockfile.dependencies):
        if name in needed:
            continue
        locked = lockfile.dependencies.pop(name)
        dep_dir = modules_dir / name
        # Names that differ only in case share a directory on some filesystems.
        installed = (
            dep_dir.is_dir()
            and not dep_dir.is_symlink()
            and not any(dep_dir.samefile(path) for path in declared)
        )
        if installed and not is_as_installed(dep_dir, locked):
            _LOGGER.warning(
                "Dependency '%s' is no longer declared in geno.toml or needed by a "
                "package, but %s has changed since it was installed. Keeping the "
                "directory; delete it if you do not need the changes.",
                name,
                dep_dir,
            )
            continue
        if not asked:
            _LOGGER.warning(
                "Dependency '%s' is no longer declared in geno.toml or needed by a "
                "package. Removing it.",
                name,
            )
        if installed:
            _remove_checkout(dep_dir)


def _is_installed_as_locked(
    dep: Dependency, dep_dir: Path, locked: LockedDependency | None
) -> bool:
    """Whether ``dep_dir`` holds the commit that geno.lock records for ``dep``."""
    if locked is None or not _lock_matches_manifest(dep, locked):
        return False
    _validate_git_commit(locked.commit)
    if not dep_dir.exists():
        return False
    if not locked.content_hash:
        _LOGGER.warning(
            "Dependency '%s' is from an old lockfile without "
            "a content hash. Replacing it before backfilling.",
            dep.name,
        )
        return False
    # A v1 match is ambiguous by construction. Always stage the exact locked
    # commit and migrate it to v2 instead of trusting the installed tree
    # indefinitely.
    if locked.content_hash_version != 2 or not _locked_content_hash_matches(
        dep_dir, locked
    ):
        _LOGGER.warning(
            "Dependency '%s' has an outdated or mismatched content hash. Replacing it.",
            dep.name,
        )
        return False
    try:
        installed_commit = _git_head_commit(dep_dir)
    except RuntimeError:
        _LOGGER.warning(
            "Dependency '%s' has unverifiable Git metadata. Replacing it.", dep.name
        )
        return False
    if installed_commit.casefold() != locked.commit.casefold():
        _LOGGER.warning(
            "Dependency '%s' is not at the locked commit. Replacing it.", dep.name
        )
        return False
    return True


def _check_request(
    request: _Request, needed: Mapping[str, _Request], *, limit: int
) -> bool:
    """Whether the package of ``request`` is new, and not one of ``needed``."""
    dep = request.dep
    if dep.problem is not None:
        raise ValueError(f"Package '{request.package}' cannot be used: {dep.problem}")
    earlier = needed.get(dep.name)
    if earlier is not None:
        if not request.agrees_with(earlier):
            raise ValueError(
                f"Two requests for the package '{dep.name}' do not agree: {earlier}, "
                f"and {request}. Only one version of a package can be installed, so "
                "both must ask for the same one"
            )
        return False
    if request.package is not None and len(needed) >= limit:
        raise ValueError(f"The dependencies need more than {limit} packages")
    ref = dep.tag or dep.branch
    _validate_git_url(dep.git)
    _validate_git_ref(ref, "git tag" if dep.tag else "git branch")
    return True


def _sync_packages(
    root: Path,
    manifest_change: _ManifestChange | None = None,
    *,
    updating: Callable[[str], bool] = lambda _name: False,
    required: str | None = None,
    removing: bool = False,
) -> list[tuple[str, bool]]:
    """Install what geno.toml declares and what those packages need in turn.

    A package that is at the commit in geno.lock stays as it is, unless
    ``updating`` says to fetch its ref again. With a ``manifest_change``,
    geno.toml is replaced in the same transaction as the checkouts and the
    lockfile. ``required`` names a package that must be among them, and
    ``removing`` says that the change is there to remove one.

    Returns each package that was fetched, and whether its commit is new.
    """
    manifest = (
        manifest_change.manifest
        if manifest_change is not None
        else parse_manifest(root / "geno.toml")
    )
    lockfile = parse_lockfile(root / "geno.lock")
    modules_dir = root / "geno_modules"

    fetched: list[tuple[str, bool]] = []
    prepared: list[_PreparedCheckout] = []
    transaction_root: Path | None = None
    needed: dict[str, _Request] = {}
    requests = [_Request(dep) for dep in manifest.dependencies.values()]

    try:
        if modules_dir.exists() or modules_dir.is_symlink():
            _ensure_modules_dir_safe(modules_dir)
        # Grows by the dependencies of each package, whose own come last.
        for request in requests:
            if not _check_request(request, needed, limit=_MAX_NEEDED_PACKAGES):
                continue
            dep, name = request.dep, request.dep.name
            needed[name] = request
            tree = dep_dir = modules_dir / name
            if dep_dir.exists() or dep_dir.is_symlink():
                _ensure_dependency_dir_contained(dep_dir, modules_dir, name)
            locked = lockfile.dependencies.get(name)
            if updating(name) or not _is_installed_as_locked(dep, dep_dir, locked):
                if transaction_root is None:
                    transaction_root = _create_transaction_root(modules_dir)
                checkout = _prepare_dependency_checkout(
                    name=name,
                    dep=dep,
                    destination=dep_dir,
                    transaction_root=transaction_root,
                    locked=None if updating(name) else locked,
                )
                prepared.append(checkout)
                fetched.append(
                    (name, locked is None or checkout.locked.commit != locked.commit)
                )
                tree = checkout.staged
            package_manifest = _parse_dependency_manifest(tree)
            if package_manifest is not None:
                requests.extend(
                    _Request(needed_dep, name)
                    for needed_dep in package_manifest.dependencies.values()
                )
        if required is not None and required not in needed:
            raise KeyError(f"Dependency '{required}' not found in geno.toml")
        if manifest_change is not None and not _manifest_is_unchanged(manifest_change):
            raise _manifest_changed_error(manifest_change)
        _remove_unneeded_dependencies(needed, lockfile, modules_dir, asked=removing)
    except BaseException:
        if transaction_root is not None:
            _cleanup_transaction(transaction_root)
        raise

    if transaction_root is None:
        if manifest_change is not None:
            # Nothing was staged: every dependency already matches its lock
            # entry and checkout, so one atomic write is the whole change.
            if not _manifest_is_unchanged(manifest_change):
                raise _manifest_changed_error(manifest_change)
            atomic_write_text(manifest_change.path, manifest_change.text, newline="")
        save_lockfile(lockfile, root / "geno.lock")
    else:
        _publish_transaction(
            prepared,
            lockfile,
            root / "geno.lock",
            transaction_root,
            manifest_change,
        )
    return fetched


def install(project_root: Path | None = None) -> list[str]:
    """Install the dependencies declared in geno.toml, and theirs in turn.

    A dependency that is no longer needed is removed from geno.lock and
    geno_modules.

    Returns list of installed dependency names.
    """
    root = (project_root or find_project_root()).resolve()
    with _package_transaction_locks(root):
        return _install_locked(root)


def _install_locked(
    root: Path, manifest_change: _ManifestChange | None = None
) -> list[str]:
    """Install what geno.toml declares, or what ``manifest_change`` would declare."""
    return [name for name, _new in _sync_packages(root, manifest_change)]


def add(
    name: str,
    git_url: str,
    branch: str = "main",
    tag: str | None = None,
    project_root: Path | None = None,
) -> list[str]:
    """Add a dependency to geno.toml and install it, with what it needs.

    Returns list of installed dependency names.
    """
    root = (project_root or find_project_root()).resolve()
    with _package_transaction_locks(root):
        return _add_locked(name, git_url, branch, tag, root)


def _add_locked(
    name: str, git_url: str, branch: str, tag: str | None, root: Path
) -> list[str]:
    validate_dependency_name(name)
    _validate_git_url(git_url)
    _validate_git_ref(branch, "git branch")
    if tag is not None:
        _validate_git_ref(tag, "git tag")
        if branch != "main":
            raise ValueError("Dependency cannot specify both a branch and a tag")
    manifest_path = root / "geno.toml"
    # Read the bytes first: if the file changes before it is parsed, the check
    # at publication sees the difference and refuses, instead of overwriting it.
    original = read_manifest_bytes(manifest_path)
    parse_manifest(manifest_path)
    text = set_dependency(
        original.decode("utf-8"),
        Dependency(name=name, git=git_url, branch=branch, tag=tag),
    )
    # geno.toml is not written here. The install transaction publishes it after
    # the journal that can restore it is durable, so neither a failure nor a
    # killed process leaves it declaring a dependency that was rolled back
    # (M-16, #251).
    return _install_locked(root, _ManifestChange(text, manifest_path, original))


def remove(name: str, project_root: Path | None = None) -> list[str]:
    """Remove a dependency from geno.toml, with what only it needed.

    Returns list of dependency names that are no longer in geno.lock. ``name``
    is not among them while another package needs it.
    """
    root = (project_root or find_project_root()).resolve()
    with _package_transaction_locks(root):
        return _remove_locked(name, root)


def _remove_locked(name: str, root: Path) -> list[str]:
    manifest_path = root / "geno.toml"
    original = read_manifest_bytes(manifest_path)
    if name not in parse_manifest(manifest_path).dependencies:
        raise ValueError(f"geno.toml does not declare the dependency '{name}'")
    text = remove_dependency(original.decode("utf-8"), name)
    before = {name, *parse_lockfile(root / "geno.lock").dependencies}
    _sync_packages(root, _ManifestChange(text, manifest_path, original), removing=True)
    return sorted(before - set(parse_lockfile(root / "geno.lock").dependencies))


def update(name: str | None = None, project_root: Path | None = None) -> list[str]:
    """Update one or all dependencies, direct or not, to latest commits.

    Returns list of updated dependency names.
    """
    root = (project_root or find_project_root()).resolve()
    with _package_transaction_locks(root):
        return _update_locked(name, root)


def _update_locked(name: str | None, root: Path) -> list[str]:
    if name is not None and not (
        name in parse_manifest(root / "geno.toml").dependencies
        or name in parse_lockfile(root / "geno.lock").dependencies
    ):
        raise KeyError(f"Dependency '{name}' not found in geno.toml")
    fetched = _sync_packages(
        root,
        updating=lambda package: name is None or package == name,
        required=name,
    )
    return [package for package, new in fetched if new]


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

_GIT_REMOTE_FORBIDDEN_RE = re.compile(r"[\000-\037\177\s]")
_GIT_SCP_REMOTE_RE = re.compile(r"^git@(?P<host>[A-Za-z0-9.-]+):(?P<path>.+)$")
_GIT_HOST_RE = re.compile(r"^[A-Za-z0-9.-]+$")
_GIT_REF_MAX_LENGTH = 255
_GIT_REF_FORBIDDEN_RE = re.compile(r"[\000-\037\177\s~^:?*\[]")
_GIT_COMMIT_RE = re.compile(r"^(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})$")


def _ensure_modules_dir_safe(modules_dir: Path) -> None:
    """Refuse dependency roots that redirect installs outside the project."""
    if modules_dir.is_symlink():
        raise RuntimeError(f"Dependency root is a symlink: {modules_dir}")
    if modules_dir.exists() and not modules_dir.is_dir():
        raise RuntimeError(f"Dependency root is not a directory: {modules_dir}")


def _ensure_dependency_dir_contained(
    dep_dir: Path, modules_dir: Path, name: str
) -> None:
    """Refuse dependency paths that escape geno_modules via symlinks."""
    _ensure_modules_dir_safe(modules_dir)
    modules_root = modules_dir.resolve()
    resolved = dep_dir.resolve()
    if dep_dir.is_symlink() or not resolved.is_relative_to(modules_root):
        raise RuntimeError(
            f"Dependency '{name}' path escapes geno_modules or is a symlink: {dep_dir}"
        )
    if dep_dir.exists() and not dep_dir.is_dir():
        raise RuntimeError(f"Dependency '{name}' path is not a directory: {dep_dir}")


def _validate_git_url(url: str) -> None:
    """Reject dependency remotes that are unsafe to pass to git."""

    def invalid() -> NoReturn:
        raise ValueError(
            "Invalid git URL. Expected a credential-free https://, ssh://, "
            "or git@host:path remote with a valid host."
        )

    def validate_host(host: str | None) -> None:
        if host is None or not host:
            invalid()
        if host.startswith("-") or host.endswith("-"):
            invalid()
        if not _GIT_HOST_RE.fullmatch(host):
            invalid()
        for label in host.split("."):
            if not label or label.startswith("-") or label.endswith("-"):
                invalid()

    def validate_path(path: str) -> None:
        if not path or path in {"/", "."}:
            invalid()
        if path.startswith("-") or path.startswith("/-"):
            invalid()

    if not url or _GIT_REMOTE_FORBIDDEN_RE.search(url):
        invalid()

    scp_match = _GIT_SCP_REMOTE_RE.fullmatch(url)
    if scp_match:
        validate_host(scp_match.group("host"))
        validate_path(scp_match.group("path"))
        return

    parsed = urlsplit(url)
    if parsed.scheme not in {"https", "ssh"}:
        invalid()
    if parsed.password is not None:
        invalid()
    if parsed.scheme == "https" and parsed.username is not None:
        invalid()
    if parsed.query or parsed.fragment:
        invalid()
    validate_host(parsed.hostname)
    validate_path(parsed.path)


def _same_git_url(first: str, second: str) -> bool:
    """Whether two remotes differ at most in a final ``/`` or ``.git``."""

    def spelled(url: str) -> str:
        return url.rstrip("/").removesuffix(".git")

    return spelled(first) == spelled(second)


def _validate_git_ref(ref: str, kind: str = "git ref") -> None:
    """Reject branch/tag refs that are unsafe to pass to git commands."""
    if not ref:
        raise ValueError(f"Invalid {kind}: ref must not be empty")
    if len(ref) > _GIT_REF_MAX_LENGTH:
        raise ValueError(
            f"Invalid {kind}: ref exceeds {_GIT_REF_MAX_LENGTH} characters"
        )
    if ref.startswith("-"):
        raise ValueError(f"Invalid {kind}: ref must not start with '-'")
    if ref.startswith("/") or ref.endswith("/") or "//" in ref:
        raise ValueError(f"Invalid {kind}: ref contains an unsafe path separator")
    if "\\" in ref or ".." in ref or "@{" in ref:
        raise ValueError(f"Invalid {kind}: ref contains an unsafe sequence")
    if ref.endswith("."):
        raise ValueError(f"Invalid {kind}: ref must not end with '.'")
    if _GIT_REF_FORBIDDEN_RE.search(ref):
        raise ValueError(f"Invalid {kind}: ref contains unsafe characters")
    for component in ref.split("/"):
        if component in {"", ".", ".."}:
            raise ValueError(f"Invalid {kind}: ref contains unsafe path components")
        if component.startswith(".") or component.endswith(".lock"):
            raise ValueError(f"Invalid {kind}: ref contains unsafe path components")


def _validate_git_commit(commit: str) -> None:
    """Reject lockfile commits that are not hex object IDs."""
    if not _GIT_COMMIT_RE.fullmatch(commit):
        raise ValueError(
            "Invalid git commit: expected a 40 or 64 character hexadecimal object ID"
        )


# Variables that tie git to the caller's repository; git sets some of them for
# its hooks. This is `git rev-parse --local-env-vars` without the two that carry
# command-line configuration, which can hold URL rewrites, plus GIT_NAMESPACE.
_GIT_REPOSITORY_ENV_VARS = (
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_CONFIG",
    "GIT_DIR",
    "GIT_GRAFT_FILE",
    "GIT_IMPLICIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_INTERNAL_SUPER_PREFIX",
    "GIT_NAMESPACE",
    "GIT_NO_REPLACE_OBJECTS",
    "GIT_OBJECT_DIRECTORY",
    "GIT_PREFIX",
    "GIT_REPLACE_REF_BASE",
    "GIT_SHALLOW_FILE",
    "GIT_WORK_TREE",
)

_GIT_CONFIG_OVERRIDES = (
    # Hooks a repository would supply.
    ("core.hooksPath", os.devnull),
    # geno.lock hashes the files as checked out, so a commit must check out the
    # same bytes whatever line endings the user's own configuration asks for.
    ("core.autocrlf", "false"),
    ("core.eol", "lf"),
    ("core.attributesFile", os.devnull),
)


def _git_environment(caller_env: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment for git: the user's, detached from any repository."""
    env = os.environ.copy()
    for name in _GIT_REPOSITORY_ENV_VARS:
        env.pop(name, None)
    env.update(caller_env or {})
    env["GIT_ATTR_NOSYSTEM"] = "1"
    env["GIT_TEMPLATE_DIR"] = ""  # a template can hold info/attributes
    env["GIT_TERMINAL_PROMPT"] = "0"
    # Command-scope configuration overrides every file, and its last entry wins.
    inherited = env.get("GIT_CONFIG_COUNT", "")
    count = int(inherited) if inherited.isdecimal() else 0
    for index, (key, value) in enumerate(_GIT_CONFIG_OVERRIDES, start=count):
        env[f"GIT_CONFIG_KEY_{index}"] = key
        env[f"GIT_CONFIG_VALUE_{index}"] = value
    env["GIT_CONFIG_COUNT"] = str(count + len(_GIT_CONFIG_OVERRIDES))
    # What a caller's `git -c` exported is read after those entries.
    parameters = env.get("GIT_CONFIG_PARAMETERS")
    if parameters:
        overrides = [f"'{key}={value}'" for key, value in _GIT_CONFIG_OVERRIDES]
        env["GIT_CONFIG_PARAMETERS"] = " ".join([parameters, *overrides])
    return env


def _run_git(
    cmd: list[str], timeout: int = 60, **kwargs
) -> subprocess.CompletedProcess:
    """Run a git command with user-friendly error wrapping."""
    git_env = _git_environment(kwargs.pop("env", None))
    try:
        return subprocess.run(  # noqa: S603
            cmd,
            check=True,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=git_env,
            **kwargs,
        )
    except subprocess.CalledProcessError as e:
        detail = e.stderr.strip() if e.stderr else str(e)
        raise RuntimeError(
            f"Git command failed: {' '.join(cmd[:3])}...\n{detail}"
        ) from e
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(
            f"Git command timed out after {timeout}s: {' '.join(cmd[:3])}... "
            "(the remote may be unreachable or too slow)"
        ) from e


# ---------------------------------------------------------------------------
# Git helpers
# ---------------------------------------------------------------------------


def _lock_matches_manifest(dep: Dependency, locked: LockedDependency | None) -> bool:
    """Return whether a lockfile entry still matches the manifest dependency."""
    return locked is not None and (
        locked.git == dep.git
        and locked.branch == dep.branch
        and locked.tag == (dep.tag or "")
    )


def _locked_content_hash_matches(directory: Path, locked: LockedDependency) -> bool:
    if locked.content_hash_version == 1:
        return bool(compute_legacy_content_hash(directory) == locked.content_hash)
    return bool(compute_content_hash(directory) == locked.content_hash)


_TAG_REF_PREFIX = "refs/tags/"


def _git_clone(url: str, dest: Path, ref: str, depth: int | None = 1) -> None:
    """Clone ``ref``, a branch name or a tag as ``refs/tags/<name>``."""
    _validate_git_url(url)
    _validate_git_ref(ref.removeprefix(_TAG_REF_PREFIX), "git ref")
    dest_preexisted = dest.exists() or dest.is_symlink()
    cmd = [
        "git",
        "clone",
        # A user URL rewrite can select a local repository. Keep its objects
        # private so cleanup never needs to chmod files shared with the source.
        "--no-hardlinks",
        "--branch",
        ref.removeprefix(_TAG_REF_PREFIX),
        "--single-branch",
    ]
    if depth is not None:
        cmd.extend(["--depth", str(depth)])
    cmd.extend([url, str(dest)])
    try:
        _run_git(cmd)
        if ref.startswith(_TAG_REF_PREFIX):
            _git_require_tag(dest, url, ref, depth)
    except BaseException:
        # A clone killed by a timeout (or interrupted) can leave a partial dest
        # directory that poisons subsequent installs; remove it so the next
        # attempt starts from a clean slate.
        if not dest_preexisted and dest.exists():
            shutil.rmtree(dest, ignore_errors=True)
        raise


def _git_require_tag(repo: Path, url: str, tag_ref: str, depth: int | None) -> None:
    """Check out ``tag_ref`` in a clone that took a branch of the same name.

    ``git clone --branch`` prefers a branch to a tag, and leaves HEAD on a
    branch only when it took one.
    """
    head = _run_git(
        ["git", "-C", str(repo), "rev-parse", "--symbolic-full-name", "HEAD"],
        timeout=10,
    )
    if not str(head.stdout).startswith("refs/heads/"):
        return
    fetch_cmd = ["git", "-C", str(repo), "fetch", "--no-tags"]
    if depth is not None:
        fetch_cmd.extend(["--depth", str(depth)])
    _run_git([*fetch_cmd, url, f"+{tag_ref}:{tag_ref}"])
    _run_git(
        ["git", "-C", str(repo), "checkout", "--force", "--detach", tag_ref],
        timeout=30,
    )


def _git_checkout_commit(repo: Path, commit: str) -> None:
    _validate_git_commit(commit)
    _run_git(["git", "-C", str(repo), "checkout", "--force", commit], timeout=30)
    _run_git(["git", "-C", str(repo), "clean", "-ffdx"], timeout=30)


def _git_is_shallow(repo: Path) -> bool:
    result = _run_git(
        ["git", "-C", str(repo), "rev-parse", "--is-shallow-repository"],
        timeout=10,
    )
    return str(result.stdout).strip() == "true"


def _git_head_commit(repo: Path) -> str:
    result = _run_git(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        timeout=10,
    )
    return str(result.stdout).strip()
