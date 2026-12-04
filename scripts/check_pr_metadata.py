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
from typing import Iterator, Sequence

COMMIT_TYPES = ("feat", "fix", "docs", "test", "refactor", "perf", "ci", "chore")
SUBJECT_PATTERN = re.compile(
    rf"^(?:{'|'.join(COMMIT_TYPES)})(?:\([a-z0-9][a-z0-9._/,-]*\))?!?: \S"
)
# Subjects git writes itself.
GENERATED_SUBJECT_PREFIXES = ("Merge ", "Revert ", "fixup! ", "squash! ", "amend! ")

HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+?)\s*$")
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
FIELD_LABEL = re.compile(
    r"^(commands?|results?|skipped checks(?: or local environment constraints)?)"
    r"(?:\s*:\s*(.*)|$)",
    re.I,
)
INLINE_RECORD = re.compile(r"^(?:[-*+] |\d+[.)] )?`([^`]+)`(.*)$")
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


def _markdown_blocks(body: str) -> Iterator[tuple[str, str]]:
    """Yield heading markers, complete fenced blocks, and ordinary text lines."""
    lines = iter(body.splitlines())
    for line in lines:
        if fence := FENCE.match(line):
            marker = fence[1]
            block: list[str] = []
            for inner in lines:
                closing = FENCE.match(inner)
                if closing and closing[1].startswith(marker) and not closing[2].strip():
                    yield "code", "\n".join(block)
                    break
                block.append(inner)
        elif heading := HEADING.match(line):
            yield heading[1], re.sub(r"\s+#+$", "", heading[2])
        else:
            yield "text", line.strip()


def body_errors(body: str) -> list[str]:
    """Check the template fields or inline command/outcome records."""
    level = 0
    field = ""
    recorded: set[str] = set()
    placeholders: set[str] = set()
    for kind, content in _markdown_blocks(body):
        if kind.startswith("#"):
            if not level and content.casefold() == "local validation":
                level = len(kind)
                continue
            if level and len(kind) <= level:
                break
        if not level:
            continue
        placeholders.update(item for item in TEMPLATE_PLACEHOLDERS if item in content)

        if kind != "code":
            label = FIELD_LABEL.fullmatch(content.replace("**", ""))
            if label:
                field = label[1].lower().split()[0].removesuffix("s")
                content = label[2] or ""
            elif kind.startswith("#"):
                field = ""
                continue

        if not content.strip() or field == "skipped":
            continue
        if field == "result":
            recorded.add("result")
        elif field == "command" or kind == "code":
            # A fenced command followed by "Results: ..." is also common.
            if any(
                line.strip() and not line.lstrip().startswith("#")
                for line in content.splitlines()
            ):
                recorded.add("command")
        elif inline := INLINE_RECORD.fullmatch(content):
            recorded.add("command")
            if any(char.isalnum() for char in inline[2]):
                recorded.add("result")

    if not level:
        return ["pull request body has no `Local Validation` section"]
    errors = [
        f"`Local Validation` still contains the template placeholder {item}"
        for item in sorted(placeholders)
    ]
    for name in ("command", "result"):
        if name not in recorded:
            errors.append(
                f"`Local Validation` lists no {name}s: fill in the {name}s field"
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
