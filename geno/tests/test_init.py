"""Tests for geno init project scaffolding."""

import os
import sys
from pathlib import Path

import pytest

from geno.cli.build import build_app
from geno.cli.docs import generate_docs
from geno.cli.init import init_project
from geno.init import create_project


class TestCreateProject:
    def test_minimal_template(self, tmp_path):
        project = tmp_path / "myproject"
        files = create_project(project, "minimal")

        assert project.exists()
        assert (project / "geno.toml").exists()
        assert (project / "Main.geno").exists()
        assert len(files) == 3

    def test_app_template(self, tmp_path):
        project = tmp_path / "myapp"
        files = create_project(project, "app")

        assert (project / "geno.toml").exists()
        assert (project / "Main.geno").exists()
        toml_content = (project / "geno.toml").read_text()
        assert 'entrypoint = "Main"' in toml_content
        assert len(files) == 3

    def test_lib_template(self, tmp_path):
        project = tmp_path / "mylib"
        create_project(project, "lib")

        assert (project / "geno.toml").exists()
        assert (project / "Lib.geno").exists()
        toml_content = (project / "geno.toml").read_text()
        assert 'entrypoint = "Lib"' in toml_content

    def test_unknown_template(self, tmp_path):
        project = tmp_path / "bad"
        with pytest.raises(ValueError, match="Unknown template"):
            create_project(project, "nonexistent")

    def test_existing_empty_directory_is_allowed(self, tmp_path):
        project = tmp_path / "exists"
        project.mkdir()
        files = create_project(project, "minimal")

        assert (project / "geno.toml").exists()
        assert (project / "Main.geno").exists()
        assert len(files) == 3

    def test_an_existing_readme_and_gitignore_are_kept(
        self, tmp_path, monkeypatch, capsys
    ):
        project = tmp_path / "repo"
        project.mkdir()
        (project / "README.md").write_text("# Mine\n")
        (project / ".gitignore").write_text("*.log\n")
        monkeypatch.chdir(project)
        init_project(".", "cli")

        assert (project / "README.md").read_text() == "# Mine\n"
        assert (project / ".gitignore").read_text() == "*.log\n"
        assert capsys.readouterr().out == (
            "Created project '.':\n"
            "  geno.toml\n"
            "  Main.geno\n"
            f"  {Path('.github/workflows/ci.yml')}\n"
            "Kept the files that were there:\n"
            "  README.md\n"
            "  .gitignore (add geno_modules/, where `geno install` puts packages)\n"
        )

    def test_a_kept_gitignore_that_has_the_packages_needs_no_advice(
        self, tmp_path, monkeypatch, capsys
    ):
        (tmp_path / ".gitignore").write_text("/geno_modules\n")
        monkeypatch.chdir(tmp_path)
        init_project(".", "minimal")
        assert capsys.readouterr().out.endswith("were there:\n  .gitignore\n")

    @pytest.mark.parametrize("template", ["minimal", "app", "cli", "web", "api", "lib"])
    def test_git_leaves_out_packages_and_build_output(
        self, tmp_path, monkeypatch, template
    ):
        project = tmp_path / "p"
        create_project(project, template)
        monkeypatch.chdir(project)
        ignored = (project / ".gitignore").read_text().splitlines()
        entry = "Lib.geno" if template == "lib" else "Main.geno"
        generate_docs(entry, "docs.html", "Docs")
        assert "geno_modules/" in ignored and "docs.html" in ignored
        if template in ("web", "app"):
            build_app(entry)
            build_app(entry, single_file=True)
            assert (project / "dist").is_dir() and "dist/" in ignored
            assert (project / "Main.html").is_file() and "Main.html" in ignored

    def test_ci_installs_the_packages_first(self, tmp_path):
        create_project(tmp_path / "p", "cli")
        steps = (tmp_path / "p/.github/workflows/ci.yml").read_text()
        assert steps.index("geno install") < steps.index("geno check")

    def test_existing_conflicting_file_raises_without_overwriting(self, tmp_path):
        project = tmp_path / "exists"
        project.mkdir()
        main_file = project / "Main.geno"
        main_file.write_text("ORIGINAL", encoding="utf-8")

        with pytest.raises(
            FileExistsError, match="Refusing to overwrite existing files"
        ):
            create_project(project, "minimal")

        assert main_file.read_text(encoding="utf-8") == "ORIGINAL"

    def test_cli_template(self, tmp_path):
        project = tmp_path / "mycli"
        files = create_project(project, "cli")

        assert (project / "geno.toml").exists()
        assert (project / "Main.geno").exists()
        assert (project / ".github" / "workflows" / "ci.yml").exists()
        assert (project / "README.md").exists()
        toml_content = (project / "geno.toml").read_text()
        assert 'entrypoint = "Main"' in toml_content
        assert len(files) == 5

    def test_web_template(self, tmp_path):
        project = tmp_path / "myweb"
        files = create_project(project, "web")

        assert (project / "geno.toml").exists()
        assert (project / "Main.geno").exists()
        assert (project / ".github" / "workflows" / "ci.yml").exists()
        assert (project / "README.md").exists()
        main = (project / "Main.geno").read_text()
        assert "func init()" in main
        assert "update" in main
        assert "render" in main
        assert len(files) == 5

    @pytest.mark.parametrize("template", ["minimal", "app", "cli", "web", "api", "lib"])
    def test_generated_sources_are_already_formatted(self, tmp_path, template):
        """`geno fmt --check` passes on a fresh project of every template (#145)."""
        from geno.formatter import format_source

        project = tmp_path / f"p_{template}"
        create_project(project, template)
        for source_file in sorted(project.rglob("*.geno")):
            source = source_file.read_text(encoding="utf-8")
            assert format_source(source) == source, source_file.name

    def test_api_template(self, tmp_path):
        project = tmp_path / "myapi"
        files = create_project(project, "api")
        texts = "".join(
            (project / name).read_text() for name in ("README.md", "Main.geno")
        )
        # main prints one response; the template has no server to deploy.
        assert "API server" not in texts
        assert "Deploy" not in texts

        assert (project / "geno.toml").exists()
        assert (project / "Main.geno").exists()
        assert (project / "Routes.geno").exists()
        assert (project / ".github" / "workflows" / "ci.yml").exists()
        assert len(files) == 6

    def test_geno_toml_compatible_with_bundle(self, tmp_path):
        """Verify geno.toml format is compatible with the bundle command."""
        project = tmp_path / "bundleable"
        create_project(project, "minimal")

        toml_text = (project / "geno.toml").read_text()
        assert 'entrypoint = "Main"' in toml_text
        assert '"Main"' in toml_text

    def test_templates_include_name_and_version(self, tmp_path):
        """All templates should generate geno.toml with name and version."""
        for template in ["minimal", "app", "cli", "lib"]:
            project = tmp_path / f"proj-{template}"
            create_project(project, template)
            toml_text = (project / "geno.toml").read_text()
            assert f'name = "proj-{template}"' in toml_text
            assert 'version = "0.1.0"' in toml_text

    def test_name_derived_from_directory(self, tmp_path):
        """Project name in geno.toml should match the directory name."""
        project = tmp_path / "my-cool-app"
        create_project(project, "minimal")
        toml_text = (project / "geno.toml").read_text()
        assert 'name = "my-cool-app"' in toml_text

    def test_generated_code_parses(self, tmp_path):
        """Verify the generated .geno files are valid Geno source."""
        from geno.lexer import Lexer
        from geno.parser import Parser

        for template in ["minimal", "app", "cli", "lib"]:
            project = tmp_path / template
            create_project(project, template)
            for geno_file in project.glob("*.geno"):
                source = geno_file.read_text()
                tokens = Lexer(source, str(geno_file)).tokenize()
                program = Parser(tokens).parse_program()
                assert len(program.definitions) > 0


