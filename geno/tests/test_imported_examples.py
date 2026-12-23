"""Which examples running a program verifies (proposal 0031).

Every example of the program and of the project's own modules it loads,
however they are imported. None of an installed package or the standard library.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from geno.api import RunConfig, run, run_path

FALSE_EXAMPLE = """func bad(n: Int) -> Int
    example 1 -> 99
    return n
end func
"""
GOOD = """func good(n: Int) -> Int
    example 1 -> 1
    return n
end func
"""
FALSE_IMPL_EXAMPLE = """type P = P(n: Int)
trait Show2
    func show2(self) -> Int
end trait
impl Show2 for P
    func show2(self) -> Int
        example P(1) -> 99
        return self.n
    end func
end impl
"""
MAIN = """{imports}
func main() -> Unit
    print({call})
end func
"""

IMPORTS = [
    pytest.param("import Lib", "good(1)", id="module"),
    pytest.param("import Lib as L", "L.good(1)", id="alias"),
    pytest.param("import Lib (good)", "good(1)", id="other_name"),
    pytest.param("import Lib (bad as b)", "b(1)", id="renamed"),
    pytest.param("import Mid", "mid(1)", id="through_a_module"),
]
MID = "import Lib as L\nexport func mid(n: Int) -> Int\n    example 1 -> 1\n    return L.good(n)\nend func\n"

LANES = [
    pytest.param([], id="process"),
    pytest.param(["--unsafe"], id="unsafe"),
    pytest.param(["--json", "--cap", "print"], id="json"),
]


def _project(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _geno(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "geno", *args], capture_output=True, text=True
    )


@pytest.mark.parametrize("options", LANES)
@pytest.mark.parametrize(("imports", "call"), IMPORTS)
def test_a_false_example_stops_the_program_however_its_module_is_imported(
    tmp_path: Path, imports: str, call: str, options: list[str]
) -> None:
    root = _project(
        tmp_path,
        {
            "Lib.geno": GOOD + "\n" + FALSE_EXAMPLE,
            "Mid.geno": MID,
            "App.geno": MAIN.format(imports=imports, call=call),
        },
    )
    result = _geno("run", *options, str(root / "App.geno"))
    assert result.returncode == 1
    report = result.stdout + result.stderr
    assert "Example verification failed for Lib.bad: expected 99, got 1" in report
    assert "Lib.geno" in report


@pytest.mark.parametrize("options", LANES)
@pytest.mark.parametrize(
    ("library", "name"),
    [
        pytest.param("export " + GOOD + "\n" + FALSE_EXAMPLE, "Lib.bad", id="private"),
        pytest.param(GOOD + "\n" + FALSE_IMPL_EXAMPLE, "P.Show2.show2", id="impl"),
    ],
)
def test_private_functions_and_impl_methods_count(
    tmp_path: Path, library: str, name: str, options: list[str]
) -> None:
    root = _project(
        tmp_path,
        {
            "Lib.geno": library,
            "App.geno": MAIN.format(imports="import Lib as L", call="L.good(1)"),
        },
    )
    result = _geno("run", *options, str(root / "App.geno"))
    assert result.returncode == 1
    assert f"Example verification failed for {name}:" in result.stdout + result.stderr


@pytest.mark.parametrize("options", LANES)
def test_modules_the_program_does_not_load_and_skipped_examples_do_not_stop_it(
    tmp_path: Path, options: list[str]
) -> None:
    root = _project(
        tmp_path,
        {
            "Unused.geno": FALSE_EXAMPLE,
            "Lib.geno": GOOD + "\n" + FALSE_EXAMPLE,
            "Plain.geno": MAIN.format(imports="", call="1"),
            "App.geno": MAIN.format(imports="import Lib as L", call="L.good(1)"),
        },
    )
    assert _geno("run", *options, str(root / "Plain.geno")).returncode == 0
    skipped = _geno("run", "--no-check-examples", *options, str(root / "App.geno"))
    assert skipped.returncode == 0, skipped.stderr


@pytest.mark.parametrize("options", LANES)
def test_an_installed_packages_examples_are_not_the_programs(
    tmp_path: Path, options: list[str]
) -> None:
    root = _project(
        tmp_path,
        {
            "geno.toml": 'name = "app"\nentrypoint = "App"\n\n[dependencies]\n'
            'zoo = { git = "https://example.invalid/zoo", tag = "v1" }\n',
            "geno_modules/zoo/geno.toml": 'name = "zoo"\n',
            "geno_modules/zoo/Zoo.geno": "import Pen\n" + GOOD + "\n" + FALSE_EXAMPLE,
            "geno_modules/zoo/Pen.geno": FALSE_IMPL_EXAMPLE,
            "App.geno": MAIN.format(imports="import Zoo", call="good(1)"),
        },
    )
    result = _geno("run", *options, str(root))
    assert result.returncode == 0, result.stdout + result.stderr
    # They remain the package's tests.
    assert "expected 99, got 1" in _geno("test", str(root)).stdout


def test_the_standard_librarys_examples_cost_a_program_nothing(tmp_path: Path) -> None:
    config = RunConfig(capabilities={"print"})
    plain = MAIN.format(imports="", call="1")
    importing = MAIN.format(imports="import Math\nimport String", call="1")
    steps = run(plain, "a.geno", config=config).steps_used
    assert run(importing, "a.geno", config=config).steps_used == steps
    root = _project(tmp_path, {"App.geno": importing})
    assert run_path(str(root / "App.geno"), config).steps_used == steps


def test_the_embedding_api_checks_the_modules_it_is_given() -> None:
    result = run(
        MAIN.format(imports="import Lib as L", call="L.good(1)"),
        "app.geno",
        config=RunConfig(
            capabilities={"print"}, modules={"Lib": GOOD + "\n" + FALSE_EXAMPLE}
        ),
    )
    assert not result.ok
    assert "Example verification failed for Lib.bad" in result.diagnostics[0].message


def test_impls_of_the_same_name_in_two_modules_are_both_checked(
    tmp_path: Path,
) -> None:
    """The later one replaced the earlier in a table keyed by the names."""
    true_impl = FALSE_IMPL_EXAMPLE.replace("-> 99", "-> 1")
    root = _project(
        tmp_path,
        {
            "One.geno": "export " + GOOD + FALSE_IMPL_EXAMPLE,
            "Two.geno": "export " + GOOD.replace("good", "fine") + true_impl,
            "App.geno": MAIN.format(
                imports="import One as O\nimport Two as T", call="O.good(1) + T.fine(1)"
            ),
        },
    )
    result = _geno("run", str(root / "App.geno"))
    assert result.returncode == 1
    assert "One.geno" in result.stderr


@pytest.mark.parametrize("options", LANES)
def test_an_imported_example_needs_the_capabilities_it_uses(
    tmp_path: Path, options: list[str]
) -> None:
    """An example that never ran now needs what it uses, as in the entry module."""
    root = _project(
        tmp_path,
        {
            "Lib.geno": GOOD
            + '\nfunc home() -> Option[String] with env\n    example () -> None\n    return env_get("GENO_TEST_UNSET")\nend func\n',
            "App.geno": MAIN.format(imports="import Lib as L", call="L.good(1)"),
        },
    )
    result = _geno("run", *options, str(root / "App.geno"))
    assert result.returncode == 1
    assert "'env_get' requires the 'env' capability" in result.stdout + result.stderr


@pytest.mark.parametrize("path", ["", "App.geno"])
def test_modules_a_host_passes_are_checked_and_packages_they_import_are_not(
    tmp_path: Path, path: str
) -> None:
    root = _project(
        tmp_path,
        {
            "geno.toml": 'name = "app"\nentrypoint = "App"\n\n[dependencies]\n'
            'zoo = { git = "https://example.invalid/zoo", tag = "v1" }\n',
            "geno_modules/zoo/geno.toml": 'name = "zoo"\n',
            "geno_modules/zoo/Zoo.geno": "export " + GOOD + "\n" + FALSE_EXAMPLE,
            "Lib.geno": GOOD,
            "App.geno": MAIN.format(
                imports="import Lib as L\nimport Math as M", call="L.good(1)"
            ),
        },
    )

    def outcome(modules: dict[str, str]) -> str:
        config = RunConfig(capabilities={"print"}, modules=modules)
        result = run_path(str(root / path), config)
        return result.output if result.ok else result.diagnostics[0].message

    through_zoo = (
        "import Zoo\n"
        + GOOD.replace("good", "mine")
        + "\n"
        + GOOD.replace("return n", "return Zoo.good(n)")
    )
    assert outcome({"Lib": through_zoo}) == "1\n"
    false = GOOD + "\n" + FALSE_EXAMPLE
    assert "failed for Math.bad" in outcome({"Math": false})
    assert "failed for Zoo.bad" in outcome({"Zoo": false, "Lib": through_zoo})
