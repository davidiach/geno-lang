"""Regression tests for security documentation drift."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

import geno
from geno.builtin_registry import CAPABILITY_MAP

ROOT = Path(__file__).resolve().parents[2]


def _security_text() -> str:
    return (ROOT / "SECURITY.md").read_text(encoding="utf-8")


def _section(text: str, heading: str, next_heading: str) -> str:
    start = text.index(heading)
    end = text.index(next_heading, start)
    return text[start:end]


def _security_capability_table() -> dict[str, set[str]]:
    table = _section(_security_text(), "### Capability Map", "### Denied by Default")
    rows: dict[str, set[str]] = {}
    for line in table.splitlines():
        if not line.startswith("| `"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 2:
            continue
        capability_match = re.fullmatch(r"`([^`]+)`", cells[0])
        if capability_match is None:
            continue
        rows[capability_match.group(1)] = set(re.findall(r"`([^`]+)`", cells[1]))
    return rows


def test_security_capability_table_matches_registry():
    documented = _security_capability_table()
    expected = {
        capability: set(builtin_names)
        for capability, builtin_names in CAPABILITY_MAP.items()
    }

    assert documented == expected


def test_js_backend_security_docs_describe_capability_gating():
    section = _section(
        _security_text(),
        "### What the JS Backend Does NOT Provide",
        "### Intended Use Case",
    )

    assert "No capability gating" not in section
    assert "`--cap`" in section
    assert "`globalThis.__GENO_CAPS`" in section
    assert "`RunConfig`" in section


def test_hosted_deployment_health_checks_preserve_host_policy():
    text = (ROOT / "docs" / "deploy" / "hosted.md").read_text(encoding="utf-8")

    kubernetes = _section(text, "## Kubernetes", "## Cloud Platforms")
    assert kubernetes.count("- name: Host") == 2
    assert kubernetes.count("value: geno.example.com") >= 2
    assert "path: /livez" in kubernetes
    assert "path: /readyz" in kubernetes

    ecs = _section(text, "### AWS ECS / Fargate", "### Google Cloud Run")
    assert "Network Load Balancer" in ecs
    assert "TCP target-group health check" in ecs
    assert "urllib.request.urlopen" in ecs
    assert "http://127.0.0.1:8000/readyz" in ecs

    fly = _section(text, "### Fly.io", "## Security")
    assert "[[http_service.checks]]" in fly
    assert "[http_service.checks.headers]" in fly
    assert 'Host = "geno.example.com"' in fly
    assert 'path = "/readyz"' in fly


def test_documented_step_limit_defaults_match_the_code():
    import geno
    from geno.server import DEFAULT_MAX_STEPS

    text = " ".join(_security_text().split())
    assert f"The hosted server defaults to {DEFAULT_MAX_STEPS:,} steps" in text
    assert f"the embedding API defaults to {geno.RunConfig().max_steps:,} " in text


def test_supported_versions_list_every_minor_release():
    table = _section(
        _security_text(), "## Supported Versions", "## Reporting a Vulnerability"
    )
    listed = re.findall(r"^\| (\d+\.\d+)\.x ", table, re.MULTILINE)
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    released = dict.fromkeys(
        re.findall(r"^## \[(\d+\.\d+)\.\d+\]", changelog, re.MULTILINE)
    )
    assert listed == list(released)
    assert f"| {released.popitem()[0]}.x " in table


@pytest.fixture
def documented_reader(tmp_path):
    """The file callback of SECURITY.md, for a directory of the test."""
    section = _section(
        _security_text(), "## Host Callback Trust Model", "### Trust Boundaries"
    )
    (sample,) = re.findall(r"```python\n(.*?)```", section, re.DOTALL)
    allowed = tmp_path / "data"
    (allowed / "sub").mkdir(parents=True)
    (allowed / "sub" / "in.txt").write_text("inside", encoding="utf-8")
    (tmp_path / "data-2").mkdir()
    for outside in ("secret.txt", "data-2/secret.txt"):
        (tmp_path / outside).write_text("outside", encoding="utf-8")
    assert '"/srv/geno-data"' in sample
    namespace: dict = {}
    exec(sample.replace('"/srv/geno-data"', repr(str(allowed))), namespace)

    def read(path: str) -> dict:
        result = geno.run(
            "func main() -> Result[String, String]\n"
            f"    return fs_read_text({json.dumps(path)})\nend func\n",
            namespace["config"],
        )
        assert result.ok, result.diagnostics
        return result.value["fields"]

    return allowed, read


@pytest.mark.parametrize("path", ["sub/in.txt", "sub/../sub/in.txt", "{}/sub/in.txt"])
def test_documented_file_callback_reads_its_directory(documented_reader, path):
    allowed, read = documented_reader
    assert read(path.format(allowed)) == {"value": "inside"}


@pytest.mark.parametrize(
    "path",
    [
        "../secret.txt",
        "sub/../../secret.txt",
        "{}/../secret.txt",
        "{}/sub/../../secret.txt",
        "{}-2/secret.txt",
        "../data-2/secret.txt",
        "link.txt",
        "out/secret.txt",
        "out/../secret.txt",
    ],
)
def test_documented_file_callback_cannot_be_escaped(documented_reader, path):
    allowed, read = documented_reader
    if "link" in path or "out/" in path:
        try:
            (allowed / "link.txt").symlink_to(allowed.parent / "secret.txt")
            (allowed / "out").symlink_to(allowed.parent / "data-2")
        except (OSError, NotImplementedError) as exc:
            pytest.skip(f"symlinks are unavailable: {exc}")
    assert read(path.format(allowed)) == {"error": "path not allowed"}


def test_surfaces_reach_files_as_documented(tmp_path):
    """The rows of "Host Access by Surface" that read a program from disk."""
    section = _section(
        _security_text(), "## Host Access by Surface", "## Host Callback Trust Model"
    )
    assert section.count("\n| ") == 9
    (tmp_path / "Helper.geno").write_text(
        "export func one() -> Int\n    example () -> 1\n    return 1\nend func\n"
    )
    source = (
        "import Helper\nfunc main() -> Result[String, String]\n"
        '    return fs_read_text("Helper.geno")\nend func\n'
    )
    program = tmp_path / "Main.geno"
    program.write_text(source)
    config = geno.RunConfig(capabilities={"fs"})

    in_memory = geno.run(source, config)
    assert "Unknown module: 'Helper'" in in_memory.diagnostics[0].message
    from_disk = geno.run_path(str(program), config)
    assert [item.code.value for item in from_disk.diagnostics] == ["E413"]