class TestTemplateEndToEnd:
    """CI-style tests: scaffold each template, then check/build/run/test."""

    def test_minimal_check_and_run(self, tmp_path):
        import subprocess

        project = tmp_path / "p"
        create_project(project, "minimal")
        main = str(project / "Main.geno")

        r = subprocess.run(
            [sys.executable, "-m", "geno", "check", main],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert r.returncode == 0, r.stderr

        r = subprocess.run(
            [sys.executable, "-m", "geno", "run", main],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert r.returncode == 0, r.stderr

    def test_app_check_and_build(self, tmp_path):
        import subprocess

        project = tmp_path / "p"
        create_project(project, "app")
        main = str(project / "Main.geno")

        r = subprocess.run(
            [sys.executable, "-m", "geno", "check", main],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert r.returncode == 0, r.stderr

        r = subprocess.run(
            [
                sys.executable,
                "-m",
                "geno",
                "build",
                main,
                "-o",
                str(tmp_path / "out.html"),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert r.returncode == 0, r.stderr
        assert (tmp_path / "out.html").exists()

    def test_cli_readme_workflow(self, tmp_path):
        import subprocess

        project = tmp_path / "p"
        create_project(project, "cli")
        readme = (project / "README.md").read_text(encoding="utf-8")
        commands = ["geno check .", "geno test .", "geno run Main.geno"]
        assert "\n".join(commands) in readme

        # Run from the generated project using the checkout under test.
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[2]))
        for command in commands:
            result = subprocess.run(
                [sys.executable, "-m", *command.split()],
                cwd=project,
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert result.returncode == 0, (command, result.stdout, result.stderr)
            if command == "geno test .":
                assert "Main.geno (2/2)" in result.stdout
            elif command == "geno run Main.geno":
                assert result.stdout == "=> Hello, World!\n"
                assert result.stdout in readme

    def test_lib_check_and_test(self, tmp_path):
        import subprocess

        project = tmp_path / "p"
        create_project(project, "lib")
        lib = str(project / "Lib.geno")

        r = subprocess.run(
            [sys.executable, "-m", "geno", "check", lib],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert r.returncode == 0, r.stderr

        r = subprocess.run(
            [sys.executable, "-m", "geno", "test", lib],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert r.returncode == 0, r.stderr
        assert "PASS" in r.stdout


class TestBrowserTemplateSmoke:
    """Verify the web template produces working browser builds with game loop."""

    def test_web_template_compiles_to_js_with_app_mode(self, tmp_path):
        """Web template JS output must contain the requestAnimationFrame game loop."""
        from geno.js_compiler import compile_to_js
        from geno.lexer import Lexer
        from geno.parser import Parser
        from geno.target_profile import TargetProfile
        from geno.typechecker import TypeChecker

        project = tmp_path / "webtest"
        create_project(project, "web")
        source = (project / "Main.geno").read_text()

        tokens = Lexer(source, "Main.geno").tokenize()
        program = Parser(tokens).parse_program()
        browser_profile = TargetProfile.load("browser")
        TypeChecker(target_profile=browser_profile).check_program(program)
        js_code = compile_to_js(source, target_profile=browser_profile)

        # App mode must be detected — game loop bootstrap present
        assert "requestAnimationFrame" in js_code
        assert "_geno_state = init()" in js_code

    def test_web_template_typechecks(self, tmp_path):
        """Web template must pass browser-targeted type checking."""
        from geno.lexer import Lexer
        from geno.parser import Parser
        from geno.target_profile import TargetProfile
        from geno.typechecker import TypeChecker

        project = tmp_path / "webcheck"
        create_project(project, "web")
        source = (project / "Main.geno").read_text()

        tokens = Lexer(source, "Main.geno").tokenize()
        program = Parser(tokens).parse_program()
        # Should not raise
        TypeChecker(target_profile=TargetProfile.load("browser")).check_program(program)


class TestInitTargetsField:
    """Templates should emit targets = [...] in the new manifest shape."""

    def test_minimal_has_targets(self, tmp_path):
        project = tmp_path / "p"
        create_project(project, "minimal")
        toml = (project / "geno.toml").read_text()
        assert "targets" in toml
        assert 'targets = ["python-cli"]' in toml

    def test_cli_has_targets(self, tmp_path):
        project = tmp_path / "p"
        create_project(project, "cli")
        toml = (project / "geno.toml").read_text()
        assert 'targets = ["python-cli"]' in toml

    def test_web_has_browser_target(self, tmp_path):
        project = tmp_path / "p"
        create_project(project, "web")
        toml = (project / "geno.toml").read_text()
        assert 'targets = ["browser"]' in toml

    def test_api_has_targets(self, tmp_path):
        project = tmp_path / "p"
        create_project(project, "api")
        toml = (project / "geno.toml").read_text()
        assert 'targets = ["python-cli"]' in toml

    def test_lib_has_exports_section(self, tmp_path):
        project = tmp_path / "p"
        create_project(project, "lib")
        toml = (project / "geno.toml").read_text()
        assert "[exports]" in toml
        assert 'modules = ["Lib"]' in toml

    def test_lib_manifest_parses_correctly(self, tmp_path):
        from geno.manifest import parse_manifest

        project = tmp_path / "p"
        create_project(project, "lib")
        m = parse_manifest(project / "geno.toml")
        assert m.targets == ["python-cli", "node-cli"]
        assert m.exports == ["Lib"]


class TestScaffoldCommands:
    """Validate that generated CI and README snippets use correct commands."""

    def test_ci_uses_correct_install_command(self, tmp_path):
        """CI should install the ``geno-lang`` distribution."""
        for template in ["cli", "web", "api", "lib"]:
            project = tmp_path / f"proj-{template}"
            create_project(project, template)
            ci = (project / ".github" / "workflows" / "ci.yml").read_text()
            assert "pip install geno-lang" in ci

    def test_readme_uses_target_js_flag(self, tmp_path):
        """README should use --target js, not --js."""
        for template in ["cli", "api"]:
            project = tmp_path / f"proj-{template}"
            create_project(project, template)
            readme = (project / "README.md").read_text()
            assert "--js" not in readme or "--target js" in readme


@pytest.mark.parametrize(
    "name", ["my-lib", "mylib", "my_lib", "utf8", "Utils", "MyLib"]
)
def test_library_readme_shows_an_import_that_works(tmp_path, name):
    import geno

    package = tmp_path / "geno_modules" / name
    create_project(package, "lib")
    readme = (package / "README.md").read_text(encoding="utf-8")
    snippet = readme.split("```\nimport ")[1].split("```")[0]
    module, binding = snippet.strip().split("\n")

    (tmp_path / "geno.toml").write_text(
        'entrypoint = "Main"\n\n'
        f'[dependencies.{name}]\ngit = "https://example.invalid/lib"\n'
    )
    main = tmp_path / "Main.geno"
    main.write_text(
        f"import {module}\n\nfunc main() -> Int\n"
        f"    {binding}\n    return x\nend func\n"
    )
    for target in (tmp_path, main):
        result = geno.run_path(str(target))
        assert (result.value, result.diagnostics) == (10, [])


class TestInitPathTraversal:
    """Test that dangerous project names are rejected by init_project."""

    def test_existing_directory_name_is_allowed(self, tmp_path, monkeypatch, capsys):
        """Existing empty directories should scaffold successfully."""
        from geno.__main__ import init_project

        monkeypatch.chdir(tmp_path)
        project = tmp_path / "existing"
        project.mkdir()

        init_project("existing")

        assert (project / "geno.toml").exists()
        assert (project / "Main.geno").exists()
        assert "Created project 'existing':" in capsys.readouterr().out

    def test_current_directory_is_allowed(self, tmp_path, monkeypatch, capsys):
        """The current working directory should be a valid scaffold target."""
        from geno.__main__ import init_project

        monkeypatch.chdir(tmp_path)

        init_project(".")

        assert (tmp_path / "geno.toml").exists()
        assert (tmp_path / "Main.geno").exists()
        assert f'name = "{tmp_path.name}"' in (tmp_path / "geno.toml").read_text()
        assert "Created project '.':" in capsys.readouterr().out

    def test_existing_conflicting_cli_target_exits(self, tmp_path, monkeypatch):
        """init_project should refuse to overwrite existing files."""
        from geno.__main__ import init_project

        monkeypatch.chdir(tmp_path)
        project = tmp_path / "existing"
        project.mkdir()
        main_file = project / "Main.geno"
        main_file.write_text("ORIGINAL", encoding="utf-8")

        with pytest.raises(SystemExit):
            init_project("existing")

        assert main_file.read_text(encoding="utf-8") == "ORIGINAL"

    @pytest.mark.parametrize(
        "name",
        [
            "../escape",
            "../../etc/evil",
            ".hidden",
            "~nasty",
            "/absolute/path",
        ],
    )
    def test_dangerous_name_rejected(self, name, tmp_path, monkeypatch):
        """Project names with path traversal should be rejected."""
        from geno.__main__ import init_project

        monkeypatch.chdir(tmp_path)
        with pytest.raises(SystemExit):
            init_project(name)

    @pytest.mark.parametrize("name", ["", "  "])
    def test_blank_name_rejected(self, name, tmp_path, monkeypatch, capsys):
        from geno.__main__ import init_project

        monkeypatch.chdir(tmp_path)
        with pytest.raises(SystemExit) as exit_info:
            init_project(name)

        assert exit_info.value.code == 1
        assert f"'{name}' is not a valid project name" in capsys.readouterr().err
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.parametrize("name", ['a"b', "a\nb", "a{b}", "caf\u00e9"])
    @pytest.mark.parametrize("template", ["minimal", "lib"])
    def test_unusual_name_gives_a_valid_manifest(self, name, template, tmp_path):
        from geno.manifest import parse_manifest

        create_project(tmp_path / name, template)

        assert parse_manifest(tmp_path / name / "geno.toml").name == name
