"""What geno.toml declares, and how the package commands change and install it."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from geno.manifest import parse_manifest

MAIN = 'func main() -> Unit\n    print("hi")\nend func\n'


def _geno(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "geno", *args],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=120,
    )


def _project(root: Path, manifest: str, main: str = MAIN) -> Path:
    root.mkdir(exist_ok=True)
    (root / "geno.toml").write_text(manifest, encoding="utf-8")
    (root / "Main.geno").write_text(main, encoding="utf-8")
    return root


class TestUnknownKeys:
    @pytest.mark.parametrize("key", ["rev", "version", "Branch"])
    def test_an_unknown_key_of_a_dependency_is_an_error(self, tmp_path, key):
        path = tmp_path / "geno.toml"
        path.write_text(
            f'[dependencies.lib]\ngit = "https://example.test/lib"\n{key} = "a1b2c3"\n'
        )
        with pytest.raises(ValueError) as caught:
            parse_manifest(path)
        message = str(caught.value)
        assert message.startswith(
            f"Dependency 'lib' has an unknown key '{key}'. "
            "The keys are 'git', 'branch' and 'tag'"
        )
        assert ("Pinning a commit is not supported" in message) == (key == "rev")

    @pytest.mark.parametrize(
        ("command", "prefix"),
        [
            (("check", "."), "Manifest Error: "),
            (("run", "."), "Manifest Error: "),
            (("run", "--unsafe", "."), "Manifest Error: "),
            (("install",), "Error installing packages: "),
            (("update",), "Error: "),
        ],
    )
    def test_commands_stop_at_an_unknown_key_of_a_dependency(
        self, tmp_path, command, prefix
    ):
        root = _project(
            tmp_path / "app",
            '[dependencies]\nlib = { git = "https://example.test/lib", rev = "a1" }\n',
        )
        result = _geno(root, *command)
        assert result.returncode == 1
        assert result.stderr.startswith(
            f"{prefix}Dependency 'lib' has an unknown key 'rev'."
        )
        assert not (root / "geno_modules").exists()

    def test_an_installed_package_with_an_unknown_key_still_loads(self, tmp_path):
        """Its user cannot correct it, and did not hear of it before either."""
        root = _project(
            tmp_path / "app",
            '[dependencies.lib]\ngit = "https://example.test/lib"\n',
            "import Lib\nfunc main() -> Unit\n    print(to_string(one()))\nend func\n",
        )
        package = root / "geno_modules" / "lib"
        package.mkdir(parents=True)
        (package / "geno.toml").write_text(
            'entrypoint = "Core"\nowner = "me"\n'
            '[dependencies.other]\ngit = "https://example.test/o"\nrev = "a1"\n'
        )
        (package / "Core.geno").write_text(
            "export func one() -> Int\n    example () -> 1\n    return 1\nend func\n"
        )
        result = _geno(root, "check", ".")
        assert (result.returncode, result.stderr) == (0, "")

    @pytest.mark.parametrize(
        "command",
        [("check", "."), ("run", "."), ("run", "--unsafe", "Main.geno"), ("test",)],
    )
    def test_other_unknown_keys_are_a_warning_said_once(self, tmp_path, command):
        root = _project(
            tmp_path / "app",
            'entry = "Main"\nowner = "me"\n[check]\nexamples = "off"\n'
            '[checks]\nexample = "off"\n',
        )
        result = _geno(root, *command)
        assert result.returncode == 0
        assert result.stderr.splitlines() == [
            "Warning: geno.toml: unknown key 'entry' is ignored. "
            "Did you mean 'entrypoint'?",
            "Warning: geno.toml: unknown key 'owner' is ignored.",
            "Warning: geno.toml: unknown section [check] is ignored. "
            "Did you mean 'checks'?",
            "Warning: geno.toml: unknown key 'checks.example' is ignored. "
            "Did you mean 'checks.examples'?",
        ]

    def test_a_manifest_with_every_known_key_has_no_warning(self, tmp_path):
        root = _project(
            tmp_path / "app",
            'name = "app"\nversion = "1.0"\nentrypoint = "Main"\nfiles = ["Main"]\n'
            'targets = ["python-cli"]\n[checks]\nexamples = "all"\n'
            '[exports]\nmodules = ["Main"]\n',
        )
        assert _geno(root, "check", ".").stderr == ""
