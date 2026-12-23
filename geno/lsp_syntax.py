"""What the editor reads from the words of a document that may not parse.

A document being typed is often incomplete, so the language server cannot
always ask the parser which call the cursor is in, which block is still open,
or what a function's signature is. These helpers read the text word by word
and never fail.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import NamedTuple

from .lexer import string_literal_end
from .tokens import KEYWORDS

_WORD_RE = re.compile(r"(?P<skip>\s+|//[^\n]*|/\*.*?(?:\*/|\Z))|\w+|->|.", re.DOTALL)
_CLOSERS = {"(": ")", "[": "]", "{": "}"}
_OPENERS = {closer: opener for opener, closer in _CLOSERS.items()}
_BLOCKS = {"func", "fn", "if", "match", "while", "for", "trait", "impl", "test"}


class _Word(NamedTuple):
    """A name, number, string literal or symbol, and its offsets."""

    text: str
    start: int
    end: int


@dataclass
class _Open:
    """A bracket or block that is open at some point of a document."""

    kind: str  # the bracket, or the keyword its `end` names
    start: int
    callee: _Word | None = None  # the name before a call's parenthesis
    commas: int = 0


class CallContext(NamedTuple):
    """The call around the cursor."""

    name: str
    argument: int  # how many commas precede the cursor in its argument list
    line: int  # 0-based position of the name
    column: int


def _words(source: str) -> list[_Word]:
    """Every word of ``source`` outside its whitespace and comments."""
    words: list[_Word] = []
    position = 0
    while position < len(source):
        if source[position] == '"':
            end = _string_end(source, position)
        else:
            match = _WORD_RE.match(source, position)
            assert match is not None
            end = match.end()
            if match["skip"] is not None:
                position = end
                continue
        words.append(_Word(source[position:end], position, end))
        position = end
    return words


def _string_end(source: str, start: int) -> int:
    if source.startswith('"""', start):
        close = source.find('"""', start + 3)
        return len(source) if close < 0 else close + 3
    line_start = source.rfind("\n", 0, start) + 1
    line_end = source.find("\n", start)
    line = source[line_start : None if line_end < 0 else line_end]
    return line_start + string_literal_end(line, start - line_start)


def _open_at_end(source: str, words: list[_Word]) -> list[_Open]:
    """The brackets and blocks ``words`` leave open, outermost first."""
    stack: list[_Open] = []
    # `if`, `for`, `while` and `fn` open a block only at their `then` or `do`:
    # a comprehension's `for` and a one-line lambda have no `end`.
    waiting: list[tuple[_Open | None, str, int]] = []

    def close(kind: str) -> None:
        for index in range(len(stack) - 1, -1, -1):
            if stack[index].kind == kind:
                del stack[index:]
                return

    def drop_unclosed_brackets() -> None:
        while stack and stack[-1].kind in _CLOSERS:
            stack.pop()

    previous = _Word("", 0, 0)
    before_previous = previous
    for word in words:
        text = word.text
        if text in _CLOSERS:
            called = (
                previous.text.isidentifier()
                and previous.text not in KEYWORDS
                and before_previous.text != "func"
            )
            stack.append(_Open(text, word.start, previous if called else None))
        elif text in _OPENERS:
            close(_OPENERS[text])
        elif text == ",":
            if stack:
                stack[-1].commas += 1
        elif previous.text == ".":
            pass  # a member that shares a keyword's name
        elif previous.text == "end" and text in _BLOCKS:
            close(text)
        elif text == "func":
            drop_unclosed_brackets()
            # A trait lists signatures, which have no `end func`.
            if not stack or stack[-1].kind != "trait":
                if not stack or stack[-1].kind != "impl":
                    stack.clear()
                stack.append(_Open(text, word.start))
        elif text in ("trait", "impl", "test"):
            stack[:] = [_Open(text, word.start)]
        elif text in ("let", "var", "return", "end"):
            # A statement starts here, so a bracket opened since the block
            # began was never closed. `if let` is not a statement.
            if previous.text != "if":
                drop_unclosed_brackets()
        elif text == "match":
            stack.append(_Open(text, word.start))
        elif text in ("if", "for", "while", "fn"):
            continues = text == "if" and _continues_else(source, previous, word)
            waiting.append(
                (None if continues else _Open(text, word.start), text, len(stack))
            )
        elif text in ("then", "do"):
            while waiting and (
                waiting[-1][2] > len(stack)
                or (waiting[-1][1] == "if") != (text == "then")
            ):
                waiting.pop()
            if waiting:
                opened = waiting.pop()[0]
                if opened is not None:
                    stack.append(opened)
        before_previous, previous = previous, word
    return stack


def _continues_else(source: str, previous: _Word, word: _Word) -> bool:
    """Whether an ``if`` belongs to the ``else`` before it, as in the parser:
    on the same line, or not indented further."""
    if previous.text != "else":
        return False
    return "\n" not in source[previous.end : word.start] or _column(
        source, word.start
    ) <= _column(source, previous.start)


def _column(source: str, offset: int) -> int:
    return offset - (source.rfind("\n", 0, offset) + 1)


def find_call(source: str, line: int, character: int) -> CallContext | None:
    """The innermost call whose argument list holds the 0-based position."""
    lines = source.split("\n")
    if not 0 <= line < len(lines):
        return None
    cursor = sum(len(text) + 1 for text in lines[:line])
    return _find_call(source[: cursor + min(character, len(lines[line]))], 0)


