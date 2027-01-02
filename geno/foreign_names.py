"""Names other languages have for operations, where Geno's nearest name means
something else.

``typechecker._FOREIGN_NAMES`` lists the names that Geno spells differently and
that a fix can therefore rename. The names here must not be taken for typos:
`sign` is not a slip of `sin`, and `rsplit_once` splits at another place than
`split_once`, so a rename would change what the program computes.
"""

from __future__ import annotations

from collections.abc import Sequence

from .ast_nodes import CallArg, StringLiteral

# Operations without a Geno name of their own. An undefined one gets no
# "Did you mean"; some have a hint in FOREIGN_OPERATION_HINTS.
_KNOWN_OPERATIONS = """
    acos acosh asin asinh atan atan2 atanh cbrt cosh degrees divmod erf
    exp expm1 fabs factorial fmod fract frexp fround fsum gamma gcd hypot imul
    int_max int_min is_even is_nan is_not is_odd isqrt lcm ldexp ln log10 log1p
    log2 max_int mean median min_int mod modf neg negate number odd even pos
    product quot radians rem rounded rounds short sign signum sinh sqr stddev
    tan tanh trunc variance

    bin capitalize center chop compare cmp encode decode fmt gsub sub title
    title_case swapcase removeprefix removesuffix partition rpartition replacen
    rindex rsplit rsplit_once rsplitn splitn split_at splitAt split_off sprintf
    printf strip_prefix strip_suffix squeeze translate zfill

    binary_search chain chunk_by chunked_by combinations cons count_by countBy
    cycle drop_while dropWhile dropwhile filter_not filterNot filter_false find_map
    flip foldr foldr1 foldl1 fold_while gather inject inspect iterate lines_of
    list_of mapM map_or map_or_else map_while max_by maxBy min_by minBy min_max
    minmax pairwise permutations product_of reduce_right reduceRight reject
    resize rotate rotate_left rotate_right sample scan shuffle skip_while sliding
    sort_desc sort_descending sorted_by sortedWith span splice sum_by sumBy swap
    swap_remove symmetric_difference tails tally transpose truncate uncons unzip
    windows windowed zip_with zipWith

    expect_err get_or_insert invert ok_or_else or_else unwrap_err
    unwrap_or_default unwrap_or_else update

    args assert call compose const delay double eq exit expect ge gt half id input
    intern le lt ne neg pass quit rand seed short time triple
"""
KNOWN_OPERATIONS = frozenset(_KNOWN_OPERATIONS.split())

# What to write for the ones above that come up most, called or not.
FOREIGN_OPERATION_HINTS = {
    "double": (
        "To make a Float of an Int write int_to_float(x); to multiply by two "
        "write x * 2"
    ),
    "int_max": "Geno has no largest Int: start from the first value, or from None",
    "int_min": "Geno has no smallest Int: start from the first value, or from None",
    "max_int": "Geno has no largest Int: start from the first value, or from None",
    "min_int": "Geno has no smallest Int: start from the first value, or from None",
    "printf": (
        "print(value) writes one value and ends the line; put values in its text "
        'with an f-string, as in print(f"{n} items")'
    ),
    "rsplit_once": (
        "Find the last separator with last_index_of, then take the two parts "
        "with substring"
    ),
    "sprintf": 'Put values in a text with an f-string, as in f"{n} items"',
    "unwrap_err": "Read the error of a Result with match: | Err(e) -> ...",
}

