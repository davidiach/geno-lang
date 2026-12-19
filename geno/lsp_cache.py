"""Cache primitives for the Geno language server."""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Iterable
from typing import Any, Hashable


class BoundedDict(OrderedDict[Any, Any]):
    """Dict with a max-size cap; evicts least-recently-used entries on insert."""

    def __init__(self, maxsize: int) -> None:
        super().__init__()
        self._maxsize = maxsize
        self._lock = threading.RLock()

    def __getitem__(self, key: Any) -> Any:
        with self._lock:
            value = super().__getitem__(key)
            self.move_to_end(key)
            return value

    def __setitem__(self, key: Any, value: Any) -> None:
        with self._lock:
            exists = key in self
            super().__setitem__(key, value)
            if exists:
                self.move_to_end(key)
            while len(self) > self._maxsize and self:
                self.popitem(last=False)

    def __delitem__(self, key: Any) -> None:
        with self._lock:
            super().__delitem__(key)

    def pop(self, key: Any, *args: Any) -> Any:
        with self._lock:
            return super().pop(key, *args)

    def clear(self) -> None:
        with self._lock:
            super().clear()

    def get(self, key: Any, default: Any = None) -> Any:
        with self._lock:
            if key in self:
                return self[key]
            return default

    def __eq__(self, other: object) -> bool:
        return dict.__eq__(self, other)

    def __ne__(self, other: object) -> bool:
        return dict.__ne__(self, other)

    @property
    def _order(self) -> list[Any]:
        """Snapshot of keys in LRU-to-MRU order."""
        with self._lock:
            return list(self.keys())


def project_view_cache_key(
    project_paths: frozenset[str],
    open_document_paths: Iterable[str],
    open_document_versions: dict[str, int],
) -> tuple[frozenset[str], tuple[tuple[str, int], ...]]:
    """Build a cache key from project membership and open-document revisions."""
    revisions = tuple(
        sorted(
            (path, open_document_versions.get(path, 0))
            for path in open_document_paths
            if path in project_paths
        )
    )
    return project_paths, revisions


def project_view_keys_for_path(
    cache_keys: Iterable[tuple[frozenset[str], Any]],
    path_str: str,
) -> list[tuple[frozenset[str], Any]]:
    """Return project-view cache keys whose project membership includes a path."""
    return [cache_key for cache_key in cache_keys if path_str in cache_key[0]]


def symbol_table_keys_for_path(
    cache_keys: Iterable[Hashable],
    path_str: str,
) -> list[Hashable]:
    """Return symbol-table cache keys whose embedded project paths include a path."""
    stale_keys: list[Hashable] = []
    for cache_key in cache_keys:
        if not isinstance(cache_key, tuple) or len(cache_key) < 2:
            continue
        nested_key = cache_key[1]
        if not isinstance(nested_key, tuple) or not nested_key:
            continue
        project_paths = nested_key[0]
        if path_str in project_paths:
            stale_keys.append(cache_key)
    return stale_keys
