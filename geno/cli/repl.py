"""``geno repl`` — interactive REPL."""

from __future__ import annotations

import sys
from collections.abc import Collection


def start_repl(
    capabilities: Collection[str] | None = None,
    allow_env: Collection[str] | None = None,
) -> None:
    """Start the interactive REPL with the ``--cap`` and ``--allow-env`` grant."""
    from ..host_grant import GrantError, HostGrant
    from ..repl import run_repl

    try:
        grant = HostGrant.from_options("geno repl", capabilities, allow_env)
    except GrantError as error:
        print(f"Error: {error}", file=sys.stderr)
        sys.exit(1)
    run_repl(grant)
