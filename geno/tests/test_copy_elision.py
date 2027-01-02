"""Tests for static copy elision (Phase 5.1) across Python and JS backends."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from geno.api import run as geno_run
from geno.compiler import Compiler, compile_to_python
from geno.copy_elision import CopyElisionPlan
from geno.dependency_graph import DependencyGraph
from geno.js_compiler import JSCompiler, compile_to_js
from geno.parser import parse
from geno.project_graph import ProjectGraph
from geno.tests._script_runner import run_node_code, run_python_code
from geno.typechecker import TypeChecker


def _run_python(py_code: str) -> str:
    result = run_python_code(py_code, python_executable=sys.executable)
    assert result.returncode == 0, f"Python failed:\n{result.stderr}\nCode:\n{py_code}"
    return result.stdout.strip()


def _run_js(js_code: str) -> str:
    result = run_node_code(js_code)
    assert result.returncode == 0, f"JS failed:\n{result.stderr}\nCode:\n{js_code}"
    return result.stdout.strip()


def _assert_three_backend_parity(source: str, expected: str) -> tuple[str, str]:
    """Verify interpreter, compiled Python, and compiled JS agree on *expected*."""
    interp = geno_run(source)
    assert interp.ok, f"Interpreter failed: {interp}"
    assert interp.value_raw == expected
    py_code = compile_to_python(source)
    js_code = compile_to_js(source)
    assert isinstance(py_code, str)
    assert isinstance(js_code, str)
    assert _run_python(py_code) == expected
    assert _run_js(js_code) == expected
    return py_code, js_code


def _js_function_body(js_code: str, name: str) -> str:
    marker = f"function {name}("
    assert marker in js_code, f"Missing {marker!r} in JS output"
    return js_code.split(marker, 1)[1].split("\nfunction ", 1)[0]


def _py_function_body(py_code: str, name: str) -> str:
    marker = f"def {name}("
    assert marker in py_code, f"Missing {marker!r} in Python output"
    return py_code.split(marker, 1)[1].split("\ndef ", 1)[0]


class TestZeroWriteElision:
    """Programs with zero value-container writes omit every defensive copy."""

    def test_pure_program_elides_all_deep_copies_both_backends(self) -> None:
        source = """
        type Config = Config(host: String, port: Int, tags: List[String])

        let default_port: Int = 8080

        func build_configs(base: Config) -> List[Config]
            example (Config("a", 1, [])) -> [Config("a", 1, []), Config("a", 2, [])]
            let copy1: Config = base
            let copy2: Config = copy1 with (port: copy1.port + 1)
            let Config(host, port, tags) = copy2
            let pair: Tuple[String, Int] = (host, port)
            let (h, p) = pair
            let meta: Map[String, Int] = {h: p}
            var xs: List[Config] = [copy1]
            xs = append(xs, copy2)
            let check = length(tags) + meta[h]
            if check >= 0 then
                return xs
            end if
            return xs
        end func

        func main() -> String
            let base = Config("localhost", default_port, ["dev", "local"])
            let cfgs = build_configs(base)
            return to_string(length(cfgs)) + ":" + to_string(cfgs[1].port)
        end func
        """
        py_code, js_code = _assert_three_backend_parity(source, "2:8081")
        assert "_geno_deepcopy(" not in _py_function_body(py_code, "build_configs")
        assert "_geno_deepcopy(" not in _py_function_body(py_code, "main")
        assert "_deepCopy(" not in _js_function_body(js_code, "build_configs")
        assert "_deepCopy(" not in _js_function_body(js_code, "main")
        assert "_geno_unshared_part(" not in _py_function_body(py_code, "main")
        assert "_genoUnsharedPart(" not in _js_function_body(js_code, "main")

    def test_pure_program_with_ref_collections_still_elides(self) -> None:
        """Index writes on typed Array/Vec/MutableMap do not disable value elision."""
        source = """
        type Item = Item(name: String, score: Int)

        func main() -> String
            var arr = array_from_list([Item("a", 1), Item("b", 2)])
            let it = arr[0]
            arr[1] = it
            let copy = it
            return copy.name + ":" + to_string(arr[1].score)
        end func
        """
        py_code, js_code = _assert_three_backend_parity(source, "a:1")
        assert "_geno_deepcopy(" not in _py_function_body(py_code, "main")
        assert "_deepCopy(" not in _js_function_body(js_code, "main")


class TestOwnedListAppend:
    def test_nested_loops_can_hand_off_each_completed_list(self) -> None:
        source = """
        func main() -> String
            var rows: List[List[Int]] = []
            for i: Int in [0, 1] do
                var row: List[Int] = [i]
                while length(row) < 3 do
                    row = append(row, row[0] + length(row))
                end while
                row = append(list: row, element: 0)
                rows = append(rows, row)
            end for
            return to_string(rows)
        end func
        """
        py, js = _assert_three_backend_parity(source, "[[0, 1, 2, 0], [1, 2, 3, 0]]")
        py_body = _py_function_body(py, "main")
        js_body = _js_function_body(js, "main")
        assert py_body.count("row.append(") == js_body.count("row.push(") == 2
        assert "rows.append(" in py_body and "rows.push(" in js_body

    def test_escape_only_stops_subsequent_appends(self) -> None:
        source = """
        func main() -> String
            var xs: List[Float] = []
            let n = 0
            xs = append(xs, n)
            let saved = xs
            xs = append(xs, n + 2)
            return to_string(saved) + ":" + to_string(xs)
        end func
        """
        py, js = _assert_three_backend_parity(source, "[0.0]:[0.0, 2.0]")
        assert _py_function_body(py, "main").count("xs.append(") == 1
        assert _js_function_body(js, "main").count("xs.push(") == 1

    def test_escape_after_inner_loop_reaches_next_outer_iteration(self) -> None:
        source = """
        func main() -> String
            var xs: List[Int] = []
            var history: List[List[Int]] = []
            for i: Int in [1, 2] do
                for j: Int in [0, 1] do
                    xs = append(xs, i + j)
                end for
                history = append(history, xs)
            end for
            return to_string(history)
        end func
        """
        py, js = _assert_three_backend_parity(source, "[[1, 2], [1, 2, 2, 3]]")
        assert "xs.append(" not in _py_function_body(py, "main")
        assert "xs.push(" not in _js_function_body(js, "main")

    @pytest.mark.parametrize(
        ("body", "expected"),
        [
            (
                """
                let original = [1]
                var xs = original
                xs = append(xs, 2)
                return to_string(original)
                """,
                "[1]",
            ),
            (
                """
                var xs = [1]
                let read = fn() -> xs
                let original = read()
                xs = append(xs, 2)
                return to_string(original)
                """,
                "[1]",
            ),
            (
                """
                var xs = [1]
                for x: Int in xs do
                    xs = append(xs, x + 1)
                    if length(xs) > 2 then break end if
                end for
                return to_string(xs)
                """,
                "[1, 2]",
            ),
            (
                """
                var xs = [1]
                let original = [9]
                if true then xs = original end if
                xs = append(xs, 2)
                return to_string(original)
                """,
                "[9]",
            ),
            (
                """
                var xs = [1]
                let append: (List[Int], Int) -> List[Int] = fn(a: List[Int], b: Int) -> [b]
                xs = append(xs, 2)
                return to_string(xs)
                """,
                "[2]",
            ),
        ],
        ids=["borrowed", "captured", "iterating", "reassigned", "shadowed-builtin"],
    )
    def test_preserve_shared_values_and_call_semantics(
        self, body: str, expected: str
    ) -> None:
        source = f"func main() -> String\n{body}\nend func"
        py, js = _assert_three_backend_parity(source, expected)
        assert "xs.append(" not in _py_function_body(py, "main")
        assert "xs.push(" not in _js_function_body(js, "main")

    def test_evaluating_item_can_save_the_old_list(self) -> None:
        source = """
        func remember(xs: List[Int], storage: Array[List[Int]]) -> Int with mutation
            example [3], array_from_list([[0]]) -> 1
            var slot = storage
            slot[0] = xs
            return length(xs)
        end func

        func main() -> String with mutation
            var xs = [4]
            let saved = array_from_list([[0]])
            xs = append(xs, remember(xs, saved))
            return to_string(saved[0]) + ":" + to_string(xs)
        end func
        """
        _assert_three_backend_parity(source, "[4]:[4, 1]")

    def test_appended_record_is_copied_but_the_list_still_grows(self) -> None:
        source = """
        type Point = Point(x: Int)
        func main() -> String
            var p = Point(1)
            var xs: List[Point] = []
            xs = append(xs, p)
            p.x = 2
            return to_string(xs[0].x)
        end func
        """
        py, js = _assert_three_backend_parity(source, "1")
        assert "xs.append(" in _py_function_body(py, "main")
        assert "xs.push(" in _js_function_body(js, "main")
        assert "= _geno_unshared_part(p)" in _py_function_body(py, "main")
        assert "= _genoUnsharedPart(p)" in _js_function_body(js, "main")

    def test_unchecked_append_stays_conservative(self) -> None:
        program = parse("""
        func main() -> List[Int]
            var xs = [1]
            xs = append(xs, 2)
            return xs
        end func
        """)
        assert not CopyElisionPlan.analyze([program]).owned_appends

    @pytest.mark.parametrize(
        ("item", "message"),
        [("2", "List size exceeds limit (2 > 1)"), ("1 / 0", "Division by zero")],
    )
    def test_item_evaluated_before_size_check(self, item: str, message: str) -> None:
        source = f"""
        func main() -> List[Int]
            var xs = [1]
            xs = append(xs, {item})
            return xs
        end func
        """
        py = compile_to_python(source)
        js = compile_to_js(source)
        assert isinstance(js, str)
        assert "xs.append(" in _py_function_body(py, "main")
        assert "xs.push(" in _js_function_body(js, "main")
        results = (
            run_python_code(
                "_GENO_MAX_COLLECTION_SIZE = 1\n" + py, python_executable=sys.executable
            ),
            run_node_code("globalThis.__GENO_MAX_COLLECTION_SIZE = 1;\n" + js),
        )
        for result in results:
            assert result.returncode != 0
            assert message in result.stderr


class TestTypeScopedElision:
    """When one record type is mutated, unrelated types and scalars still elide."""

    def test_unrelated_record_and_scalars_elide_while_mutated_type_copies(self) -> None:
        source = """
        type Point = Point(x: Int, y: Int)
        type Config = Config(host: String, port: Int)

        func read_config(c: Config) -> String
            example (Config("a", 80)) -> "a:80"
            let local_cfg: Config = c
            let host: String = local_cfg.host
            let port: Int = local_cfg.port
            let nums: List[Int] = [port, port + 1]
            let nums_alias: List[Int] = nums
            let lookup: Map[String, Int] = {host: nums_alias[0]}
            let lookup_alias: Map[String, Int] = lookup
            let b: Bytes = bytes_from_utf8(host)
            let b_alias: Bytes = b
            let decoded: String = match bytes_to_utf8(b_alias) with
                | Ok(s) -> s
                | Err(_) -> ""
            end match
            return decoded + ":" + to_string(lookup_alias[host])
        end func

        func main() -> String
            var p: Point = Point(1, 2)
            let snap: Point = p
            p.x = 10
            let cfg = Config("example.com", 443)
            return to_string(snap.x) + "," + to_string(p.x) + "," + read_config(cfg)
        end func
        """
        py_code, js_code = _assert_three_backend_parity(source, "1,10,example.com:443")
        # Unrelated Config, scalars, Bytes, List[Int], Map[String, Int] elide copies.
        assert "_geno_deepcopy(" not in _py_function_body(py_code, "read_config")
        assert "_deepCopy(" not in _js_function_body(js_code, "read_config")
        # Reading the written variable keeps one record, so it copies that one,
        # while fresh Point(1, 2) and scalar 10 in p.x = 10 elide copies.
        py_main = _py_function_body(py_code, "main")
        js_main = _js_function_body(js_code, "main")
        assert "snap: 'Point' = _geno_unshared_part(p)" in py_main
        assert "_object_setattr(p, 'x', 10)" in py_main
        assert "const snap = _genoUnsharedPart(p);" in js_main
        assert "p.x = _checkCollectionSize(10);" in js_main

    def test_a_write_below_the_variable_needs_no_copy_of_an_argument(self) -> None:
        source = """
        type Point = Point(x: Int, y: Int)
        type Wrap = Wrap(p: Point)

        func fresh_wrap() -> Int
            example () -> 10
            var w: Wrap = Wrap(Point(1, 2))
            w.p.x = 10
            return w.p.x
        end func

        func aliased_wrap() -> Int
            example () -> 1
            var p: Point = Point(1, 2)
            var w: Wrap = Wrap(p)
            w.p.x = 10
            return p.x
        end func

        func main() -> String
            return to_string(fresh_wrap()) + "," + to_string(aliased_wrap())
        end func
        """
        py_code, js_code = _assert_three_backend_parity(source, "10,1")
        assert "_geno_deepcopy(" not in _py_function_body(py_code, "fresh_wrap")
        assert "_deepCopy(" not in _js_function_body(js_code, "fresh_wrap")
        # The write copies `w.p` before it changes it, so `p` can be shared.
        assert "= Wrap(p)" in _py_function_body(py_code, "aliased_wrap")
        assert "= Wrap(p)" in _js_function_body(js_code, "aliased_wrap")

    def test_type_alias_and_containers_reaching_mutated_type_keep_copies(self) -> None:
        source = """
        type Point = Point(x: Int, y: Int)
        type Pt = Point
        type Wrap = Wrap(inner: Pt, tag: String)

        func main() -> String
            var p: Pt = Point(1, 2)
            var xs: List[Pt] = [p]
            xs[0].x = 20

            var w: Wrap = Wrap(p, "a")
            var w2: Wrap = w with (tag: "b")
            w2.inner.x = 30

            var arr = array_from_list([p])
            var p2: Pt = p
            arr[0] = p2
            p2.x = 40

            return to_string(p.x)
                + ","
                + to_string(xs[0].x)
                + ","
                + to_string(w.inner.x)
                + ","
                + to_string(w2.inner.x)
                + ","
                + to_string(arr[0].x)
                + ","
                + to_string(p2.x)
        end func
        """
        _assert_three_backend_parity(source, "1,20,1,30,1,40")

    def test_default_field_omitted_keeps_copy_when_mutated(self) -> None:
        source = """
        type Point = Point(x: Int, y: Int)
        type Holder = Holder(p: Point = Point(5, 6), label: String = "ok")

        func main() -> String
            var h1: Holder = Holder()
            var h2: Holder = h1
            h2.p.x = 77
            return to_string(h1.p.x) + "," + to_string(h2.p.x)
        end func
        """
        _assert_three_backend_parity(source, "5,77")


class TestDestructuringAndLeafElision:
    """Per-field destructuring and pure non-escaping leaf functions."""

    def test_destructured_parts_are_shared(self) -> None:
        source = """
        type Point = Point(x: Int, y: Int)
        type T = T(n: Int)
        type Entry[T] = Entry(id: Int, payload: T)

        func main() -> String
            var e: Entry[Point] = Entry(7, Point(1, 2))
            let Entry(id, payload) = e
            e.payload.x = 99

            var int_e: Entry[Int] = Entry(8, 42)
            let Entry(id2, val2) = int_e

            let pair: Tuple[Int, Point] = (3, e.payload)
            let (n, p_copy) = pair
            e.payload.x = 123

            let dummy = T(0)
            return to_string(id)
                + ","
                + to_string(payload.x)
                + ","
                + to_string(id2)
                + ","
                + to_string(val2)
                + ","
                + to_string(n)
                + ","
                + to_string(p_copy.x)
                + ","
                + to_string(dummy.n)
        end func
        """
        py_code, js_code = _assert_three_backend_parity(source, "7,1,8,42,3,99,0")
        py_main = _py_function_body(py_code, "main")
        js_main = _js_function_body(js_code, "main")
        # No part is written through its name: a write through `e` copies it.
        assert "id_g = get_field(" in py_main
        assert "payload = get_field(" in py_main
        assert "val2 = get_field(" in py_main
        assert "n = _temp_" in py_main
        assert "p_copy = _temp_" in py_main
        assert "const id = get_field(" in js_main
        assert "const payload = get_field(" in js_main
        assert "const val2 = get_field(" in js_main
        assert "const p_copy = _temp_" in js_main

    def test_a_function_that_writes_nothing_copies_nothing(self) -> None:
        source = """
        type Point = Point(x: Int, y: Int)

        func sum_point(p: Point) -> Int
            example (Point(2, 3)) -> 5
            let alias: Point = p
            return alias.x + alias.y
        end func

        func clone_point(p: Point) -> Point
            example (Point(2, 3)) -> Point(2, 3)
            let alias: Point = p
            return alias
        end func

        func main() -> String
            var p: Point = Point(2, 3)
            let s: Int = sum_point(p)
            let c: Point = clone_point(p)
            p.x = 50
            return to_string(s) + "," + to_string(c.x) + "," + to_string(p.x)
        end func
        """
        py_code, js_code = _assert_three_backend_parity(source, "5,2,50")
        # Neither writes a field, though the record's type is written in main,
        # where the calls copy the one record they pass.
        for name in ("sum_point", "clone_point"):
            assert "alias: 'Point' = p\n" in _py_function_body(py_code, name)
            assert "const alias = p;" in _js_function_body(js_code, name)
        assert "clone_point(_geno_unshared_part(p))" in py_code
        assert "clone_point(_genoUnsharedPart(p))" in js_code


class TestMultiModuleAndConservativeGuards:
    """Whole-project analysis, untypechecked ASTs, and extern FFI guards."""

    def test_multi_module_mutation_keeps_cross_module_copy(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "geno.toml").write_text(
            '[package]\nname = "copy_proj"\nversion = "0.1.0"\n',
            encoding="utf-8",
        )
        (tmp_path / "Lib.geno").write_text(
            """
            export type Point = Point(x: Int, y: Int)

            export func snapshot(p: Point) -> Point
                example (Point(1, 2)) -> Point(1, 2)
                let copy: Point = p
                return copy
            end func
            """,
            encoding="utf-8",
        )
        (tmp_path / "Main.geno").write_text(
            """
            import Lib (Point, snapshot)

            func main() -> String
                var p: Point = Point(1, 2)
                let q: Point = snapshot(p)
                p.x = 88
                return to_string(q.x) + "," + to_string(p.x)
            end func
            """,
            encoding="utf-8",
        )
        graph = DependencyGraph.resolve(ProjectGraph.discover(tmp_path))
        TypeChecker().check_project_graph(graph)

        py_code = Compiler().compile_project(graph)
        js_code = JSCompiler().compile_project(graph)

        assert _run_python(py_code) == "1,88"
        assert _run_js(js_code) == "1,88"

    def test_multi_module_pure_project_elides_all_copies(self, tmp_path: Path) -> None:
        (tmp_path / "geno.toml").write_text(
            '[package]\nname = "pure_proj"\nversion = "0.1.0"\n',
            encoding="utf-8",
        )
        (tmp_path / "Lib.geno").write_text(
            """
            export type Point = Point(x: Int, y: Int)

            export func shift(p: Point, dx: Int) -> Point
                example (Point(1, 2), 3) -> Point(4, 2)
                let copy: Point = p
                return copy with (x: copy.x + dx)
            end func
            """,
            encoding="utf-8",
        )
        (tmp_path / "Main.geno").write_text(
            """
            import Lib (Point, shift)

            func main() -> String
                let p: Point = Point(1, 2)
                let q: Point = shift(p, 5)
                return to_string(q.x)
            end func
            """,
            encoding="utf-8",
        )
        graph = DependencyGraph.resolve(ProjectGraph.discover(tmp_path))
        TypeChecker().check_project_graph(graph)

        py_code = Compiler().compile_project(graph)
        js_code = JSCompiler().compile_project(graph)

        modules_js = js_code.split("// === Module: Lib ===", 1)[1]
        assert "_deepCopy(" not in modules_js
        assert "_geno_deepcopy(" not in _py_function_body(py_code, "shift")

        assert _run_python(py_code) == "6"
        assert _run_js(js_code) == "6"

    def test_untypechecked_ast_with_field_write_stays_conservative(self) -> None:
        source = """
        type Point = Point(x: Int, y: Int)

        func main() -> Int
            var p: Point = Point(1, 2)
            let q: Point = p
            p.x = 10
            return q.x
        end func
        """
        program = parse(source)
        plan = CopyElisionPlan.analyze([program])
        assert plan.has_field_writes is True
        assert plan.has_unknown_field_write is True

        py_code = Compiler().compile(program)
        js_code = JSCompiler().compile(program)
        assert "= _geno_unshared_part(p)" in _py_function_body(py_code, "main")
        assert "= _genoUnsharedPart(p)" in _js_function_body(js_code, "main")

    def test_extern_function_disables_zero_write_elision(self) -> None:
        source = """
        extern func host_sqrt(x: Float) -> Float with ffi
            python "math:sqrt"
        end func

        func main() -> Float with ffi
            let xs: List[Int] = [1, 2]
            let ys: List[Int] = xs
            if length(ys) > 0 then
                return host_sqrt(9.0)
            end if
            return 0.0
        end func
        """
        program = parse(source)
        plan = CopyElisionPlan.analyze([program])
        assert plan.has_any_value_writes is True
        assert plan.has_unknown_field_write is True
        assert plan.has_untyped_index_writes is True

    def test_aliased_import_shadowing_unmutated_type_preserves_copy(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "geno.toml").write_text(
            '[package]\nname = "alias_shadow"\nversion = "0.1.0"\n',
            encoding="utf-8",
        )
        (tmp_path / "Core.geno").write_text(
            """
            export type MutBox = MutBox(n: Int)
            """,
            encoding="utf-8",
        )
        (tmp_path / "Other.geno").write_text(
            """
            export type Foo = Foo(n: Int)

            export func make_foo() -> Foo
                example () -> Foo(7)
                return Foo(7)
            end func
            """,
            encoding="utf-8",
        )
        (tmp_path / "Main.geno").write_text(
            """
            import Core (MutBox as Foo)
            import Other (make_foo)

            func main() -> String
                let untouched = make_foo()
                var b: Foo = Foo(10)
                let snap: Foo = b
                b.n = 99
                return to_string(snap.n) + "," + to_string(b.n) + "," + to_string(untouched.n)
            end func
            """,
            encoding="utf-8",
        )
        graph = DependencyGraph.resolve(ProjectGraph.discover(tmp_path))
        TypeChecker().check_project_graph(graph)

        py_code = Compiler().compile_project(graph)
        js_code = JSCompiler().compile_project(graph)

        assert _run_python(py_code) == "10,99,7"
        assert _run_js(js_code) == "10,99,7"

    def test_same_named_constructor_destructure_across_modules_preserves_copy(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "geno.toml").write_text(
            '[package]\nname = "ctor_collision"\nversion = "0.1.0"\n',
            encoding="utf-8",
        )
        (tmp_path / "CellMod.geno").write_text(
            """
            export type Cell = Cell(n: Int)
            """,
            encoding="utf-8",
        )
        (tmp_path / "ModA.geno").write_text(
            """
            export type Holder = Holder(val: Int)

            export func make_a() -> Holder
                example () -> Holder(5)
                return Holder(5)
            end func
            """,
            encoding="utf-8",
        )
        (tmp_path / "ModB.geno").write_text(
            """
            import CellMod (Cell)

            export type Holder = Holder(val: Cell)

            export func make_b(c: Cell) -> Holder
                example (Cell(1)) -> Holder(Cell(1))
                return Holder(c)
            end func
            """,
            encoding="utf-8",
        )
        (tmp_path / "Main.geno").write_text(
            """
            import CellMod (Cell)
            import ModA (Holder as HA, make_a)
            import ModB (Holder as HB, make_b)

            func main() -> String
                let a = make_a()
                let HA(av) = a
                var b = make_b(Cell(3))
                let HB(snap) = b
                b.val.n = 42
                return to_string(av) + "," + to_string(snap.n) + "," + to_string(b.val.n)
            end func
            """,
            encoding="utf-8",
        )
        graph = DependencyGraph.resolve(ProjectGraph.discover(tmp_path))
        TypeChecker().check_project_graph(graph)

        py_code = Compiler().compile_project(graph)
        js_code = JSCompiler().compile_project(graph)

        assert _run_python(py_code) == "5,3,42"
        assert _run_js(js_code) == "5,3,42"


class TestDiamondMemoizationAndASTNodeAbstractness:
    def test_deep_diamond_adt_reachability_is_memoized(self) -> None:
        from geno.copy_elision import CopyElisionPlan
        from geno.lexer import Lexer
        from geno.parser import Parser
        from geno.types import UserType

        lines = ["type T0 = Leaf(x: Int)"]
        for i in range(1, 21):
            lines.append(f"type T{i} = Node{i}(a: T{i - 1}, b: T{i - 1})")
        lines.append('@untested("bench")\nfunc f() -> Int\n    return 1\nend func\n')
        src = "\n".join(lines)
        prog = Parser(Lexer(src, "<diamond>").tokenize(), src).parse_program()
        plan = CopyElisionPlan.analyze([prog])
        # Force has_field_writes=True to exercise reachability walk across 2^20 paths.
        mut_plan = CopyElisionPlan(
            has_field_writes=True,
            has_unknown_field_write=False,
            has_untyped_index_writes=False,
            mutated_user_types=frozenset({"Unrelated"}),
            type_defs=plan.type_defs,
            type_aliases=plan.type_aliases,
            aliased_import_names=plan.aliased_import_names,
            pure_leaf_functions=plan.pure_leaf_functions,
            owned_appends=plan.owned_appends,
        )
        assert mut_plan.type_may_reach_mutation(UserType("T20")) is False

        mut_leaf_plan = CopyElisionPlan(
            has_field_writes=True,
            has_unknown_field_write=False,
            has_untyped_index_writes=False,
            mutated_user_types=frozenset({"T0"}),
            type_defs=plan.type_defs,
            type_aliases=plan.type_aliases,
            aliased_import_names=plan.aliased_import_names,
            pure_leaf_functions=plan.pure_leaf_functions,
            owned_appends=plan.owned_appends,
        )
        assert mut_leaf_plan.type_may_reach_mutation(UserType("T20")) is True

    def test_mutually_recursive_cycle_reachability_is_sound(self) -> None:
        from geno.copy_elision import CopyElisionPlan
        from geno.lexer import Lexer
        from geno.parser import Parser
        from geno.types import UserType

        src = (
            "type Cell = Cell(n: Int)\n"
            "type A = A1(b: B) | A2(c: Cell)\n"
            "type B = B1(a: A)\n"
            '@untested("test")\n'
            "func main() -> Int\n"
            "    var c = Cell(1)\n"
            "    c.n = 2\n"
            "    return c.n\n"
            "end func\n"
        )
        prog = Parser(Lexer(src, "<cycle>").tokenize(), src).parse_program()
        TypeChecker().check_program(prog)
        # Query A first: while A is on the active visited stack, B hits the
        # cycle back-edge to A before A discovers Cell via A2. B must not be
        # poisoned with a cached False result.
        plan_a_first = CopyElisionPlan.analyze([prog])
        assert plan_a_first.type_may_reach_mutation(UserType("A")) is True
        assert plan_a_first.type_may_reach_mutation(UserType("B")) is True

        # Also verify the reverse query order on a fresh plan.
        plan_b_first = CopyElisionPlan.analyze([prog])
        assert plan_b_first.type_may_reach_mutation(UserType("B")) is True
        assert plan_b_first.type_may_reach_mutation(UserType("A")) is True

    def test_ast_node_uses_plain_type_while_preserving_isabstract(self) -> None:
        import inspect

        from geno import ast_nodes

        assert type(ast_nodes.ASTNode) is type
        for base in (
            ast_nodes.ASTNode,
            ast_nodes.Expression,
            ast_nodes.Statement,
            ast_nodes.Pattern,
            ast_nodes.TypeAnnotation,
            ast_nodes.Definition,
        ):
            assert inspect.isabstract(base)
        assert not inspect.isabstract(ast_nodes.IntegerLiteral)

    def test_recursive_diamond_visits_each_type_body_once(self, monkeypatch):
        from geno.copy_elision import CopyElisionPlan
        from geno.parser import parse
        from geno.types import UserType

        depth = 14
        lines = [
            "type Cell = Cell(n: Int)",
            f"type T0 = Leaf(x: Int) | Back(root: T{depth})",
        ]
        lines.extend(
            f"type T{i} = Node{i}(a: T{i - 1}, b: T{i - 1})"
            for i in range(1, depth + 1)
        )
        lines.append(
            '@untested("test")\nfunc main() -> Int\n'
            "    var c = Cell(1)\n    c.n = 2\n    return c.n\nend func\n"
        )
        program = parse("\n".join(lines))
        TypeChecker().check_program(program)
        plan = CopyElisionPlan.analyze([program])
        assert plan.has_any_value_writes
        calls = 0
        check_annotation = CopyElisionPlan.annotation_may_reach_mutation

        def counted(self, *args, **kwargs):
            nonlocal calls
            calls += 1
            return check_annotation(self, *args, **kwargs)

        monkeypatch.setattr(CopyElisionPlan, "annotation_may_reach_mutation", counted)
        assert not plan.type_may_reach_mutation(UserType(f"T{depth}"))
        assert not plan.type_may_reach_mutation(UserType("T0"))
        # Two fields per node, one leaf and one edge back to the root.
        assert calls <= 2 * depth + 2