_AVERAGE = (
    "Divide the sum by the length, as in xs.sum() / xs.length(); two Ints give an "
    "Int, so convert them with int_to_float first"
)
_RANDOM = "random_int(low, high) and random_float() give random numbers"
_READ_INPUT = (
    "stdin_read_all() reads the whole input, and stdin_each_line(callback) one "
    "line at a time"
)
_PANIC = (
    'Return Err("...") from a function that returns Result, or stop with panic("...")'
)
_ENV = "env_get(name) returns an Option[String]"
_FILES = (
    "fs_read_text(path) and fs_write_text(path, text) read and write a file; each "
    "returns a Result"
)
_TYPE_TEST = (
    "Every type is known before the program runs; match tells the constructors of "
    "a type apart"
)
_ASSERT_EQUAL = "In a test block, write assert a == b"
_JSON_READ = (
    "json_parse(text) reads any JSON and json_decode[T](text) a value of type T; "
    "each returns a Result"
)
_PRINT = "print(value) writes a value and ends the line"
_JSON_WRITE = "json_encode(value) writes a value as JSON text"
_POWER = "Geno writes powers with '**': a ** b"
_NO_COPY = "Values do not change, so they need no copy; array_copy copies an Array"
_STOP = "The program ends when main returns; main may return an Int as the exit status"

# What to write for a call of a function that Geno has no function for.
FUNCTION_HINTS = {
    "args": "cli_args() returns the program's arguments",
    "argv": "cli_args() returns the program's arguments",
    "assertEqual": _ASSERT_EQUAL,
    "assert_eq": _ASSERT_EQUAL,
    "assert_equal": _ASSERT_EQUAL,
    "average": _AVERAGE,
    "avg": _AVERAGE,
    "bin": 'f"{n:b}" writes a number in binary',
    "bool": "Write the test, as in n != 0 or not s.is_empty()",
    "cmp": "Compare with <, == and >; xs.sort_by(fn(x) -> key) sorts by a key",
    "compare": "Compare with <, == and >; xs.sort_by(fn(x) -> key) sorts by a key",
    "copy": _NO_COPY,
    "deepcopy": _NO_COPY,
    "clone": _NO_COPY,
    "dict": "{} is the empty Map; map_from_list(pairs) makes one from pairs",
    "debug": _PRINT,
    "echo": _PRINT,
    "empty_list": "The empty List is []",
    "empty_map": "The empty Map is {}",
    "env": _ENV,
    "error": _PANIC,
    "exit": _STOP,
    "expt": _POWER,
    "fail": _PANIC,
    "fetch": "http_fetch(url) returns a Result with the response's text",
    "get_env": _ENV,
    "getenv": _ENV,
    "gets": _READ_INPUT,
    "group": "xs.group_by(fn(x) -> key) returns a list of (key, elements)",
    "hex": 'f"{n:x}" writes a number in hexadecimal',
    "http_get": "http_fetch(url) returns a Result with the response's text",
    "input": _READ_INPUT,
    "isinstance": _TYPE_TEST,
    "json_dumps": _JSON_WRITE,
    "json_loads": _JSON_READ,
    "just": "The constructor is Some(value)",
    "list": "A List is written [1, 2]; to_chars, to_list and entries make one",
    "mean": _AVERAGE,
    "minus": "Write a - b",
    "new_map": "The empty Map is {}",
    "oct": 'f"{n:o}" writes a number in octal',
    "open": _FILES,
    "parse_json": _JSON_READ,
    "plus": "Write a + b",
    "power": _POWER,
    "prompt": _READ_INPUT,
    "quit": _STOP,
    "raise": _PANIC,
    "rand": _RANDOM,
    "rand_int": _RANDOM,
    "randint": _RANDOM,
    "random": _RANDOM,
    "readFile": _FILES,
    "read_file": _FILES,
    "read_line": _READ_INPUT,
    "readline": _READ_INPUT,
    "replicate": "[value for i in range(n)] repeats a value n times",
    "repr": "to_string(value) gives the text that print writes",
    "rest": "xs[1:] is the list without its first element",
    "set": "set_from_list(xs) makes a Set",
    "sleep": "sleep_ms(milliseconds) waits, as in sleep_ms(1000) for one second",
    "time": "clock_now() is the time in seconds",
    "times": "Write a * b",
    "todo": 'panic("...") stops the program where code is missing',
    "trunc": "float_to_int(x) drops the fraction",
    "truncate": "float_to_int(x) drops the fraction",
    "tuple": "A tuple is written (a, b)",
    "typeof": _TYPE_TEST,
    "unimplemented": 'panic("...") stops the program where code is missing',
    "unreachable": 'panic("...") stops the program at a place it cannot reach',
    "write": _PRINT,
    "writeFile": _FILES,
    "write_file": _FILES,
}

