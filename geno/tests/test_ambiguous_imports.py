"""A name exported by two unaliased imports must be qualified (#132)."""

from __future__ import annotations

import pytest

from geno.parser import parse
from geno.typechecker import TypeChecker
from geno.types import TypeError as GenoTypeError

UTILS = "func double(x: Int) -> Int\n  example 3 -> 6\n  return x * 2\nend func\n"
OTHER = "func double(x: Int) -> Int\n  example 3 -> 7\n  return x * 2 + 1\nend func\n"


def _modules():
    return {
        "Utils": parse(UTILS, filename="<module:Utils>"),
        "Other": parse(OTHER, filename="<module:Other>"),
    }


def _check(main_source: str) -> None:
    TypeChecker().check_program(parse(main_source), modules=_modules())


@pytest.mark.parametrize(
    "use",
    ["print(double(21))", "let f = double\n  print(f(1))"],
    ids=["call", "function-value"],
)
def test_bare_use_of_an_ambiguous_import_is_rejected(use):
    source = f"import Utils\nimport Other\n\nfunc main() -> Unit\n  {use}\nend func\n"
    with pytest.raises(
        GenoTypeError, match=r"ambiguous.*Utils\.double or Other\.double"
    ):
        _check(source)


FACADE = "export import Utils\nexport import Other (double as twice)\n"


@pytest.mark.parametrize(
    ("imports", "name", "message"),
    [
        (
            "import Utils (double as f)\nimport Other (double as f)",
            "f",
            r"both Utils\.double and Other\.double\. Import one of them under",
        ),
        # Two functions of one module under one name.
        (
            "import Facade\nimport Facade (twice as double)",
            "double",
            r"both Facade\.double and Facade\.twice\. Qualify",
        ),
        # One function, by its own module and by a re-export of it.
        ("import Utils\nimport Facade", "double", None),
        ("import Other (double as twice)\nimport Facade", "twice", None),
        ("import Utils\nimport Facade (twice as double)", "double", "ambiguous"),
    ],
)
def test_a_name_is_ambiguous_only_between_two_functions(imports, name, message):
    modules = {**_modules(), "Facade": parse(FACADE, filename="<module:Facade>")}
    source = f"{imports}\n\nfunc main() -> Unit\n  print({name}(1))\nend func\n"
    if message is None:
        TypeChecker().check_program(parse(source), modules=modules)
        return
    with pytest.raises(GenoTypeError, match=message):
        TypeChecker().check_program(parse(source), modules=modules)


@pytest.mark.parametrize(
    ("imports", "advice", "use"),
    [
        (
            "import Utils\nimport Other",
            "Qualify it as Utils.double or Other.double",
            "Other.double(1)",
        ),
        # An import of names binds no namespace: `Other.double` is no name.
        (
            "import Utils\nimport Other (double)",
            "Qualify it as Utils.double, or import it under another name, "
            "as in `import Other (double as other_name)`",
            "Utils.double(1)",
        ),
        (
            "import Utils (double)\nimport Other as O\nimport Other (double)",
            "Qualify it as O.double, or import it under another name, "
            "as in `import Utils (double as other_name)`",
            "O.double(1)",
        ),
        (
            "import Utils (double)\nimport Other (double)",
            "Import one of them under another name, "
            "as in `import Other (double as other_name)`",
            None,
        ),
    ],
)
def test_the_advice_names_only_what_the_imports_bind(imports, advice, use):
    main = "\n\nfunc main() -> Unit\n  print({})\nend func\n"
    with pytest.raises(GenoTypeError) as error:
        _check(imports + main.format("double(1)"))
    assert error.value.message.endswith(f"both Utils and Other. {advice}")
    if use is None:
        imports = imports.replace("Other (double)", "Other (double as other_name)")
        use = "other_name(double(1))"
    _check(imports + main.format(use))


def test_a_name_of_a_module_imported_only_by_name_shows_the_import():
    source = "import Utils (double)\n\nfunc main() -> Unit\n  print({}(1))\nend func\n"
    with pytest.raises(
        GenoTypeError, match=r"To write Utils\.double, add 'import Utils'"
    ):
        _check(source.format("Utils.double"))


def test_qualified_uses_are_accepted():
    _check(
        "import Utils\nimport Other\n\nfunc main() -> Unit\n"
        "  print(Utils.double(1))\n  print(Other.double(1))\nend func\n"
    )


def test_local_definition_wins_over_both_imports():
    _check(
        "import Utils\nimport Other\n\n"
        "func double(x: Int) -> Int\n  example 1 -> 0\n  return 0\nend func\n\n"
        "func main() -> Unit\n  print(double(1))\nend func\n"
    )


def test_local_binding_shadows_the_ambiguous_name():
    _check(
        "import Utils\nimport Other\n\nfunc main() -> Unit\n"
        "  let double = 4\n  print(double)\nend func\n"
    )


def test_aliased_import_does_not_make_a_name_ambiguous():
    _check(
        "import Utils\nimport Other as O\n\nfunc main() -> Unit\n"
        "  print(double(1))\n  print(O.double(1))\nend func\n"
    )


def test_project_graph_rejects_the_ambiguous_name(tmp_path):
    from geno.dependency_graph import DependencyGraph
    from geno.project_graph import ProjectGraph

    (tmp_path / "geno.toml").write_text(
        'entrypoint = "Main"\nfiles = ["Main", "Utils", "Other"]\n'
    )
    (tmp_path / "Utils.geno").write_text(UTILS)
    (tmp_path / "Other.geno").write_text(OTHER)
    (tmp_path / "Main.geno").write_text(
        "import Utils\nimport Other\n\nfunc main() -> Unit\n  print(double(21))\nend func\n"
    )
    graph = DependencyGraph.resolve(ProjectGraph.discover(tmp_path))
    with pytest.raises(GenoTypeError, match="ambiguous"):
        TypeChecker().check_project_graph(graph)


def test_modules_private_to_a_package_are_named_as_its_source_names_them(tmp_path):
    from geno.api import check_path

    package = tmp_path / "geno_modules" / "dep"
    package.mkdir(parents=True)
    (package / "geno.toml").write_text(
        'entrypoint = "Dep"\nfiles = ["Dep", "Utils", "Other"]\n'
    )
    (package / "Utils.geno").write_text(UTILS)
    (package / "Other.geno").write_text(OTHER)
    (package / "Dep.geno").write_text(
        "import Utils\nimport Other (double)\n\nexport func twice(n: Int) -> Int\n"
        "  example 1 -> 2\n  return double(n)\nend func\n"
    )
    (tmp_path / "geno.toml").write_text('files = ["App"]\n')
    app = tmp_path / "App.geno"
    app.write_text("import Dep\n\nfunc main() -> Unit\n  print(twice(1))\nend func\n")
    (error,) = check_path(str(app)).diagnostics
    assert error.message == (
        "'double' is ambiguous: it is exported by both Utils and Other. "
        "Qualify it as Utils.double, or import it under another name, "
        "as in `import Other (double as other_name)`"
    )


def test_local_trait_method_wins_over_both_imports():
    _check(
        "import Utils\nimport Other\n\n"
        "type Point = Point(x: Int)\n\n"
        "trait Doubler\n  func double(self: Self) -> Int\nend trait\n\n"
        "impl Doubler for Point\n"
        "  func double(self: Point) -> Int\n    example Point(1) -> 2\n"
        "    return self.x * 2\n  end func\nend impl\n\n"
        "func main() -> Unit\n  print(double(Point(1)))\nend func\n"
    )
