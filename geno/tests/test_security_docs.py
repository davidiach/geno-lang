"""Regression tests for security documentation drift."""

from __future__ import annotations

import re
from pathlib import Path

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
