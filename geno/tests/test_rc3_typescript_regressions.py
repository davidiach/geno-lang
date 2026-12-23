"""Strict TypeScript consumers of the declarations Geno generates."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from geno.js_compiler import generate_dts
from geno.parser import parse
from geno.tests._script_runner import GENERATED_PROGRAM_TIMEOUT

ROOT = Path(__file__).resolve().parents[2]
LIBRARY = """
export func maybe_number(present: Bool) -> Option[Int]
    example true -> Some(7)
    example false -> None
    if present then
        return Some(7)
    end if
    return None
end func

export func read_number(value: Option[Int]) -> Int
    example Some(7) -> 7
    example None -> -1
    match value with
        | Some(number) -> return number
        | None -> return -1
    end match
end func

export func nested_option(present: Bool) -> Option[Option[Int]]
    example true -> Some(Some(7))
    example false -> Some(None)
    return Some(maybe_number(present))
end func

export func read_nested(value: Option[Option[Int]]) -> Int
    example Some(Some(7)) -> 7
    example Some(None) -> -1
    example None -> -2
    match value with
        | Some(inner) -> return read_number(inner)
        | None -> return -2
    end match
end func

export func option_list() -> List[Option[Int]]
    example () -> [Some(7), None]
    return [Some(7), None]
end func

export func echo_option[T](value: Option[T]) -> Option[T]
    example Some(7) -> Some(7)
    return value
end func

export func echo_unit(value: Option[Unit]) -> Option[Unit]
    example Some(()) -> Some(())
    example None -> None
    return value
end func

export func unit_values() -> Option[List[Option[Unit]]]
    example () -> Some([Some(()), None])
    return Some([Some(()), None])
end func

export func unit_list() -> Option[List[Unit]]
    example () -> Some([()])
    return Some([()])
end func

export func noop() -> Unit
    example () -> ()
    return ()
end func
"""


def test_option_declarations_describe_tags_and_payload_types():
    declarations = generate_dts(parse(LIBRARY))
    assert "readonly _tag: 'Some'" in declarations
    assert "readonly value: number" in declarations
    assert "readonly _tag: 'None'" in declarations
    assert "readonly value: T" in declarations
    assert "| null" not in declarations
    assert "readonly value: null" in declarations
    assert "export declare function noop(): void;" in declarations


@pytest.fixture
def typescript():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is required for the TypeScript consumer test")
    tsc = Path(
        os.environ.get(
            "GENO_TEST_TSC", str(ROOT / "vscode-geno/node_modules/typescript/bin/tsc")
        )
    )
    if not tsc.is_file():
        pytest.skip(
            "TypeScript is not installed; run npm ci in vscode-geno or set "
            "GENO_TEST_TSC to its bin/tsc JavaScript entrypoint"
        )
    return node, tsc


def _compile_library(tmp_path, library, **modules):
    for name, module in modules.items():
        (tmp_path / f"{name}.geno").write_text(module, encoding="utf-8")
    source = tmp_path / "Library.geno"
    source.write_text(library, encoding="utf-8")
    (tmp_path / "package.json").write_text('{"type":"module"}', encoding="utf-8")
    compiled = subprocess.run(
        [
            sys.executable,
            "-m",
            "geno",
            "compile",
            str(source),
            "--target",
            "js",
            "--esm",
            "-o",
            str(tmp_path / "library.js"),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert compiled.returncode == 0, compiled.stderr
    assert (tmp_path / "library.d.ts").is_file()


@pytest.fixture
def typescript_library(tmp_path, typescript):
    _compile_library(tmp_path, LIBRARY)
    return tmp_path, *typescript


def _typecheck(directory, node, tsc, filename):
    return subprocess.run(
        [
            node,
            str(tsc),
            "--pretty",
            "false",
            "--strict",
            "--module",
            "nodenext",
            "--target",
            "es2020",
            "--noEmitOnError",
            filename,
        ],
        cwd=directory,
        capture_output=True,
        text=True,
        timeout=GENERATED_PROGRAM_TIMEOUT,
    )


def test_tagged_option_consumers_typecheck_and_execute(typescript_library):
    directory, node, tsc = typescript_library
    (directory / "consumer.ts").write_text(
        """
import {
    maybe_number, read_number, nested_option, read_nested, option_list, echo_option,
    echo_unit, unit_values, unit_list
} from "./library.js";

