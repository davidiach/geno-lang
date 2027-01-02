"""Which known name a written one is a slip of the keys for."""

from __future__ import annotations

import re
from collections.abc import Collection
from functools import lru_cache


@lru_cache(maxsize=16384)
def transposition_distance(a: str, b: str, substitution: int = 1) -> int:
    """Edit distance that counts swapping two adjacent letters as one edit.

    With ``substitution=2`` a changed letter costs a deletion and an
    insertion, which separates typos from different words.
    """
    rows = [list(range(len(b) + 1))] + [
        [i] + [0] * len(b) for i in range(1, len(a) + 1)
    ]
    for i in range(1, len(a) + 1):
        for j in range(1, len(b) + 1):
            cost = substitution if a[i - 1] != b[j - 1] else 0
            rows[i][j] = min(
                rows[i - 1][j] + 1, rows[i][j - 1] + 1, rows[i - 1][j - 1] + cost
            )
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                rows[i][j] = min(rows[i][j], rows[i - 2][j - 2] + 1)
    return rows[-1][-1]


_NAME_WORDS = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|[0-9]+")


def _slip_of(written: str, known: str) -> bool:
    """Whether one word is the other with letters swapped, lost or doubled.

    A changed letter (`lower`, `power`) and letters added at an end (`item`,
    `items`; `sin`, `asin`) make another word as often as a slip, except a
    doubled last letter (`lengthh`). In a word of three letters a lost or
    extra one does too (`sin`, `sign`).
    """
    short, long = sorted((written, known), key=len)
    if len(short) < 3 or len(long) - len(short) > 1 or not (short + long).isalpha():
        return False
    if long.startswith(short) or long.endswith(short):
        return set(long[len(short) :]) == {short[-1]} and long.startswith(short)
    edits = transposition_distance(written, known)
    if transposition_distance(written, known, substitution=2) != edits:
        return False
    return len(short) > 3 or len(short) == len(long)


def likely_typo(name: str, best: str, candidates: set[str]) -> bool:
    """Whether ``best`` is the one candidate ``name`` is a slip of the keys for.

    One edit, or two for names of six letters or more, counting a swap of
    adjacent letters as one, and no other candidate as close. Every word of
    the two names must be the same or a slip of the other's (``_slip_of``), so
    `row_a` is not a typo of `row_b`, `width2` of `width1` or `ns` of `n`.
    """
    distance = transposition_distance(name, best)
    if distance > (1 if len(name) < 6 else 2) or min(len(name), len(best)) < 3:
        return False
    written, known = (
        [word.lower() for word in _NAME_WORDS.findall(text)] for text in (name, best)
    )
    same_words = len(written) == len(known) and all(
        a == b or _slip_of(a, b) for a, b in zip(written, known)
    )
    joined, known_joined = "".join(written), "".join(known)
    # `lis1t` for `list1`: its one digit is a place away.
    moved_digit = (
        len(name) == len(best) >= 5
        and sum(char.isdigit() for char in name) == 1
        and sorted(joined) == sorted(known_joined)
        and re.sub(r"\d", "", joined) == re.sub(r"\d", "", known_joined)
    )
    respaced = joined == known_joined and re.findall(r"\d+", name) == re.findall(
        r"\d+", best
    )
    if not (respaced or same_words or moved_digit):
        return False
    return not any(
        other != best and transposition_distance(name, other) <= distance
        for other in candidates
        if abs(len(other) - len(name)) <= distance
    )


def misspelled_keyword(word: str, keywords: Collection[str]) -> tuple[str | None, bool]:
    """The one of ``keywords`` that ``word`` misspells, and whether that is sure.

    ``keywords`` are the ones that the code around ``word`` allows. It is sure
    for a capital letter (``Return``) and a slip of the keys (``likely_typo``,
    or ``od`` for ``do``), and not for a changed or an added letter, which
    makes another name as often.
    """
    word = word if word.isupper() else word.lower()
    if word in keywords:
        return word, True
    near = sorted((transposition_distance(word, other), other) for other in keywords)
    if not near or near[0][0] >= len(near[0][1]):
        return None, False
    distance, best = near[0]
    if len(near) > 1 and near[1][0] == distance:
        return None, False
    if likely_typo(word, best, set(keywords)) or (
        len(word) == 2 and word == best[::-1]
    ):
        return best, True
    return (best, False) if distance == 1 else (None, False)