_IMMUTABLE_LIST = (
    "A List is immutable: xs.append(value) returns a new list. To grow a "
    "collection in place, use a Vec (vec_new(), v.push(value))"
)
_FOLD = "Geno folds with a starting value: xs.fold(initial: ..., reducer: fn(acc, x) -> ...)"
_LOOP = "Loop with for x in xs do ... end for"
_ELEMENT = "xs[i] reads an element, xs[-1] the last, and xs.get(i) gives an Option"
_FIRST = "[value] + xs is the list with a value before the others"
_LAST_ELEMENTS = "xs[-2:] is the last two elements"
_ALL_BUT_LAST = "xs[:-1] is the list without its last element"
_LEAVE_OUT = "xs[:i] + xs[i + 1:] is the list without the element at i"
_REPLACE_ELEMENT = "xs.set_at(index: i, value: v) is the list with another element at i"
_SLICE = "s[start:stop] is a piece of a String, as in s[:3], s[2:] or s[-1:]"
_CHARACTER = "s[i] is the character at i, s[0] the first and s[-1] the last"
_PARSE = "s.parse_int() and s.parse_float() read a number and return an Option"
_CODE = "char_code(s[i]) is the code of the character at i"
_JOIN_TEXT = 'Strings join with +, as in s + "more", or an f-string'
_CAPITAL = "s[:1].to_upper() + s[1:] is the text with a capital first letter"
_JOIN_MAPS = (
    "a.merge(b) has the entries of both maps, b's where both have a key; "
    "m.insert(key, value) adds one"
)
_ENTRY_LOOP = "Loop with for (key, value) in m.entries() do ... end for"
_ENTRY = "m.get(key) gives an Option, and m.get(key, default) the value or the default"
_CHANGE_ENTRY = (
    "m.insert(key, value) is the map with one entry changed, where the value can "
    "use m.get(key, default)"
)
_EVEN = "Write n % 2 == 0"