for (const present of [true, false]) {
    const result = maybe_number(present);
    console.log(result._tag === "Some" ? result.value.toFixed(1) : "none");
    console.log(read_number(result));
    const nested = nested_option(present);
    console.log(read_nested(nested));
    if (nested._tag === "Some" && nested.value._tag === "Some") {
        console.log(nested.value.value.toFixed(1));
    }
}
console.log(read_number({ _tag: "Some", value: 12 }));
console.log(read_number({ _tag: "None" }));
console.log(read_nested({ _tag: "Some", value: { _tag: "None" } }));
console.log(read_nested({ _tag: "None" }));
console.log(option_list().map(read_number).join(","));
const word = echo_option({ _tag: "Some", value: "geno" });
if (word._tag === "Some") console.log(word.value.toUpperCase());
console.log(JSON.stringify(echo_unit({ _tag: "Some", value: null })));
console.log(JSON.stringify(echo_unit({ _tag: "None" })));
const units = unit_values();
if (units._tag === "Some") {
    for (const unit of units.value) {
        if (unit._tag === "Some") {
            const payload: null = unit.value;
            console.log(JSON.stringify(payload));
        } else console.log("none");
    }
}
const list = unit_list();
if (list._tag === "Some") {
    const values: null[] = list.value;
    console.log(JSON.stringify(values));
}
""",
        encoding="utf-8",
    )
    checked = _typecheck(directory, node, tsc, "consumer.ts")
    assert checked.returncode == 0, checked.stdout + checked.stderr
    executed = subprocess.run(
        [node, "consumer.js"],
        cwd=directory,
        capture_output=True,
        text=True,
        timeout=GENERATED_PROGRAM_TIMEOUT,
    )
    assert executed.returncode == 0, executed.stderr
    assert executed.stderr == ""
    assert executed.stdout == (
        "7.0\n7\n7\n7.0\nnone\n-1\n-1\n12\n-1\n-1\n-2\n7,-1\nGENO\n"
        '{"_tag":"Some","value":null}\n{"_tag":"None"}\nnull\nnone\n[null]\n'
    )


@pytest.mark.parametrize(
    "misuse",
    [
        "const scalar: number | null = maybe_number(true);",
        "const result = maybe_number(true); if (result !== null) result.toFixed(1);",
        "read_number(null);",
        "read_number(7);",
        'read_number({ _tag: "Some", value: "wrong" });',
        'read_nested({ _tag: "Some", value: 7 });',
        'echo_unit({ _tag: "Some", value: undefined });',
    ],
)
def test_option_declarations_reject_scalar_and_null_misuse(typescript_library, misuse):
    directory, node, tsc = typescript_library
    (directory / "invalid.ts").write_text(
        'import { maybe_number, read_number, read_nested, echo_unit } from "./library.js";\n'
        + misuse
        + "\n",
        encoding="utf-8",
    )
    checked = _typecheck(directory, node, tsc, "invalid.ts")
    assert checked.returncode != 0
    diagnostics = checked.stdout + checked.stderr
    assert "invalid.ts(2," in diagnostics
    assert "error TS" in diagnostics
    assert not (directory / "invalid.js").exists()


DECLARATIONS = """
type P = Pt(x: Int)
type Shape = Shape(r: Float, inner: Option[Shape]) | Dot
type Tree[K, V] = Leaf | Node(key: K, value: V, kids: List[Tree[K, V]])
type Pair[T] = (T, T)
type Promise = Promise(kept: Bool, unit: Unit)

@untested("declaration")
func point(x: Int) -> P
    return Pt(x)
end func

@untested("declaration")
func shape(function: Int, delete: Int = 3) -> Shape
    return Shape(int_to_float(function + delete), Some(Dot))
end func

@untested("declaration")
func tree() -> Tree[String, Int]
    return Node(key: "a", value: 1, kids: [Leaf])
end func

@untested("declaration")
func swap[T](pair: Pair[T]) -> Pair[T]
    return (pair.1, pair.0)
end func

@untested("declaration")
func total(items: Set[Int]) -> Int
    return set_size(items)
end func

@untested("declaration")
func one_item() -> Set[Int]
    return set_from_list([1])
end func

@untested("declaration")
func half(n: Int) -> Result[Int, String]
    if n % 2 == 0 then
        return Ok(n / 2)
    end if
    return Err("odd")
end func

@untested("declaration")
func json(value: JsonValue) -> JsonValue
    return value
end func

@untested("declaration")
async func later(x: Int) -> Int
    return x
end func
"""


@pytest.mark.parametrize(
    "declaration",
    [
        "export type P = Pt;",
        "export type Shape = { readonly _tag: 'Shape'; readonly r: number; ",
        "export interface Node<K, V> {",
        "export declare function Leaf(): Leaf;",
        "export type Tree<K, V> = Leaf | Node<K, V>;",
        "export type Pair<T> = [T, T];",
        "  readonly unit: null;",
        "export declare function shape(function_kw: number, delete_kw?: number): Shape;",
        "export declare function tree(): Tree<string, number>;",
        "export declare function json(value: unknown): unknown;",
        "export declare function later(x: number): globalThis.Promise<number>;",
    ],
)
def test_declarations_describe_the_emitted_definitions(declaration):
    assert declaration in generate_dts(parse(DECLARATIONS))


def test_declared_types_typecheck_and_execute(tmp_path, typescript):
    _compile_library(tmp_path, DECLARATIONS)
    (tmp_path / "consumer.ts").write_text(
        """
