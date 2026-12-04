#!/usr/bin/env python3
"""Check a commit subject, or a pull request title and body, against repo policy.

Commit subjects and pull request titles follow Conventional Commits. A pull
request body carries a filled-in ``Local Validation`` section from
``.github/PULL_REQUEST_TEMPLATE.md``.

    # commit-msg hook
    python3 scripts/check_pr_metadata.py --commit-msg-file .git/COMMIT_EDITMSG

    # hosted pull request check (values arrive through the environment)
    PR_TITLE=... PR_BODY=... PR_AUTHOR=... python3 scripts/check_pr_metadata.py
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path
from typing import Sequence

COMMIT_TYPES = ("feat", "fix", "docs", "test", "refactor", "perf", "ci", "chore")
SUBJECT_PATTERN = re.compile(
    rf"^(?:{'|'.join(COMMIT_TYPES)})(?:\([a-z0-9][a-z0-9._/,-]*\))?!?: \S"
)
# Subjects git writes itself.
GENERATED_SUBJECT_PREFIXES = ("Merge ", "Revert ", "fixup! ", "squash! ", "amend! ")

VALIDATION_HEADING = re.compile(r"^#{1,6}\s*Local Validation\s*$", re.M | re.I)
NEXT_HEADING = re.compile(r"^#{1,6}\s", re.M)
FENCED_BLOCK = re.compile(r"```[^\n]*\n(.*?)```", re.S)
TEMPLATE_PLACEHOLDERS = (
    "<paste local validation results here>",
    "<changed-paths...>",
    "<pytest-targets...>",
)


def subject_errors(subject: str) -> list[str]:
    """Return why *subject* is not an accepted commit subject or PR title."""
    subject = subject.strip()
    if subject.startswith(GENERATED_SUBJECT_PREFIXES):
        return []
    if SUBJECT_PATTERN.match(subject):
        return []
    return [
        f"{subject!r} is not `type(scope): description`; "
        f"type is one of {', '.join(COMMIT_TYPES)}"
    ]


def body_errors(body: str) -> list[str]:
    """Return why *body* does not record local validation."""
    heading = VALIDATION_HEADING.search(body)
    if heading is None:
        return ["pull request body has no `Local Validation` section"]

    following = NEXT_HEADING.search(body, heading.end())
    section = body[heading.end() : following.start() if following else None]

    errors = [
        f"`Local Validation` still contains the template placeholder {placeholder}"
        for placeholder in TEMPLATE_PLACEHOLDERS
        if placeholder in section
    ]
    blocks = [block.strip() for block in FENCED_BLOCK.findall(section)]
    if not any(blocks):
        errors.append(
            "`Local Validation` lists no commands: put the commands you ran "
            "and their results in fenced blocks"
        )
    return errors


def _first_subject_line(message: str) -> str:
    for line in message.splitlines():
        if line.strip() and not line.startswith("#"):
            return line
    return ""


def _parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--commit-msg-file",
        type=Path,
        help="Check the subject line of this commit message file.",
    )
    parser.add_argument("--title", default=os.environ.get("PR_TITLE"))
    parser.add_argument("--body", default=os.environ.get("PR_BODY"))
    parser.add_argument("--author", default=os.environ.get("PR_AUTHOR", ""))
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint."""
    args = _parse_args(sys.argv[1:] if argv is None else argv)

    errors: list[str] = []
    if args.commit_msg_file is not None:
        message = args.commit_msg_file.read_text(encoding="utf-8")
        errors.extend(subject_errors(_first_subject_line(message)))
    elif args.title is None:
        print("nothing to check: pass --commit-msg-file or --title", file=sys.stderr)
        return 2
    elif args.author.endswith("[bot]"):
        print(f"skipping automated pull request from {args.author}")
        return 0
    else:
        errors.extend(subject_errors(args.title))
        errors.extend(body_errors(args.body or ""))

    for error in errors:
        print(f"[FAIL] {error}", file=sys.stderr)
    if not errors:
        print("commit and pull request metadata check passed")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