def _find_call(text: str, start: int) -> CallContext | None:
    """The call around the end of ``text``, in the code from ``start`` on."""
    words = [
        _Word(word, begin + start, end + start)
        for word, begin, end in _words(text[start:])
    ]
    if len(words) > 1 and words[-1].text[0] == '"' and words[-2].text == "f":
        interpolation = _open_interpolation(text, words[-1].start)
        if interpolation is not None:
            call = _find_call(text, interpolation)
            if call is not None:
                return call
    for item in reversed(_open_at_end(text, words)):
        if item.callee is not None:
            name = item.callee
            return CallContext(
                name.text,
                item.commas,
                text.count("\n", 0, name.start),
                _column(text, name.start),
            )
        if item.kind not in _CLOSERS and item.kind not in ("if", "match"):
            return None  # a statement of its own, such as in a lambda's body
    return None


def _open_interpolation(text: str, quote: int) -> int | None:
    """Where the f-string interpolation ``text`` ends in starts, if it does.

    ``quote`` is the offset of the f-string's opening quote.
    """
    index = quote + 1
    while index < len(text):
        if text[index] == "\\":
            index += 2
        elif text[index] == '"':
            return None
        elif text[index] == "{":
            start = index = index + 1
            while index < len(text) and text[index] != "}":
                index = (
                    string_literal_end(text, index) if text[index] == '"' else index + 1
                )
            if index >= len(text):
                return start
            index += 1
        else:
            index += 1
    return None


def missing_end(source: str) -> tuple[str, str] | None:
    """The text that closes the innermost open block, and its indentation.

    A lambda's block is followed by the brackets of the call it is written in.
    """
    stack = _open_at_end(source, _words(source))
    if not stack or stack[-1].kind in _CLOSERS:
        return None
    block = stack.pop()
    text = f"end {block.kind}"
    while stack and stack[-1].kind in _CLOSERS:
        text += _CLOSERS[stack.pop().kind]
    line_start = source.rfind("\n", 0, block.start) + 1
    line = source[line_start:]
    return text, line[: len(line) - len(line.lstrip(" \t"))]


def function_signature(
    name: str, source: str, line: int | None = None
) -> tuple[str, list[str]] | None:
    """The label and parameters of function ``name``, as its header is written.

    ``line`` is the 1-based line of the header when it is known; otherwise the
    first function with the name is taken.
    """
    words = _words(source)
    found: tuple[str, list[str]] | None = None
    for index, word in enumerate(words):
        if (
            word.text != "func"
            or [w.text for w in words[index + 1 : index + 2]] != [name]
            or (index and words[index - 1].text == "end")
        ):
            continue
        signature = _read_signature(source, words, index + 1)
        if signature is None:
            continue
        if line is None or source.count("\n", 0, word.start) + 1 == line:
            return signature
        found = found or signature
    return found


def _read_signature(
    source: str, words: list[_Word], index: int
) -> tuple[str, list[str]] | None:
    """Read ``name[T](params) -> Type with effects`` from ``words[index]``."""
    label = words[index].text
    index += 1
    if _text_at(words, index) == "[":
        after = _after_brackets(words, index)
        label += _written(source, words[index:after])
        index = after
    if _text_at(words, index) != "(":
        return None
    after = _after_brackets(words, index)
    if words[after - 1].text != ")":
        return None  # the header is still being typed
    params: list[str] = []
    start = position = index + 1
    while position < after:
        if position == after - 1 or words[position].text == ",":
            if start < position:
                params.append(_written(source, words[start:position]))
            start = position + 1
        elif words[position].text in _CLOSERS:
            position = _after_brackets(words, position)
            continue
        position += 1
    label += f"({', '.join(params)})"

    result = "Unit"
    if _text_at(words, after) == "->":
        end = _after_type(words, after + 1)
        result = _written(source, words[after + 1 : end]) or result
        after = end
    label += f" -> {result}"
    if _text_at(words, after) == "with":
        effects = []
        while _text_at(words, after) in ("with", ","):
            effects.append(_text_at(words, after + 1))
            after += 2
        label += f" with {', '.join(effects)}"
    return label, params


def _text_at(words: list[_Word], index: int) -> str:
    return words[index].text if index < len(words) else ""


def _after_brackets(words: list[_Word], index: int) -> int:
    """The index past the bracket that closes the one at ``index``."""
    depth = 0
    while index < len(words):
        if words[index].text in _CLOSERS:
            depth += 1
        elif words[index].text in _OPENERS:
            depth -= 1
        index += 1
        if depth == 0:
            break
    return index


def _after_type(words: list[_Word], index: int) -> int:
    """The index past the type annotation at ``index``."""
    if _text_at(words, index) == "(":
        index = _after_brackets(words, index)
        # `(A, B)` is a tuple, `(A, B) -> C` a function.
        return (
            _after_type(words, index + 1) if _text_at(words, index) == "->" else index
        )
    if not _text_at(words, index).isidentifier():
        return index
    index += 1
    return _after_brackets(words, index) if _text_at(words, index) == "[" else index


def _written(source: str, words: list[_Word]) -> str:
    """``words`` as the source writes them, on one line and without comments."""
    text = ""
    for index, word in enumerate(words):
        if index:
            gap = source[words[index - 1].end : word.start]
            if gap.strip(" \t"):
                inside_brackets = text[-1] in _CLOSERS or word.text in _OPENERS
                gap = "" if inside_brackets else " "
            text += gap
        text += word.text
    return text