import {
    P, Shape, Dot, Promise_g as Kept, point, shape, tree, swap, total, one_item, half, later
} from "./library.js";

const p: P = point(1);
const s: Shape = shape(1);
const outer: Shape = Shape(2, { _tag: "Some", value: Dot() });
const words: [string, string] = swap(["a", "b"]);
const root = tree();
const result = half(3);
console.log(p.x, s._tag === "Shape" ? s.r : "dot", outer._tag, words.join());
console.log(root._tag === "Node" ? root.key + root.value + root.kids[0]._tag : "leaf");
console.log(result._tag === "Ok" ? result.value : result.error.toUpperCase());
console.log(total(one_item()), Kept(true, null).kept);
later(4).then((n: number) => console.log(n));
""",
        encoding="utf-8",
    )
    checked = _typecheck(tmp_path, *typescript, "consumer.ts")
    assert checked.returncode == 0, checked.stdout + checked.stderr
    executed = subprocess.run(
        [typescript[0], "consumer.js"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=GENERATED_PROGRAM_TIMEOUT,
    )
    assert (executed.stdout, executed.stderr) == (
        "1 4 Shape b,a\na1Leaf\nODD\n1 true\n4\n",
        "",
    )


SHADES = """
export type Name = String
export type Color = Rgb(red: Int, next: Option[Color])
export type Promise = Promise(kept: Bool)
export type Tree[T] = Leaf | Node(value: T, kids: List[Tree[T]])
"""
PAINTS = """
import Shades
export type Paint = Paint(color: Color, name: Name, promise: Promise)
export type Paints = List[Paint]
export func paint(red: Int) -> Paint
    example 1 -> Paint(Rgb(1, None), "red", Promise(true))
    return Paint(Rgb(red, None), "red", Promise(true))
end func
"""
PAINT_SHOP = """
import DateTime
import Paints (Paints, paint, Paint as Tin)
import Shades (Tree)
type Color = Warm | Cold

@untested("declaration")
func color(tin: Tin, day: DateTime) -> Color
    return Warm
end func

@untested("declaration")
func shelf(red: Int) -> Paints
    return [paint(red)]
end func

@untested("declaration")
async func sorted_tins(paints: Paints) -> Tree[Tin]
    return Node(paints[0], [Leaf])
end func
"""


def test_declarations_describe_the_types_of_other_modules(tmp_path):
    _compile_library(tmp_path, PAINT_SHOP, Paints=PAINTS, Shades=SHADES)
    declarations = (tmp_path / "library.d.ts").read_text(encoding="utf-8")
    assert "unknown" not in declarations
    lines = declarations.splitlines()
    for line in (
        "export type Color = Warm | Cold;",
        "export declare function color(tin: Paint, day: DateTime): Color;",
        "export declare function shelf(red: number): Paints;",
        "export declare function sorted_tins(paints: Paints): Promise<Tree<Paint>>;",
        "export type DateTime = { readonly _tag: 'DateTime'; "
        "readonly timestamp: number; };",
        "export type Paints = Array<Paint>;",
        "export type Name = string;",
        # Two modules' types of one name, and one of TypeScript's.
        "export type Paint = { readonly _tag: 'Paint'; readonly color: Shades_Color; "
        "readonly name: Name; readonly promise: Shades_Promise; };",
        "export type Shades_Promise = { readonly _tag: 'Promise'; "
        "readonly kept: boolean; };",
    ):
        assert lines.count(line) == 1, line
    # The module exports no constructor of theirs.
    assert "function Paint(" not in declarations


def test_types_of_other_modules_typecheck_and_execute(tmp_path, typescript):
    _compile_library(tmp_path, PAINT_SHOP, Paints=PAINTS, Shades=SHADES)
    (tmp_path / "consumer.ts").write_text(
        """
import { color, shelf, sorted_tins, type Paint, type Shades_Color } from "./library.js";

