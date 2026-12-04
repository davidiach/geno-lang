"""Tests for the commit subject and pull request metadata check."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts import check_pr_metadata

ROOT = Path(__file__).resolve().parents[2]

FILLED_BODY = """## Description

Adds a thing.

## Local Validation

Commands:

```text
python3 scripts/local_ci.py changed
```

Results:

```text
- PASS: pytest-changed
```
"""


@pytest.mark.parametrize(
    "subject",
    [
        "feat(parser): add support for string interpolation",
        "fix: quiet CLI broken pipes",
        "perf(compiler): add conservative static copy elision (#289)",
        "fix(deps-dev): bump @vscode/vsce from 4.1.0 to 4.1.1 in /vscode-geno",
        "feat(stdlib,test): add Args/Url/Crypto/Log stdlib modules",
        "refactor(api)!: drop the legacy entrypoint",
        'Revert "feat(parser): add support for string interpolation"',
        "Merge branch 'main' into feature",
        "fixup! feat(parser): add support for string interpolation",
    ],
)
def test_accepted_subjects(subject: str) -> None:
    assert check_pr_metadata.subject_errors(subject) == []


@pytest.mark.parametrize(
    "subject",
    [
        "Add string interpolation",
        "feature(parser): add string interpolation",
        "feat(Parser): add string interpolation",
        "feat(parser) add string interpolation",
        "feat(parser):add string interpolation",
        "feat(parser): ",
        "",
    ],
)
def test_rejected_subjects(subject: str) -> None:
    assert check_pr_metadata.subject_errors(subject)


def test_filled_body_passes() -> None:
    assert check_pr_metadata.body_errors(FILLED_BODY) == []


def test_untouched_template_fails() -> None:
    template = (ROOT / ".github" / "PULL_REQUEST_TEMPLATE.md").read_text(
        encoding="utf-8"
    )

    errors = check_pr_metadata.body_errors(template)

    assert any("<paste local validation results here>" in error for error in errors)


def test_missing_section_fails() -> None:
    assert check_pr_metadata.body_errors("## Description\n\nAdds a thing.\n") == [
        "pull request body has no `Local Validation` section"
    ]


def test_section_without_commands_fails() -> None:
    body = "## Local Validation\n\nRan the tests.\n\n## Notes\n\n```text\nx\n```\n"

    errors = check_pr_metadata.body_errors(body)
    assert any("no commands" in error for error in errors)
    assert any("no results" in error for error in errors)


@pytest.mark.parametrize(
    ("removed", "missing"),
    [
        ("python3 scripts/local_ci.py changed", "commands"),
        ("- PASS: pytest-changed", "results"),
    ],
)
def test_empty_template_field_fails_even_with_skipped_checks(
    removed: str, missing: str
) -> None:
    body = (
        FILLED_BODY.replace(removed, "")
        + "\nSkipped checks or local environment constraints:\n\n```text\n<none>\n```"
    )
    assert any(
        f"no {missing}" in error for error in check_pr_metadata.body_errors(body)
    )


@pytest.mark.parametrize(
    "section",
    [
        "### Commands\n```sh\n# local checks\npython -m pytest\n```\n### Results\n```text\n12 passed\n```",
        "~~~sh\n# local checks\npython -m pytest\n~~~\n\nResults: 12 passed.",
        "- `python -m pytest` passed all 12 tests.",
    ],
)
def test_common_markdown_validation_records_pass(section: str) -> None:
    assert check_pr_metadata.body_errors(f"## Local Validation\n\n{section}") == []


def test_a_heading_in_an_example_is_not_the_validation_section() -> None:
    example = f"````markdown\n{FILLED_BODY}\n````"
    assert check_pr_metadata.body_errors(example) == [
        "pull request body has no `Local Validation` section"
    ]


def test_shell_comment_is_not_a_command() -> None:
    body = FILLED_BODY.replace(
        "python3 scripts/local_ci.py changed", "# run local checks"
    )
    assert any("no commands" in error for error in check_pr_metadata.body_errors(body))


def test_commit_msg_file_checks_the_first_real_line(tmp_path: Path) -> None:
    message = tmp_path / "COMMIT_EDITMSG"
    message.write_text("# comment\n\nfix(cli): quiet broken pipes\n\nBody.\n")
    assert check_pr_metadata.main(["--commit-msg-file", str(message)]) == 0

    message.write_text("quiet broken pipes\n")
    assert check_pr_metadata.main(["--commit-msg-file", str(message)]) == 1


def test_pull_request_mode_checks_title_and_body() -> None:
    assert (
        check_pr_metadata.main(
            ["--title", "fix(cli): quiet broken pipes", "--body", FILLED_BODY]
        )
        == 0
    )
    assert (
        check_pr_metadata.main(["--title", "Quiet pipes", "--body", FILLED_BODY]) == 1
    )
    assert (
        check_pr_metadata.main(
            ["--title", "fix(cli): quiet broken pipes", "--body", ""]
        )
        == 1
    )


def test_automated_pull_requests_are_skipped() -> None:
    assert (
        check_pr_metadata.main(
            [
                "--title",
                "Bump x from 1 to 2",
                "--body",
                "",
                "--author",
                "dependabot[bot]",
            ]
        )
        == 0
    )


def test_nothing_to_check_is_a_usage_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PR_TITLE", raising=False)

    assert check_pr_metadata.main([]) == 2