# Methods other languages have, by the type Geno lacks them on, where no one
# method does the same.
_METHOD_HINTS = {
    "ListType": {
        "add": _IMMUTABLE_LIST,
        "push": _IMMUTABLE_LIST,
        "push_back": _IMMUTABLE_LIST,
        "extend": (
            "Join two lists with xs.concat(ys) or xs + ys, which return a new list"
        ),
        "pop": (
            "A List is immutable: xs.last() reads the last element and "
            "xs.slice(start: 0, stop: xs.length() - 1) drops it. A Vec has pop"
        ),
        "reduce": _FOLD,
        "inject": _FOLD,
        "iter": "A List needs no iterator: call map, filter or fold on it directly",
        "into_iter": (
            "A List needs no iterator: call map, filter or fold on it directly"
        ),
        "collect": "map and filter already return a List: remove .collect()",
        "to_list": "It is already a List: remove .to_list()",
        "forEach": _LOOP,
        "for_each": _LOOP,
        "foreach": _LOOP,
        "each": _LOOP,
        "at": _ELEMENT,
        "nth": _ELEMENT,
        "elem": _ELEMENT,
        "get_or": "xs.get(i).unwrap_or(default) reads an element or a default",
        "prepend": _FIRST,
        "push_front": _FIRST,
        "add_first": _FIRST,
        "unshift": _FIRST,
        "cons": _FIRST,
        "insert": "xs[:i] + [value] + xs[i:] is the list with a value added at i",
        "remove_at": _LEAVE_OUT,
        "delete_at": _LEAVE_OUT,
        "remove": (
            "xs.filter(fn(x) -> x != value) leaves out a value; "
            "xs[:i] + xs[i + 1:] leaves out the element at i"
        ),
        "delete": (
            "xs.filter(fn(x) -> x != value) leaves out a value; "
            "xs[:i] + xs[i + 1:] leaves out the element at i"
        ),
        "rest": "xs[1:] is the list without its first element",
        "init": _ALL_BUT_LAST,
        "drop_last": _ALL_BUT_LAST,
        "drop_right": _ALL_BUT_LAST,
        "skip_last": _ALL_BUT_LAST,
        "take_last": _LAST_ELEMENTS,
        "take_right": _LAST_ELEMENTS,
        "sublist": "xs[start:stop] is a part of a List",
        "split_at": "xs[:i] and xs[i:] are the two parts",
        "partition": "Call filter twice, the second time with not in the condition",
        "set": _REPLACE_ELEMENT,
        "update": _REPLACE_ELEMENT,
        "replace": _REPLACE_ELEMENT,
        "to_set": "set_from_list(xs) makes a Set",
        "to_vec": "vec_from_list(xs) makes a Vec",
        "to_array": "array_from_list(xs) makes an Array",
        "mean": _AVERAGE,
        "average": _AVERAGE,
        "avg": _AVERAGE,
        "total": "xs.sum() adds the elements",
        "product": "xs.fold(initial: 1, reducer: fn(a, b) -> a * b) multiplies them",
        "group": "xs.group_by(fn(x) -> key) returns a list of (key, elements)",
        "mapi": "Write [f(i, x) for (i, x) in xs.enumerate()]",
        "map_indexed": "Write [f(i, x) for (i, x) in xs.enumerate()]",
        "filter_map": "Write [f(x) for x in xs if condition]",
        "none": "Write not xs.any(fn(x) -> ...)",
        "find_last": "xs.reverse().find(fn(x) -> ...) finds the last one",
        "choice": "xs[random_int(0, xs.length() - 1)] is a random element",
        "copy": "A List never changes, so it needs no copy",
        "clone": "A List never changes, so it needs no copy",
    },
    "StringType": {
        "append": _JOIN_TEXT,
        "concat": _JOIN_TEXT,
        "push_str": _JOIN_TEXT,
        "slice": _SLICE,
        "sub": _SLICE,
        "left": _SLICE,
        "right": _SLICE,
        "take": _SLICE,
        "take_last": _SLICE,
        "drop": _SLICE,
        "drop_last": _SLICE,
        "skip": _SLICE,
        "tail": _SLICE,
        "at": _CHARACTER,
        "get": _CHARACTER,
        "nth": _CHARACTER,
        "first": _CHARACTER,
        "head": _CHARACTER,
        "last": _CHARACTER,
        "count": "s.split(x).length() - 1 is how many times x is in s",
        "capitalize": _CAPITAL,
        "title": _CAPITAL,
        "is_blank": "Write s.trim().is_empty()",
        "equals": "Compare with ==",
        "remove": 'Replace it with the empty text: s.replace(old: x, new: "")',
        "delete": 'Replace it with the empty text: s.replace(old: x, new: "")',
        "charCodeAt": _CODE,
        "char_code_at": _CODE,
        "bytes": "bytes_from_utf8(s) gives its bytes",
        "encode": "bytes_from_utf8(s) gives its bytes",
        "to_bytes": "bytes_from_utf8(s) gives its bytes",
        "as_int": _PARSE,
        "parse": _PARSE,
        "to_number": _PARSE,
        "zfill": 's.pad_left(width, "0") puts zeros before it',
        "iter": "s.to_chars() is the list of its characters",
    },
    "MapType": {
        "filter": "m.filter_map(fn(key, value) -> ...) keeps the entries it is true for",
        "filter_keys": (
            "m.filter_map(fn(key, value) -> ...) keeps the entries it is true for"
        ),
        "map": "m.map_values(fn(value) -> ...) changes each value",
        "update": _JOIN_MAPS,
        "union": _JOIN_MAPS,
        "extend": _JOIN_MAPS,
        "concat": _JOIN_MAPS,
        "add": "m.insert(key, value) is the map with one more entry",
        "find": _ENTRY,
        "lookup": _ENTRY,
        "alter": _CHANGE_ENTRY,
        "insert_with": _CHANGE_ENTRY,
        "setdefault": _CHANGE_ENTRY,
        "upsert": _CHANGE_ENTRY,
        "pop": "m.remove(key) is the map without an entry, and m.get(key) reads it",
        "fold": "Fold the entries: m.entries().fold(initial: ..., reducer: ...)",
        "forEach": _ENTRY_LOOP,
        "for_each": _ENTRY_LOOP,
        "foreach": _ENTRY_LOOP,
        "each": _ENTRY_LOOP,
        "exists": "m.contains_key(key) says whether a key is there",
        "member": "m.contains_key(key) says whether a key is there",
        "contains_value": "Write m.values().contains(value)",
        "copy": "A Map never changes, so it needs no copy",
        "clone": "A Map never changes, so it needs no copy",
    },
    "OptionType": {
        "filter": "Write match, or and_then with Some(x) or None for the result",
        "map_or": "Write o.map(f).unwrap_or(default)",
        "or_else": "Write match, with the other Option for | None",
        "unwrap_or_default": "Write o.unwrap_or(default) with the default",
        "unwrap_or_else": "Write o.unwrap_or(default)",
        "value": "o.unwrap_or(default) or match reads the value",
    },
    "IntType": {
        "is_even": _EVEN,
        "is_odd": "Write n % 2 != 0",
        "minus": "Write a - b",
        "mod": "Write a % b",
        "plus": "Write a + b",
        "times": "Write a * b, or a loop: for i in range(n) do ... end for",
        "to_hex": 'f"{n:x}" writes it in hexadecimal',
    },
    "FloatType": {
        "to_fixed": 'f"{x:.2f}" writes it with two decimals',
        "toFixed": 'f"{x:.2f}" writes it with two decimals',
        "trunc": "float_to_int(x) drops the fraction",
        "truncate": "float_to_int(x) drops the fraction",
    },
}


