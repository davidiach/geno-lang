"""What ``--cap`` and ``--allow-env`` grant where no sandbox worker runs.

``geno test`` (on every backend), ``geno watch --test`` and ``geno repl`` take
the two options of ``geno run`` with the same meaning: the grant is exactly the
``--cap`` list, and ``env_get`` reads only the ``--allow-env`` names. They also
take the same capabilities and the same host bindings as the default ``geno run``
lane, so a program meets the same filesystem roots and write limits in its tests
as when it runs.
"""

from __future__ import annotations

import os
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .capabilities import (
    ISOLATED_RUN_FS_WRITE_LIMIT_BYTES,
    isolated_env_name_error,
    isolated_run_capabilities,
)
from .isolated_host import (
    IsolatedHostBinding,
    IsolatedRunPolicy,
    build_example_interpreter,
    build_host_table,
    isolated_env_snapshot,
    isolated_run_policy_for,
)

if TYPE_CHECKING:
    from .interpreter import Interpreter
    from .sandbox import SandboxConfig


class GrantError(ValueError):
    """``--cap`` or ``--allow-env`` asks for what the command cannot grant."""


# What needs a binding, and so this package in a compiled Python program's process.
_BOUND_CAPABILITIES = frozenset({"env", "fs", "http"})


@dataclass(frozen=True)
class HostGrant:
    """The capabilities of one ``geno test`` or ``geno repl`` session."""

    policy: IsolatedRunPolicy
    allow_env: tuple[str, ...] = ()

    @classmethod
    def default(cls) -> HostGrant:
        """The grant without ``--cap``: ``print``, ``clock`` and ``random``."""
        return cls(IsolatedRunPolicy.default())

    @classmethod
    def from_options(
        cls,
        command: str,
        capabilities: Collection[str] | None,
        allow_env: Collection[str] | None,
    ) -> HostGrant:
        """The grant *command* was asked for. Raises :class:`GrantError`."""
        names = tuple(dict.fromkeys(allow_env or ()))
        for name in names:
            problem = isolated_env_name_error(name)
            if problem is not None:
                raise GrantError(f"--allow-env {name!r} {problem}")
        if names and (capabilities is None or "env" not in capabilities):
            raise GrantError("--allow-env requires --cap env")
        refused = sorted(set(capabilities or ()) - isolated_run_capabilities())
        if refused:
            raise GrantError(
                f"{command} cannot grant {', '.join(map(repr, refused))}. For code "
                f"you trust, use geno run --unsafe --cap {','.join(refused)}"
            )
        try:
            policy = isolated_run_policy_for(
                capabilities, timeout=None, allow_env=names
            )
        except ValueError as exc:
            raise GrantError(str(exc)) from exc
        return cls(policy, names)

    @property
    def capabilities(self) -> frozenset[str]:
        return self.policy.capabilities

    def host_table(
        self, filename: str | Path, project_root: str | Path | None = None
    ) -> dict[str, IsolatedHostBinding]:
        """The host access of the program at *filename*; one write budget each."""
        from ._serve import explicit_fs_roots

        granted = self.capabilities
        return build_host_table(
            self.policy,
            env_snapshot=(
                isolated_env_snapshot(self.allow_env) if "env" in granted else None
            ),
            fs_roots=(
                explicit_fs_roots(
                    str(filename),
                    project_root,
                    None,
                    configured_roots=self.policy.fs_configured_roots,
                )
                if "fs" in granted
                else None
            ),
            max_file_size_bytes=(
                ISOLATED_RUN_FS_WRITE_LIMIT_BYTES if "fs" in granted else 0
            ),
        )

    def interpreter(
        self,
        sandbox_config: SandboxConfig,
        host_table: Mapping[str, IsolatedHostBinding],
    ) -> Interpreter:
        """An interpreter with this grant that checks no examples by itself."""
        return build_example_interpreter(
            self.policy, sandbox_config, host_table, check_examples=False
        )

    def compiled_host_request(
        self, filename: str | Path, project_root: str | Path | None
    ) -> dict[str, Any] | None:
        """What :func:`compiled_host` needs in a compiled program's process."""
        if not self.capabilities & _BOUND_CAPABILITIES:
            return None
        return {
            "import_path": str(Path(__file__).resolve().parents[1]),
            "capabilities": sorted(self.capabilities),
            "allow_env": list(self.allow_env),
            "filename": str(filename),
            "project_root": None if project_root is None else os.fspath(project_root),
        }


def compiled_host(request: Mapping[str, Any]) -> dict[str, IsolatedHostBinding]:
    """The host table a compiled Python test program gets, in its own process."""
    grant = HostGrant.from_options(
        "geno test", request["capabilities"], request["allow_env"]
    )
    return grant.host_table(request["filename"], request["project_root"])
