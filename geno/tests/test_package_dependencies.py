"""What geno.toml declares, and how the package commands change and install it."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from geno.manifest import Dependency, parse_manifest, parse_manifest_text, tomllib
from geno.manifest_edit import remove_dependency, set_dependency
from geno.package_manager import add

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


class _Packages:
    """A project, and the repositories on disk that its package URLs name."""

    def __init__(self, tmp_path: Path) -> None:
        self.base = tmp_path
        self.config = tmp_path / "gitconfig"
        self.config.write_text(
            "[user]\nname = Fixture\nemail = fixture@example.test\n"
            f'[url "{tmp_path.as_uri()}/"]\ninsteadOf = https://example.test/\n'
        )
        self.root = _project(tmp_path / "app", 'entrypoint = "Main"\n')

    def git(self, cwd: Path, *arguments: str) -> str:
        return subprocess.run(
            ["git", *arguments],
            cwd=cwd,
            check=True,
            capture_output=True,
            text=True,
            timeout=60,
        ).stdout.strip()

    def publish(self, name: str, files: dict[str, str], tag: str | None = None) -> str:
        """Commit *files* to the repository of *name*, and return the commit."""
        repo = self.base / name
        if not repo.exists():
            self.git(self.base, "init", "--initial-branch=main", str(repo))
        for file_name, text in files.items():
            (repo / file_name).write_text(text, encoding="utf-8")
        self.git(repo, "add", "--all")
        self.git(repo, "commit", "--allow-empty", "-m", "change")
        if tag is not None:
            self.git(repo, "tag", tag)
        return self.git(repo, "rev-parse", "HEAD")

    def manifest(self) -> str:
        return (self.root / "geno.toml").read_text(encoding="utf-8")

    def installed(self) -> list[str]:
        modules = self.root / "geno_modules"
        return (
            sorted(path.name for path in modules.iterdir()) if modules.exists() else []
        )


@pytest.fixture
def packages(tmp_path, monkeypatch):
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    for name in [name for name in os.environ if name.startswith("GIT_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    return _Packages(tmp_path)


def _library(name: str, needs: str = "", imports: str = "") -> dict[str, str]:
    """A package whose module *name* exports `<name>_value`, and its manifest."""
    body = f"{imports.lower()}_value() + 1" if imports else "1"
    return {
        f"{name}.geno": (f"import {imports}\n" if imports else "")
        + f"export func {name.lower()}_value() -> Int\n"
        + f"    example () -> {2 if imports else 1}\n    return {body}\nend func\n",
        "geno.toml": f'entrypoint = "{name}"\n{needs}',
    }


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


def _dep(name: str, **ref: str) -> Dependency:
    return Dependency(name, f"https://example.test/{name}", **ref)


class TestManifestText:
    """The commands change one dependency and no other byte of geno.toml."""

    @pytest.mark.parametrize(
        ("before", "dep", "after"),
        [
            pytest.param(
                "",
                _dep("lib"),
                '[dependencies.lib]\ngit = "https://example.test/lib"\n',
                id="empty",
            ),
            pytest.param(
                'name = "app"  # the name\r\n',
                _dep("lib", tag="v1"),
                'name = "app"  # the name\r\n\r\n[dependencies.lib]\r\n'
                'git = "https://example.test/lib"\r\ntag = "v1"\r\n',
                id="CRLF",
            ),
            pytest.param(
                "\ufeffversion = '1'",
                _dep("lib", branch="dev"),
                "\ufeffversion = '1'\n\n[dependencies.lib]\n"
                'git = "https://example.test/lib"\nbranch = "dev"\n',
                id="byte order mark and no final newline",
            ),
            pytest.param(
                '[dependencies.a]\ngit = "u"  # why\n# pinned in May\n\n'
                "# How examples are checked\n[checks]\n",
                _dep("lib"),
                '[dependencies.a]\ngit = "u"  # why\n# pinned in May\n\n'
                '[dependencies.lib]\ngit = "https://example.test/lib"\n\n'
                "# How examples are checked\n[checks]\n",
                id="beside the other tables",
            ),
            pytest.param(
                '[dependencies]\n  a = { git = "u" }  # why\n\n[checks]\n',
                _dep("lib", tag="v1"),
                '[dependencies]\n  a = { git = "u" }  # why\n'
                '  lib = { git = "https://example.test/lib", tag = "v1" }\n\n[checks]\n',
                id="beside inline tables",
            ),
            pytest.param(
                'dependencies.a = { git = "u" }\nname = "app"\n',
                _dep("lib"),
                'dependencies.a = { git = "u" }\n'
                'dependencies.lib = { git = "https://example.test/lib" }\nname = "app"\n',
                id="beside dotted keys",
            ),
            pytest.param(
                '[dependencies.lib]  # ours\n# moved in May\ngit = "u"  # why\n'
                'branch = "dev"\n\n[checks]\n',
                _dep("lib", tag="v2"),
                "[dependencies.lib]  # ours\n# moved in May\n"
                'git = "https://example.test/lib"  # why\ntag = "v2"\n\n[checks]\n',
                id="change a table",
            ),
            pytest.param(
                '[ dependencies . "lib" ]\n  "git" = \'https://example.test/lib\'\n'
                "  tag = '''v1'''  # old",
                _dep("lib", tag="v2"),
                '[ dependencies . "lib" ]\n  "git" = \'https://example.test/lib\'\n'
                '  tag = "v2"  # old',
                id="change one value",
            ),
            pytest.param(
                '[dependencies]\nlib = { git = "u", branch = "dev" } # why\n',
                _dep("lib"),
                '[dependencies]\nlib = { git = "https://example.test/lib" } # why\n',
                id="change an inline table",
            ),
        ],
    )
    def test_set_dependency(self, before, dep, after):
        assert set_dependency(before, dep) == after

    @pytest.mark.parametrize(
        ("before", "after"),
        [
            pytest.param(
                "# The app\nname = 'app'\n\n[dependencies.lib]\n# why\ngit = \"u\"\n\n"
                "# Checks\n[checks]\n",
                "# The app\nname = 'app'\n\n# Checks\n[checks]\n",
                id="table",
            ),
            pytest.param(
                'name = "app"\n\n[dependencies.lib]\ngit = "u"',
                'name = "app"\n',
                id="last table",
            ),
            pytest.param(
                '[dependencies]\na = { git = "u" }\nlib = { git = "u" }  # why\n',
                '[dependencies]\na = { git = "u" }\n',
                id="inline",
            ),
            pytest.param(
                '[dependencies]\nlib.git = "u"\na.git = "u"\nlib.tag = "v1"\n',
                '[dependencies]\na.git = "u"\n',
                id="dotted",
            ),
        ],
    )
    def test_remove_dependency(self, before, after):
        assert remove_dependency(before, "lib") == after

    def test_a_form_that_cannot_be_changed_is_an_error(self):
        text = 'dependencies = { lib = { git = "u" } }  # all of them\n'
        message = "To finish, {} .* and run 'geno install'"
        with pytest.raises(ValueError, match=message.format("declare 'lib' as")):
            set_dependency(text, _dep("lib"))
        with pytest.raises(ValueError, match=message.format("remove 'lib' from")):
            remove_dependency(text, "lib")

    LINES = (
        "# a comment with [dependencies.lib] and git = 1\n",
        "\n",
        "   \n",
        '{k} = "# no comment \' \\" [dependencies.lib]"  # one\n',
        "{k} = '''\n[dependencies.lib]\n# no comment\n''''\n",
        '{k} = """\\\n  "quoted"\n\\""" ]\n"""\n',
        "{k} = [ # open\n  1, [\"]\", ']'],\n  # ]\n]  # closed\n",
        "{k} = {{ a = [1, 2], 'b.c' = \"}}\" }}\n",
        '{k}."x y".z = 1979-05-27 07:32:00\n',
        "[{k}]\n",
        "[[{k}]]\n",
        "[ {k} . 'a]b' ]\t# header\n",
    )

    @settings(max_examples=200, deadline=None)
    @given(
        st.lists(st.sampled_from(LINES), max_size=8),
        st.sampled_from(
            [
                "",
                '[dependencies.lib]\n# own\ngit = "u"\ntag = "v0" # own\n',
                '[dependencies]\nlib = { git = "}#" } # own\n',
                '[dependencies]\nlib.git = "u"\nlib.tag = "v0"\nz = { git = "u" }\n',
            ]
        ),
        st.lists(st.sampled_from(LINES), max_size=8),
        st.sampled_from([{}, {"tag": "v1"}, {"branch": "dev"}]),
        st.sampled_from(["\n", "\r\n"]),
    )
    def test_any_layout_keeps_everything_else(self, above, own, below, ref, newline):
        if own:
            below = ["[own]\n", *below]
        lines = [line.format(k=f"k{i}") for i, line in enumerate(above + below)]
        head = "".join(lines[: len(above)]).replace("\n", newline)
        tail = "".join(lines[len(above) :]).replace("\n", newline)
        text = head + own.replace("\n", newline) + tail
        before = tomllib.loads(text)

        changed = set_dependency(text, _dep("lib", **ref))
        assert parse_manifest_text(changed).dependencies["lib"] == _dep("lib", **ref)
        assert changed.startswith(head if own else text)
        assert changed.endswith(tail if own else "\n")

        removed = tomllib.loads(remove_dependency(changed, "lib"))
        before.get("dependencies", {}).pop("lib", None)
        assert removed.pop("dependencies", {}) == before.pop("dependencies", {})
        assert removed == before


