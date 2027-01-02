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
    acos acosh asin asinh atan atan2 atanh cbrt ceiling cosh degrees divmod erf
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

# What to write for the ones above that come up most.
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

# Functions of a standard module whose names say nothing of that module: the
# call may mean something else, so importing the module is only a hint.
VAGUE_FUNCTION_NAMES = frozenset({"format", "parse"})

# Names in ``_FOREIGN_NAMES`` whose Geno operation can give another result,
# with what differs.
_CHANGED_RESULTS = {
    "dedup": "unique removes every repeat, not only the ones side by side",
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
