"""What geno.toml declares, and how the package commands change and install it."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from geno.lockfile import parse_lockfile
from geno.manifest import Dependency, parse_manifest, parse_manifest_text, tomllib
from geno.manifest_edit import remove_dependency, set_dependency
from geno.package_manager import add, install, remove, update

MAIN = 'func main() -> Unit\n    print("hi")\nend func\n'


def _geno(
    root: Path, *args: str, program: str | None = None
) -> subprocess.CompletedProcess[str]:
    """Run a command in *root*, with *program* on its standard input."""
    return subprocess.run(
        [sys.executable, "-m", "geno", *args],
        cwd=root,
        input=program,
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

    def locked(self) -> dict[str, str]:
        lockfile = parse_lockfile(self.root / "geno.lock")
        return {name: dep.commit for name, dep in lockfile.dependencies.items()}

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
        [
            ("check", "."),
            ("check", "Main.geno", "-", "."),
            ("check", "--json", ".", "Main.geno"),
            ("run", "."),
            ("run", "--unsafe", "Main.geno"),
            ("run", "-"),
            ("run", "--unsafe", "-"),
            ("run", "--json", "--cap", "print", "--entry", "main", "."),
            ("test",),
            ("test", "--cap", "print", "--json"),
        ],
    )
    def test_other_unknown_keys_are_a_warning_said_once(self, tmp_path, command):
        root = _project(
            tmp_path / "app",
            'entry = "Main"\nowner = "me"\n[check]\nexamples = "off"\n'
            '[checks]\nexample = "off"\n',
        )
        result = _geno(root, *command, program=MAIN)
        assert result.returncode == 0
        if "--json" in command:
            json.loads(result.stdout)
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


def _needs(*names: str, ref: str = "") -> str:
    return "".join(
        f'\n[dependencies.{name}]\ngit = "https://example.test/{name}"\n{ref}'
        for name in names
    )


USE_MID = "import MidLib\nfunc main() -> Unit\n    print(to_string(midlib_value()))\nend func\n"


class TestDependenciesOfADependency:
    def publish_mid(self, packages, base: str = "base-lib", ref: str = "") -> None:
        module = "".join(part.capitalize() for part in base.split("-"))
        packages.publish(base, _library(module))
        packages.publish(
            "mid-lib", _library("MidLib", _needs(base, ref=ref), imports=module)
        )

    def test_add_installs_and_locks_them(self, packages):
        self.publish_mid(packages)
        _project(packages.root, 'entrypoint = "Main"\n', USE_MID)
        result = _geno(packages.root, "add", "mid-lib", "https://example.test/mid-lib")
        assert (result.returncode, result.stderr) == (0, "")
        assert "  Also installed: base-lib\n" in result.stdout
        assert packages.installed() == ["base-lib", "mid-lib"]
        assert "base-lib" not in packages.manifest()
        locked = packages.locked()

        # Another commit is out. A clone of the project gets the locked ones.
        packages.publish("base-lib", {"Later.geno": "// later\n"})
        shutil.rmtree(packages.root / "geno_modules")
        assert install(packages.root) == ["mid-lib", "base-lib"]
        assert install(packages.root) == []
        assert packages.locked() == locked
        assert not (packages.root / "geno_modules/base-lib/Later.geno").exists()

    def test_programs_use_them_through_the_package(self, packages):
        """With a type of theirs, which the application gets without its name."""
        packages.publish(
            "base-lib",
            {
                "BaseLib.geno": "export type Shape = Circle(r: Int) | Dot\n"
                "export func area(s: Shape) -> Int\n"
                "    example Dot -> 0\n"
                "    match s with\n"
                "        | Circle(r) -> return r * 3\n"
                "        | Dot -> return 0\n"
                "    end match\n"
                "end func\n",
                "geno.toml": "",
            },
        )
        packages.publish(
            "mid-lib",
            {
                "MidLib.geno": "import BaseLib\n"
                "export func circle(r: Int) -> Shape\n"
                "    example 1 -> Circle(r: 1)\n"
                "    return Circle(r: r)\n"
                "end func\n"
                "export func mid_area(s: Shape) -> Int\n"
                "    example Dot -> 1\n"
                "    return BaseLib.area(s) + 1\n"
                "end func\n",
                "geno.toml": _needs("base-lib"),
            },
        )
        root = _project(
            packages.root,
            'entrypoint = "Main"\n' + _needs("mid-lib"),
            "import MidLib\nfunc main() -> Unit\n    let s = circle(2)\n"
            '    print(f"{s} {mid_area(s)}")\nend func\n',
        )
        install(root)
        assert _geno(root, "check", ".").returncode == 0
        for arguments in (["."], ["Main.geno"], ["--unsafe", "Main.geno"]):
            result = _geno(root, "run", *arguments)
            assert (result.stdout, result.stderr) == ("Circle(r: 2) 7\n", ""), arguments

        _geno(root, "compile", ".", "-o", "app.py")
        commands = [[sys.executable, "app.py"]]
        if shutil.which("node"):
            _geno(root, "compile", "Main.geno", "--target", "js", "-o", "app.js")
            commands.append(["node", "app.js"])
        for command in commands:
            output = subprocess.run(
                [*command, "--cap", "print"], cwd=root, capture_output=True, text=True
            )
            assert output.stdout == "Circle(r: 2) 7\n", output.stderr

    def test_every_way_to_name_the_program_finds_them(self, packages):
        self.publish_mid(packages)
        root = _project(
            packages.root,
            'entrypoint = "Main"\n' + _needs("mid-lib"),
            USE_MID + 'func two() -> String\n    example () -> "2"\n'
            "    return to_string(midlib_value())\nend func\n",
        )
        install(root)
        program = (root / "Main.geno").read_text()

        def geno(*arguments: str, status: int = 0) -> subprocess.CompletedProcess[str]:
            result = _geno(root, *arguments, program=program)
            assert result.returncode == status, (arguments, result.stderr)
            return result

        geno("check", "-", "Main.geno", ".")
        for lane in ([], ["--unsafe"]):
            assert geno("run", "-", *lane).stdout == "2\n"
            assert geno("run", ".", "--entry", "two", *lane).stdout == "=> 2\n"
        for backend in ("interpreter", "python"):
            result = geno("test", "--cap", "print", "--backend", backend, "--json")
            assert json.loads(result.stdout)["passed"] == 3  # Each has one.
        repl = _geno(
            root, "repl", "--cap", "print", program="import MidLib\nmidlib_value()\n"
        )
        assert "=> 2\n" in repl.stdout

        shutil.rmtree(root / "geno_modules" / "base-lib")
        missing = (
            "Package 'mid-lib' needs the package 'base-lib' "
            "(https://example.test/base-lib), which is not installed. "
            "Run 'geno install'"
        )
        assert missing in geno("run", "-", status=1).stderr
        assert missing in geno("run", ".", "--entry", "two", status=1).stderr
        for command in (["check", "-", ".", "--json"], ["test", "--json"]):
            assert missing in geno(*command, status=1).stdout
        # Standard input, the file and the project report the same error once.
        assert geno("check", "-", "Main.geno", ".", status=1).stderr.count(missing) == 1

    def test_packages_that_need_each_other_end(self, packages):
        packages.publish("one", _library("One", _needs("two"), imports="Two"))
        packages.publish("two", _library("Two", _needs("one", "two")))
        _project(packages.root, 'entrypoint = "Main"\n' + _needs("one"))
        assert install(packages.root) == ["one", "two"]
        assert install(packages.root) == []
        assert _geno(packages.root, "check", ".").returncode == 0

    @pytest.mark.parametrize("command", [install, update])
    def test_two_refs_for_one_package_are_an_error(self, packages, command):
        self.publish_mid(packages)
        packages.publish("base-lib", {}, tag="v1")
        packages.publish(
            "other-lib", _library("OtherLib", _needs("base-lib", ref='tag = "v1"\n'))
        )
        _project(
            packages.root, 'entrypoint = "Main"\n' + _needs("mid-lib", "other-lib")
        )
        with pytest.raises(ValueError) as caught:
            command(project_root=packages.root)
        assert str(caught.value) == (
            "Two requests for the package 'base-lib' do not agree: package 'mid-lib' "
            "asks for https://example.test/base-lib (branch main), and package "
            "'other-lib' asks for https://example.test/base-lib (tag v1). Only one "
            "version of a package can be installed, so both must ask for the same one"
        )
        assert packages.installed() == []
        assert not (packages.root / "geno.lock").exists()

    def test_the_project_and_a_package_must_agree_too(self, packages):
        self.publish_mid(packages)
        packages.publish("base-lib", {}, tag="v1")
        manifest = 'entrypoint = "Main"\n' + _needs("mid-lib")
        _project(packages.root, manifest)
        install(packages.root)
        with pytest.raises(ValueError, match=r"geno\.toml asks for .* \(tag v1\)"):
            add(
                "base-lib",
                "https://example.test/base-lib",
                tag="v1",
                project_root=packages.root,
            )
        assert packages.manifest() == manifest
        assert packages.installed() == ["base-lib", "mid-lib"]

        # Another spelling of the same address is no other source.
        add(
            "base-lib",
            "https://example.test/base-lib/",
            project_root=packages.root,
        )
        assert sorted(packages.locked()) == ["base-lib", "mid-lib"]

    def test_update_and_install_follow_what_the_packages_need(self, packages):
        self.publish_mid(packages)
        _project(packages.root, 'entrypoint = "Main"\n' + _needs("mid-lib"))
        install(packages.root)
        newer = packages.publish("base-lib", {"Later.geno": "// later\n"})
        assert update("base-lib", packages.root) == ["base-lib"]
        assert packages.locked()["base-lib"] == newer
        with pytest.raises(KeyError, match="'nothing' not found"):
            update("nothing", packages.root)

        # The next version of the package needs another one instead.
        packages.publish("new-lib", _library("NewLib"))
        packages.publish("mid-lib", _library("MidLib", _needs("new-lib")))
        assert update("mid-lib", packages.root) == ["mid-lib", "new-lib"]
        assert packages.installed() == ["mid-lib", "new-lib"]
        assert sorted(packages.locked()) == ["mid-lib", "new-lib"]

    def test_a_failure_below_changes_nothing(self, packages):
        packages.publish("mid-lib", _library("MidLib", _needs("gone")))
        text = packages.manifest()
        with pytest.raises(RuntimeError, match="Git command failed"):
            add("mid-lib", "https://example.test/mid-lib", project_root=packages.root)
        assert packages.manifest() == text
        assert packages.installed() == []
        assert not (packages.root / "geno.lock").exists()

    def test_an_unknown_key_below_names_the_package(self, packages):
        packages.publish(
            "mid-lib", _library("MidLib", _needs("base-lib", ref='rev = "a1"\n'))
        )
        with pytest.raises(
            ValueError,
            match="Package 'mid-lib' cannot be used: Dependency 'base-lib' has an "
            "unknown key 'rev'",
        ):
            add("mid-lib", "https://example.test/mid-lib", project_root=packages.root)

    def test_the_number_of_packages_is_bounded(self, packages, monkeypatch):
        monkeypatch.setattr("geno.package_manager._MAX_NEEDED_PACKAGES", 2)
        for name, needs in (("a", "b"), ("b", "c"), ("c", "d")):
            packages.publish(name, _library(name.upper(), _needs(needs)))
        _project(packages.root, _needs("a"))
        with pytest.raises(ValueError, match="need more than 2 packages"):
            install(packages.root)

    def test_their_names_do_not_reach_the_application(self, packages):
        """A module of the project or the standard library keeps its own name."""
        for module in ("Math", "Shared"):
            packages.publish(module.lower(), _library(module))
        packages.publish(
            "mid-lib",
            {
                "MidLib.geno": "import Math\nimport Shared\n"
                "export func both() -> Int\n    example () -> 2\n"
                "    return math_value() + shared_value()\nend func\n",
                "geno.toml": _needs("math", "shared"),
            },
        )
        root = _project(
            packages.root,
            'entrypoint = "Main"\n' + _needs("mid-lib"),
            "import MidLib\nimport Math\nimport Shared\nfunc main() -> Unit\n"
            "    print(to_string(both()))\n"
            "    print(to_string(Math.sqrt(9.0)))\n    print(mine())\nend func\n",
        )
        (root / "Shared.geno").write_text(
            'export func mine() -> String\n    example () -> "mine"\n'
            '    return "mine"\nend func\n'
        )
        install(root)
        for target in (".", "Main.geno"):
            result = _geno(root, "run", target)
            assert (result.stdout, result.stderr) == ("2\n3.0\nmine\n", ""), target

    @pytest.mark.parametrize("target", [".", "Main.geno"])
    def test_the_unknown_module_error_names_the_package(self, packages, target):
        self.publish_mid(packages)
        root = _project(
            packages.root, 'entrypoint = "Main"\n' + _needs("mid-lib"), USE_MID
        )
        install(root)
        shutil.rmtree(root / "geno_modules" / "base-lib")
        result = _geno(root, "run", target)
        assert result.returncode == 1
        assert (
            "Package 'mid-lib' needs the package 'base-lib' "
            "(https://example.test/base-lib), which is not installed. "
            "Run 'geno install'\n" in result.stderr
        )

        install(root)
        (root / "Main.geno").write_text("import BaseLib\n" + USE_MID)
        result = _geno(root, "run", target)
        assert result.returncode == 1
        assert (
            "The package 'base-lib' has it, but only the package 'mid-lib' declares "
            "that. Run 'geno add base-lib https://example.test/base-lib' to import "
            "it here\n" in result.stderr
        )
        add("base-lib", "https://example.test/base-lib", project_root=root)
        assert _geno(root, "run", target).stdout == "2\n"


class TestRemove:
    def test_remove_undoes_add(self, packages):
        """The manifest, the lock and the checkouts, with what it pulled in."""
        packages.publish("base-lib", _library("BaseLib"))
        packages.publish("kept-lib", _library("KeptLib"))
        packages.publish(
            "mid-lib", _library("MidLib", _needs("base-lib"), imports="BaseLib")
        )
        before = '# The app\nentrypoint = "Main"  # the entry\n' + _needs("kept-lib")
        _project(packages.root, before)
        install(packages.root)
        locked = packages.locked()
        add("mid-lib", "https://example.test/mid-lib", project_root=packages.root)

        result = _geno(packages.root, "remove", "mid-lib")
        assert (result.returncode, result.stderr) == (0, "")
        assert result.stdout == (
            "Removed mid-lib\n  Also removed, no longer needed: base-lib\n"
        )
        assert packages.manifest() == before
        assert packages.locked() == locked
        assert packages.installed() == ["kept-lib"]

    def test_a_package_that_another_one_needs_stays_installed(self, packages):
        packages.publish("base-lib", _library("BaseLib"))
        packages.publish(
            "mid-lib", _library("MidLib", _needs("base-lib"), imports="BaseLib")
        )
        root = _project(
            packages.root,
            'entrypoint = "Main"\n' + _needs("base-lib", "mid-lib"),
            USE_MID,
        )
        install(root)
        result = _geno(root, "remove", "base-lib")
        assert (result.returncode, result.stdout, result.stderr) == (
            0,
            "Removed base-lib from geno.toml. It stays installed, because another "
            "package needs it.\n",
            "",
        )
        assert packages.manifest() == 'entrypoint = "Main"\n' + _needs("mid-lib")
        assert packages.installed() == ["base-lib", "mid-lib"]
        assert _geno(root, "run", ".").stdout == "2\n"

    def test_remove_of_a_package_that_was_never_installed(self, packages):
        _project(packages.root, 'entrypoint = "Main"\n' + _needs("gone"))
        assert remove("gone", packages.root) == ["gone"]
        assert packages.manifest() == 'entrypoint = "Main"\n'
        assert packages.locked() == {}

    def test_remove_keeps_a_checkout_with_changes(self, packages, caplog):
        packages.publish("lib", _library("Lib"))
        _project(packages.root, _needs("lib"))
        install(packages.root)
        (packages.root / "geno_modules" / "lib" / "Lib.geno").write_text("// mine\n")
        assert remove("lib", packages.root) == ["lib"]
        assert packages.installed() == ["lib"]
        assert "Keeping the directory" in caplog.text

    def test_unknown_name(self, packages):
        text = packages.manifest()
        result = _geno(packages.root, "remove", "lib")
        assert (result.returncode, result.stderr) == (
            1,
            "Error: geno.toml does not declare the dependency 'lib'\n",
        )
        assert packages.manifest() == text
        assert not (packages.root / "geno.lock").exists()

    def test_an_edit_made_meanwhile_is_kept(self, packages, monkeypatch):
        """And the checkout too: the command does nothing."""
        packages.publish("lib", _library("Lib"))
        _project(packages.root, _needs("lib"))
        install(packages.root)
        path = packages.root / "geno.toml"

        def edit_then_remove(text, name):
            path.write_text("# an edit\n" + text)
            return remove_dependency(text, name)

        monkeypatch.setattr("geno.package_manager.remove_dependency", edit_then_remove)
        with pytest.raises(RuntimeError, match="nothing was changed"):
            remove("lib", packages.root)
        assert packages.manifest() == "# an edit\n" + _needs("lib")
        assert packages.installed() == ["lib"]
        assert sorted(packages.locked()) == ["lib"]


class TestAddTag:
    def test_add_with_a_tag(self, packages):
        tagged = packages.publish("lib", _library("Lib"), tag="v1")
        packages.publish("lib", {"Later.geno": "// later\n"})
        result = _geno(
            packages.root, "add", "lib", "https://example.test/lib", "--tag", "v1"
        )
        assert (result.returncode, result.stderr) == (0, "")
        assert "(https://example.test/lib, tag: v1)" in result.stdout
        assert packages.locked() == {"lib": tagged}
        assert packages.manifest().endswith(
            '\n[dependencies.lib]\ngit = "https://example.test/lib"\ntag = "v1"\n'
        )

    def test_a_tag_and_a_branch_are_a_usage_error(self, packages):
        result = _geno(
            packages.root, "add", "lib", "u", "--tag", "v1", "--branch", "dev"
        )
        assert result.returncode == 2
        assert "not allowed with argument" in result.stderr

    def test_a_tag_is_used_instead_of_that_of_the_index(self, monkeypatch, capsys):
        from geno.cli.pkg import pkg_add

        monkeypatch.setattr(
            "geno.package_index.resolve",
            lambda name: {"name": name, "git": "https://example.test/lib", "tag": "v1"},
        )
        added = []
        monkeypatch.setattr(
            "geno.package_manager.add",
            lambda *args, **ref: added.append((args, ref)) or [],
        )
        pkg_add("lib", tag="v2")
        assert added == [
            (("lib", "https://example.test/lib"), {"branch": "main", "tag": "v2"})
        ]