class TestAddKeepsTheManifest:
    TEXT = (
        "# The example application\r\n"
        'entrypoint = "Main"  # the entry\r\n'
        "files = [\r\n"
        '    "Main",  # start here\r\n'
        "]\r\n"
    )

    @pytest.mark.parametrize("installed", [False, True])
    def test_add(self, packages, installed):
        """Also when the package is there already and only geno.toml changes."""
        packages.publish("lib", _library("Lib"))
        path = packages.root / "geno.toml"
        if installed:
            add("lib", "https://example.test/lib", project_root=packages.root)
        path.write_bytes(self.TEXT.encode())

        add("lib", "https://example.test/lib", project_root=packages.root)
        table = '\r\n[dependencies.lib]\r\ngit = "https://example.test/lib"\r\n'
        assert path.read_bytes() == (self.TEXT + table).encode()
        assert packages.installed() == ["lib"]

        again = path.read_bytes()
        add("lib", "https://example.test/lib", project_root=packages.root)
        assert path.read_bytes() == again

    def test_add_to_a_manifest_that_cannot_be_changed(self, packages):
        packages.publish("lib", _library("Lib"))
        text = "dependencies = {}  # none yet\n"
        (packages.root / "geno.toml").write_text(text)
        result = _geno(packages.root, "add", "lib", "https://example.test/lib")
        assert result.returncode == 1
        assert result.stderr == (
            "Error: geno.toml writes its dependencies in a form that Geno cannot "
            "change without touching the rest of the file. To finish, declare 'lib' "
            'as { git = "https://example.test/lib" } in geno.toml and run '
            "'geno install'\n"
        )
        assert packages.manifest() == text
        assert packages.installed() == []