const tin: Paint = shelf(7)[0];
const shade: Shades_Color = tin.color;
console.log(shade.red, shade.next._tag, tin.name.toUpperCase(), tin.promise.kept);
console.log(color(tin, { _tag: "DateTime", timestamp: 1 })._tag);
sorted_tins([tin]).then((tree) => {
    if (tree._tag === "Node") console.log(tree.value.name, tree.kids[0]._tag);
});
""",
        encoding="utf-8",
    )
    checked = _typecheck(tmp_path, *typescript, "consumer.ts")
    assert checked.returncode == 0, checked.stdout + checked.stderr
    executed = subprocess.run(
        [typescript[0], "consumer.js"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=GENERATED_PROGRAM_TIMEOUT,
    )
    assert (executed.stdout, executed.stderr) == (
        "7 None RED true\nWarm\nred Leaf\n",
        "",
    )


def test_declarations_include_what_the_entry_module_re_exports(tmp_path):
    _compile_library(
        tmp_path,
        "export import Paints (paint as max, Paints)\n"
        "export import Shades (Tree, Color as Shade)\n",
        Paints=PAINTS,
        Shades=SHADES,
    )
    declarations = (tmp_path / "library.d.ts").read_text(encoding="utf-8")
    lines = declarations.splitlines()
    for line in (
        "export declare function max_(red: number): Paint;",
        "export declare function Leaf(): Leaf;",
        "export declare function Node<T>(value: T, kids: Array<Tree<T>>): Node<T>;",
        "export type Paints = Array<Paint>;",
        "export type Shade = { readonly _tag: 'Rgb'; readonly red: number; "
        "readonly next: { readonly _tag: 'Some'; readonly value: Shade } "
        "| { readonly _tag: 'None' }; };",
    ):
        assert lines.count(line) == 1, line
    # The names are those that the ES module exports.
    exported = (tmp_path / "library.js").read_text(encoding="utf-8")
    names = re.findall(r" as (\w+)", exported[exported.rindex("export {") :])
    declared = re.findall(r"export declare function (\w+)", declarations)
    assert sorted(names) == sorted(declared)


SHAPES = """
export type Sq = Sq(n: Int)
export type Shape[T] = Shape(r: Float, tag: T) | Dot
export type Color = Red | Blue(depth: Int)
export type Vow = Vow(kept: Bool)
export func area(s: Sq) -> Int
    example Sq(3) -> 9
    return s.n * s.n
end func
export func paint(c: Color) -> Color
    example Red -> Red
    return c
end func
export func dup(c: Color) -> Color
    example Red -> Red
    return c
end func
"""
SHAPE_SHOP = """
export import Shapes (Sq, Sq as Square, Shape, Vow as Promise, Blue as Sky)
export import Shapes (area, area as surface, paint, dup)
"""
REEXPORTS = """
export import ShapeShop
type Color = Warm | Cold

@untested("declaration")
func dup(n: Int) -> Color
    return Warm
end func

export @untested("declaration")
func twice(n: Int) -> Int
    return n * 2
end func
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is required")
def test_declarations_name_what_the_module_reexports(tmp_path):
    _compile_library(tmp_path, REEXPORTS, ShapeShop=SHAPE_SHOP, Shapes=SHAPES)
    declarations = (tmp_path / "library.d.ts").read_text(encoding="utf-8")
    exported = subprocess.run(
        [
            "node",
            "-e",
            'import("./library.js").then((m) => console.log(Object.keys(m).join()))',
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=GENERATED_PROGRAM_TIMEOUT,
    )
    declared = re.findall(r"^export declare function (\w+)", declarations, re.MULTILINE)
    assert sorted(declared) == exported.stdout.strip().split(",")
    assert "unknown" not in declarations


def test_reexported_definitions_typecheck_and_execute(tmp_path, typescript):
    _compile_library(tmp_path, REEXPORTS, ShapeShop=SHAPE_SHOP, Shapes=SHAPES)
    (tmp_path / "consumer.ts").write_text(
        """
import {
    Sq, Square, Shape, Dot, Sky, Promise_g as Vow, area, surface, paint, dup, twice
} from "./library.js";

const sq: Sq = Sq(3);
const square: Square = Square(4);
const shape: Shape<string> = Shape(1.5, "tag");
const shapes: Shape<string>[] = [shape, Dot()];
const color = dup(paint(Sky(7)));
console.log(area(sq), surface(square), twice(5), Vow(true).kept);
console.log(shapes.map((s) => (s._tag === "Shape" ? s.tag : "dot")).join());
console.log(color._tag === "Blue" ? color.depth : "red");
""",
        encoding="utf-8",
    )
    checked = _typecheck(tmp_path, *typescript, "consumer.ts")
    assert checked.returncode == 0, checked.stdout + checked.stderr
    executed = subprocess.run(
        [typescript[0], "consumer.js"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=GENERATED_PROGRAM_TIMEOUT,
    )
    assert (executed.stdout, executed.stderr) == ("9 16 10 true\ntag,dot\n7\n", "")