def method_hint(receiver: str, name: str) -> str:
    """What to write for a method ``name`` of the type class ``receiver``."""
    return _METHOD_HINTS.get(receiver, {}).get(name, "")


# Functions of a standard module whose names say nothing of that module: the
# call may mean something else, so importing the module is only a hint.
VAGUE_FUNCTION_NAMES = frozenset({"format", "parse"})

# Names in ``_FOREIGN_NAMES`` whose Geno operation can give another result,
# with what differs.
_CHANGED_RESULTS = {
    "dedup": "unique removes every repeat, not only the ones side by side",
    "dedupe": "unique removes every repeat, not only the ones side by side",
    "isupper": "is_upper is true only if every character is an upper-case letter",
    "islower": "is_lower is true only if every character is a lower-case letter",
    "replaceAll": (
        "replace takes plain text, not a pattern; for a pattern there is regex_replace"
    ),
    "substr": (
        "substring takes a start and an end, not a length, as in "
        "s.substring(start, start + length)"
    ),
}


def changed_result(name: str, arguments: Sequence[CallArg]) -> str:
    """What renaming a call of ``name`` would change, or '' for nothing.

    ``arguments`` are those after the value the operation is called on.
    """
    first = arguments[0].value if arguments else None
    if (
        name == "replaceAll"
        and isinstance(first, StringLiteral)
        and not set(first.value) & set("\\^$.|?*+()[]{}")
    ):
        return ""
    return _CHANGED_RESULTS.get(name, "")
