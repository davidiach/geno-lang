"use strict";

// Capture global builtins before module namespaces can shadow them.
const _GENO_STRING = globalThis.String;
const _GENO_NUMBER = globalThis.Number;
const _GENO_MATH = globalThis.Math;
const _GENO_DATE = globalThis.Date;
const _GENO_JSON = globalThis.JSON;
const _GENO_MAP = globalThis.Map;
const _GENO_SET = globalThis.Set;

// =============================================================================
// Safety Limits
// =============================================================================

const _MAX_COLLECTION_SIZE = (
    _GENO_NUMBER.isInteger(globalThis.__GENO_MAX_COLLECTION_SIZE)
    && globalThis.__GENO_MAX_COLLECTION_SIZE >= 0
) ? globalThis.__GENO_MAX_COLLECTION_SIZE : 10_000_000;
const _MAX_INTEGER_BITS = (
    _GENO_NUMBER.isInteger(globalThis.__GENO_MAX_INTEGER_BITS)
    && globalThis.__GENO_MAX_INTEGER_BITS > 0
) ? globalThis.__GENO_MAX_INTEGER_BITS : 33219;
const _MAX_SAFE_JS_INT = _GENO_NUMBER.MAX_SAFE_INTEGER;
const _MIN_SAFE_JS_INT = _GENO_NUMBER.MIN_SAFE_INTEGER;
// Every safe integer meets the integer limit, so arithmetic on safe integers
// with a safe result is exact as written and needs no BigInt or check.
const _SAFE_JS_INTS_FIT = _MAX_INTEGER_BITS > 53;
const _MAX_SAFE_JS_BIGINT = BigInt(_MAX_SAFE_JS_INT);
const _MIN_SAFE_JS_BIGINT = BigInt(_MIN_SAFE_JS_INT);

function _requireInt(funcName, value, argName) {
    if (!_GENO_NUMBER.isInteger(value)) {
        throw new Error(`${funcName} ${argName} must be an integer`);
    }
}

function _requireString(funcName, value, argName = null) {
    if (typeof value !== "string") {
        if (argName !== null) {
            throw new Error(`${funcName} ${argName} must be a string, got ${typeof value}`);
        }
        throw new Error(`${funcName} expects string, got ${typeof value}`);
    }
}

function _stringCodePoints(text) {
    return Array.from(text);
}

// A String counts and indexes code points, a JavaScript string code units. They
// are the same unless the text holds a surrogate pair, so a long text is
// searched for one once, and the texts used last are remembered: their size in
// code points and, for a text with pairs, `marks`: where every
// _GENO_TEXT_BLOCK-th code point starts, as far as one was needed.
const _GENO_SURROGATE_PAIR = /[\ud800-\udbff][\udc00-\udfff]/;
const _GENO_TEXT_BLOCK = 64;
const _GENO_MEASURED_TEXTS = 4;
const _GENO_MEASURED = [];
let _geno_measured_uses = 0;

function _isSurrogatePairAt(text, offset) {
    return (text.charCodeAt(offset) & 0xfc00) === 0xd800
        && (text.charCodeAt(offset + 1) & 0xfc00) === 0xdc00;
}

// The code unit `count` code points after code unit `offset`.
function _skipCodePoints(text, offset, count) {
    for (; count > 0; count -= 1) offset += _isSurrogatePairAt(text, offset) ? 2 : 1;
    return offset;
}

// The number of code points that start before code unit `end`.
function _countCodePoints(text, end) {
    let size = 0;
    for (let offset = 0; offset < end; size += 1) {
        offset += _isSurrogatePairAt(text, offset) ? 2 : 1;
    }
    return size;
}

// What is remembered of `text`, or null.
function _rememberedText(text) {
    for (const entry of _GENO_MEASURED) {
        if (entry.text === text) {
            entry.used = _geno_measured_uses += 1;
            return entry;
        }
    }
    return null;
}

// Remember `text` in the place of the text used least recently.
function _rememberText(text, size) {
    const entry = { text, size, marks: [0], used: _geno_measured_uses += 1 };
    let place = _GENO_MEASURED.length;
    if (place === _GENO_MEASURED_TEXTS) {
        place = 0;
        for (let i = 1; i < _GENO_MEASURED_TEXTS; i++) {
            if (_GENO_MEASURED[i].used < _GENO_MEASURED[place].used) place = i;
        }
    }
    _GENO_MEASURED[place] = entry;
    return entry;
}

function _stringLength(text) {
    const entry = text.length > _GENO_TEXT_BLOCK ? _rememberedText(text) : null;
    if (entry !== null) return entry.size;
    const size = _GENO_SURROGATE_PAIR.test(text) ? _countCodePoints(text, text.length) : text.length;
    if (text.length > _GENO_TEXT_BLOCK) _rememberText(text, size);
    return size;
}

// The code unit at which code point `index` starts, for 0 <= index <= length.
function _stringOffset(text, index) {
    if (_stringLength(text) === text.length) return index;
    if (text.length <= _GENO_TEXT_BLOCK) return _skipCodePoints(text, 0, index);
    const marks = _rememberedText(text).marks;
    const block = _GENO_MATH.floor(index / _GENO_TEXT_BLOCK);
    while (marks.length <= block) {
        marks.push(_skipCodePoints(text, marks[marks.length - 1], _GENO_TEXT_BLOCK));
    }
    return _skipCodePoints(text, marks[block], index % _GENO_TEXT_BLOCK);
}

// The code points from `start` up to `stop`, each between 0 and the length.
function _stringSlice(text, start, stop) {
    if (start >= stop) return "";
    const part = text.slice(_stringOffset(text, start), _stringOffset(text, stop));
    if (part.length > _GENO_TEXT_BLOCK && part !== text) _rememberText(part, stop - start);
    return part;
}

// The length of `text` if it is short or remembered, else -1.
function _knownStringLength(text) {
    if (text.length <= _GENO_TEXT_BLOCK) return _stringLength(text);
    const entry = _rememberedText(text);
    return entry === null ? -1 : entry.size;
}

// `left + right` within the size limit. The length follows from theirs, so a
// text built in a loop is not read again at each step.
function _joinText(left, right) {
    const text = left + right;
    if (text.length > _GENO_TEXT_BLOCK && left !== "" && right !== "") {
        const leftSize = _knownStringLength(left);
        const rightSize = _knownStringLength(right);
        if (leftSize >= 0 && rightSize >= 0) {
            // A high surrogate and a low one become one character.
            const merged = (right.charCodeAt(0) & 0xfc00) === 0xdc00
                && (left.charCodeAt(left.length - 1) & 0xfc00) === 0xd800;
            const size = leftSize + rightSize - (merged ? 1 : 0);
            const entry = merged ? null : _rememberedText(left);
            if (entry === null) {
                _rememberText(text, size);
            } else {
                // The marks of `left` hold for `text` too.
                entry.text = text;
                entry.size = size;
            }
        }
    }
    _checkTextSize(text);
    return text;
}

// A text has at most as many code points as code units.
function _checkTextSize(text, kind = "String") {
    if (text.length > _MAX_COLLECTION_SIZE) _checkCollectionKind(kind, _stringLength(text));
}

function _stringCharAt(text, index) {
    return (index >= 0 && index < _stringLength(text)) ? _stringSlice(text, index, index + 1) : "";
}

function _stringSubstring(text, start, stop, funcName = "substring") {
    if (funcName === "substring") {
        _requireString(funcName, text);
    } else {
        _requireString(funcName, text, "text");
    }
    _requireInt(funcName, start, "start");
    _requireInt(funcName, stop, "stop");
    const size = _stringLength(text);
    // A negative stop counts from the end.
    if (stop < 0) stop += size;
    return _stringSlice(text, _GENO_MATH.max(0, start), _GENO_MATH.min(size, stop));
}

// The code point index of code unit `offset`, or -1 for -1.
function _stringPosition(text, offset) {
    return offset <= 0 || _stringLength(text) === text.length ? offset : _countCodePoints(text, offset);
}

function _stringIndexOf(text, sub) {
    return _stringPosition(text, text.indexOf(sub));
}

function _stringLastIndexOf(text, sub) {
    return _stringPosition(text, text.lastIndexOf(sub));
}

function _stringPad(text, width, fill_char, left) {
    const padCount = _GENO_MATH.max(0, width - _stringLength(text));
    const padding = fill_char.repeat(padCount);
    return left ? padding + text : text + padding;
}

function _isPythonWhitespace(ch) {
    const cp = ch.codePointAt(0);
    return (
        (cp >= 0x0009 && cp <= 0x000d)
        || (cp >= 0x001c && cp <= 0x0020)
        || cp === 0x0085
        || cp === 0x00a0
        || cp === 0x1680
        || (cp >= 0x2000 && cp <= 0x200a)
        || cp === 0x2028
        || cp === 0x2029
        || cp === 0x202f
        || cp === 0x205f
        || cp === 0x3000
    );
}

function _trimPythonWhitespace(text, trimStart, trimEnd) {
    const chars = _stringCodePoints(text);
    let start = 0;
    let end = chars.length;
    if (trimStart) {
        while (start < end && _isPythonWhitespace(chars[start])) start += 1;
    }
    if (trimEnd) {
        while (end > start && _isPythonWhitespace(chars[end - 1])) end -= 1;
    }
    return chars.slice(start, end).join("");
}

// Node may ship Unicode case mappings newer than the Python versions Geno
// supports. Preserve these code points so JS matches Python str.upper/lower.
const _PYTHON_UNCHANGED_UPPER = new _GENO_SET([
    0x019b, 0x0264, 0x1c8a, 0xa7cd, 0xa7db,
    0x10d70, 0x10d71, 0x10d72, 0x10d73, 0x10d74, 0x10d75, 0x10d76,
    0x10d77, 0x10d78, 0x10d79, 0x10d7a, 0x10d7b, 0x10d7c, 0x10d7d,
    0x10d7e, 0x10d7f, 0x10d80, 0x10d81, 0x10d82, 0x10d83, 0x10d84,
    0x10d85,
]);

const _PYTHON_UNCHANGED_LOWER = new _GENO_SET([
    0x1c89, 0xa7cb, 0xa7cc, 0xa7da, 0xa7dc,
    0x10d50, 0x10d51, 0x10d52, 0x10d53, 0x10d54, 0x10d55, 0x10d56,
    0x10d57, 0x10d58, 0x10d59, 0x10d5a, 0x10d5b, 0x10d5c, 0x10d5d,
    0x10d5e, 0x10d5f, 0x10d60, 0x10d61, 0x10d62, 0x10d63, 0x10d64,
    0x10d65,
]);

function _pythonCase(text, upper) {
    const unchanged = upper ? _PYTHON_UNCHANGED_UPPER : _PYTHON_UNCHANGED_LOWER;
    const chars = _stringCodePoints(text);
    let hasOverride = false;
    for (const ch of chars) {
        const cp = ch.codePointAt(0);
        if (unchanged.has(cp)) {
            hasOverride = true;
            break;
        }
    }

    const nativeResult = upper ? text.toUpperCase() : text.toLowerCase();
    if (!hasOverride) return nativeResult;

    const nativeChars = _stringCodePoints(nativeResult);
    let nativeIndex = 0;
    let result = "";
    for (const ch of chars) {
        const cp = ch.codePointAt(0);
        const nativePiece = upper ? ch.toUpperCase() : ch.toLowerCase();
        const nativePieceSize = _stringLength(nativePiece);
        if (unchanged.has(cp)) {
            result += ch;
        } else {
            result += nativeChars.slice(nativeIndex, nativeIndex + nativePieceSize).join("");
        }
        nativeIndex += nativePieceSize;
    }
    return result;
}

function _checkedPythonCase(funcName, text, upper) {
    const result = _pythonCase(text, upper);
    _checkStringResultSize(funcName, _stringLength(result));
    return result;
}

function _checkCollectionSize(result, kindOverride = null) {
    if (typeof result === "string") _checkTextSize(result, kindOverride || "String");
    else if (typeof result === "number") {
        if (_GENO_NUMBER.isInteger(result)) _checkIntegerBits(result);
    } else if (result !== null && typeof result === "object") _checkNestedSizes(result, kindOverride);
    return result;
}

function _checkNestedSizes(result, kindOverride) {
    const stack = [{ value: result, kindOverride }];
    const seen = new _GENO_SET();
    while (stack.length > 0) {
        const item = stack.pop();
        const value = item.value;
        if (typeof value === 'string') {
            _checkTextSize(value, item.kindOverride || "String");
            continue;
        }
        if (value instanceof globalThis.Uint8Array) {
            _checkCollectionKind(item.kindOverride || "Bytes", value.length);
            continue;
        }
        if (typeof value === 'number' && _GENO_NUMBER.isInteger(value)) {
            _checkIntegerBits(value);
            continue;
        }
        if (value === null || typeof value !== 'object') continue;
        if (seen.has(value)) continue;
        seen.add(value);

        if (Array.isArray(value)) {
            _checkCollectionKind(item.kindOverride || "List", value.length);
            for (const element of value) stack.push({ value: element, kindOverride: null });
            continue;
        }
        if (value instanceof _GENO_MAP) {
            _checkCollectionKind(item.kindOverride || "Map", value.size);
            for (const [key, mapValue] of value.entries()) {
                stack.push({ value: key, kindOverride: null });
                stack.push({ value: mapValue, kindOverride: null });
            }
            continue;
        }
        if (value instanceof GenoArray) {
            _checkCollectionKind(item.kindOverride || "Array", value.length);
            for (const element of value._elements) stack.push({ value: element, kindOverride: null });
            continue;
        }
        if (value instanceof GenoVec) {
            _checkCollectionKind(item.kindOverride || "Vec", value.length);
            for (const element of value._elements) stack.push({ value: element, kindOverride: null });
            continue;
        }
        if (value instanceof GenoSet) {
            _checkCollectionKind(item.kindOverride || "Set", value.size);
            for (const element of value._data.values()) stack.push({ value: element, kindOverride: null });
            continue;
        }
        if (value instanceof GenoMutableMap) {
            _checkCollectionKind(item.kindOverride || "MutableMap", value._data.size);
            for (const [key, mapValue] of value._data.entries()) {
                stack.push({ value: key, kindOverride: null });
                stack.push({ value: mapValue, kindOverride: null });
            }
            continue;
        }
        if (isConstructor(value)) {
            for (const key of Object.keys(value)) {
                if (key !== "_tag") stack.push({ value: value[key], kindOverride: null });
            }
        }
    }
}

// Check a value itself, not what it holds: that was checked as it was made, and
// a reference collection as it grew. What a host hands in was not.
function _checkValueSize(value) {
    if (Array.isArray(value)) _checkCollectionKind("List", value.length);
    else if (value instanceof _GENO_MAP) _checkCollectionKind("Map", value.size);
    else if (value === null || typeof value !== 'object' || value instanceof globalThis.Uint8Array) {
        _checkCollectionSize(value);
    }
    return value;
}

function _checkCollectionKind(kind, size) {
    if (size > _MAX_COLLECTION_SIZE) {
        throw new Error(`${kind} size exceeds limit (${size} > ${_MAX_COLLECTION_SIZE})`);
    }
}

// The pairs themselves, unless the limit is below the two values of a pair.
function _checkedPairs(pairs) {
    if (pairs.length > 0) _checkCollectionKind("Tuple", 2);
    return pairs;
}

// Collects the text of values, piece by piece. A shape describes a static type
// as _compile_display_shape writes it: a number alone does not say that it is
// a Float, nor an array that it is a tuple.
class _GenoText {
    constructor() {
        this.text = "";
    }

    append(part) {
        this.text += part;
    }

    finish() {
        return this.text;
    }

    appendQuoted(value) {
        this.append(_reprString(value));
    }

    appendBytes(value) {
        this.append(_formatBytes(value));
    }

    // Write a value that holds no other; false for a container.
    appendLeaf(value, shape, topLevel) {
        // An Async value may have been settled already.
        if (shape === "async") this.append("<async>");
        else if (typeof value === "string") {
            if (topLevel) this.append(value);
            else this.appendQuoted(value);
        } else if (typeof value === "number") {
            this.append(shape === "float" || !_GENO_NUMBER.isFinite(value)
                ? _formatFloat(value) : _GENO_STRING(value));
        } else if (shape === "unit" || value === null || value === undefined) this.append("()");
        else if (typeof value === "function") this.append("<function>");
        else if (typeof value !== "object") this.append(_GENO_STRING(value));
        else if (value instanceof globalThis.Promise) this.append("<async>");
        else if (value instanceof globalThis.Uint8Array) this.appendBytes(value);
        else return false;
        return true;
    }

    // The containers being written wait in a list, so a linked value may nest
    // deeper than the host's stack.
    appendValue(value, shape = null, topLevel = true) {
        if (this.appendLeaf(value, shape, topLevel)) return;
        const active = new _GENO_SET();
        const waiting = [];
        let current = this.openContainer(value, shape, active);
        while (current !== null) {
            let item;
            let itemShape = null;
            if (current.hasEntry) {
                // The value of the map entry whose key was written last.
                current.hasEntry = false;
                this.append(": ");
                item = current.entryValue;
                if (current.shape !== null) itemShape = current.shape[2];
            } else {
                const index = current.index;
                const next = current.entries === null ? null : current.entries.next();
                if (next === null ? index === current.items.length : next.done) {
                    this.append(current.closing);
                    active.delete(current.value);
                    current = waiting.length > 0 ? waiting.pop() : null;
                    continue;
                }
                current.index = index + 1;
                if (index > 0) this.append(", ");
                if (next !== null) {
                    item = next.value[0];
                    current.entryValue = next.value[1];
                    current.hasEntry = true;
                    if (current.shape !== null) itemShape = current.shape[1];
                } else if (current.isRecord) {
                    const field = current.items[index];
                    this.append(field[0]);
                    this.append(": ");
                    item = current.value[field[0]];
                    itemShape = field[1];
                } else {
                    item = current.items[index];
                    if (current.shape !== null) {
                        itemShape = current.isTuple ? current.shape[index] : current.shape;
                    }
                }
            }
            if (this.appendLeaf(item, itemShape, false)) continue;
            const nested = this.openContainer(item, itemShape, active);
            if (nested !== null) {
                waiting.push(current);
                current = nested;
            }
        }
    }

    // Write how a container begins; null when that is all there is to it.
    openContainer(value, shape, active) {
        const kind = shape === null ? null : shape[0];
        let isRecord = false;
        let isTuple = false;
        let items = null;
        let entries = null;
        let opening;
        let closing = "])";
        if (Array.isArray(value)) {
            isTuple = kind === "tuple";
            items = value;
            opening = isTuple ? "(" : "[";
            closing = isTuple ? ")" : "]";
        } else if (value instanceof GenoArray) {
            items = value._elements;
            opening = "Array([";
        } else if (value instanceof GenoVec) {
            items = value._elements;
            opening = "Vec([";
        } else if (value instanceof GenoSet) {
            opening = "Set({";
            closing = "})";
        } else if (value instanceof GenoMutableMap) {
            entries = value._data.entries();
            opening = "MutableMap({";
            closing = "})";
        } else if (value instanceof _GENO_MAP) {
            entries = value.entries();
            opening = "{";
            closing = "}";
        } else if (isConstructor(value)) {
            isRecord = true;
            items = _recordFields(value, shape);
            this.append(value._tag);
            if (items.length === 0) return null;
            opening = "(";
            closing = ")";
        } else {
            this.append(_GENO_STRING(value));
            return null;
        }
        if (active.has(value)) {
            this.append(opening + "..." + closing);
            return null;
        }
        active.add(value);
        this.append(opening);
        if (isTuple && value.length === 1) closing = ",)";
        if (opening === "Set({") items = [...value._data.values()].sort(_compareGenoValues);
        // A map's shape names two: the keys' and the values'.
        const itemShape = isTuple || kind === "sequence" ? shape[1]
            : kind === "map" ? shape : null;
        return {
            value, isRecord, isTuple, items, entries, shape: itemShape, closing,
            index: 0, hasEntry: false, entryValue: undefined,
        };
    }
}

class _GenoFString extends _GenoText {
    append(part) {
        this.text = _joinText(this.text, part);
    }

    appendQuoted(value) {
        this.append('"');
        // Escape one code point at a time instead of allocating an expanded
        // JSON string before checking the available output budget.
        for (const character of value) {
            this.append(_GENO_JSON.stringify(character).slice(1, -1));
        }
        this.append('"');
    }

    appendBytes(value) {
        this.append("Bytes(");
        for (let i = 0; i < value.length; i++) {
            this.append(value[i].toString(16).padStart(2, "0"));
        }
        this.append(")");
    }
}

// A record's [name, shape] fields: from its own shape, or else from its
// constructor, which knows the types its declaration gives.
function _recordFields(value, shape) {
    const tag = value._tag;
    const own = value[_GENO_FORMATTER];
    return (shape && shape[0] === "record" && shape[1][tag])
        || (own && own[1][tag])
        || _GENO_BUILTIN_FIELDS[tag]
        || Object.keys(value).filter((key) => key !== "_tag").map((key) => [key, null]);
}

// The same for the built-in constructors, which carry no shape of their own.
const _GENO_BUILTIN_FIELDS = Object.freeze(Object.assign(Object.create(null), {
    JsonFloat: [["value", "float"]],
    JsonArray: [["items", ["sequence", null]]],
    JsonObject: [["entries", ["sequence", ["tuple", [null, null]]]]],
    HttpRequest: [["method", null], ["path", null], ["query", null], ["headers", ["sequence", ["tuple", [null, null]]]], ["body", null]],
    HttpResponse: [["status", null], ["body", null], ["headers", ["sequence", ["tuple", [null, null]]]]],
}));

function _checkStringResultSize(funcName, size) {
    try {
        _checkCollectionKind("String", size);
    } catch (error) {
        throw new Error(`${funcName}: ${error.message}`);
    }
}

function _splitResultCount(funcName, text, delimiter) {
    if (delimiter === "") throw new Error(`${funcName}: delimiter cannot be empty`);
    let count = 1;
    let index = 0;
    while (true) {
        const next = text.indexOf(delimiter, index);
        if (next === -1) return count;
        count += 1;
        index = next + delimiter.length;
    }
}

function _joinStringsUnderLimit(funcName, parts, separator) {
    const stringParts = parts.map(part => _GENO_STRING(part));
    let size = 0;
    for (const part of stringParts) size += _stringLength(part);
    if (stringParts.length > 1) {
        size += _stringLength(separator) * (stringParts.length - 1);
    }
    _checkStringResultSize(funcName, size);
    return stringParts.join(separator);
}

function _replaceResultSize(text, oldStr, newStr) {
    const textSize = _stringLength(text);
    const newSize = _stringLength(newStr);
    if (oldStr === "") {
        return textSize + (textSize + 1) * newSize;
    }
    let count = 0;
    let index = 0;
    while (true) {
        const next = text.indexOf(oldStr, index);
        if (next === -1) break;
        count += 1;
        index = next + oldStr.length;
    }
    return textSize + count * (newSize - _stringLength(oldStr));
}

function _replacePython(text, oldStr, newStr) {
    if (oldStr === "") {
        const chars = _stringCodePoints(text);
        return chars.length === 0 ? newStr : newStr + chars.join(newStr) + newStr;
    }
    return text.split(oldStr).join(newStr);
}

// Whether `error` is the host's own for running out of stack.
function _isStackOverflow(error) {
    return error instanceof Error && /call stack|too much recursion/.test(error.message);
}

function _safeIntRangeError(context) {
    return new Error(`${context} exceeds JavaScript safe integer range`);
}

function _isFittingInt(value) {
    return _SAFE_JS_INTS_FIT && _GENO_NUMBER.isSafeInteger(value);
}

function _integerBitLength(value) {
    if (value === 0) return 0;
    return _GENO_MATH.floor(_GENO_MATH.log2(_GENO_MATH.abs(value))) + 1;
}

function _checkIntegerBits(value) {
    if (_isFittingInt(value)) return value;
    const bits = _integerBitLength(value);
    if (bits > _MAX_INTEGER_BITS) {
        throw new Error(`Integer exceeds maximum size (${bits} bits)`);
    }
    return value;
}

function _requireSafeJsInt(value, context) {
    if (!_GENO_NUMBER.isSafeInteger(value)) {
        throw _safeIntRangeError(context);
    }
    // An Int has no negative zero: Math.ceil(-0.4) and Math.trunc(-0.5) are
    // -0, which a Float format spec or int_to_float would then show as -0.0.
    return _checkIntegerBits(value === 0 ? 0 : value);
}

// A rounded Float as an Int; Python words the two values no Int can hold.
function _intFromRoundedFloat(value, context) {
    if (_GENO_NUMBER.isNaN(value)) {
        throw new Error("cannot convert float NaN to integer");
    }
    if (!_GENO_NUMBER.isFinite(value)) {
        throw new Error("cannot convert float infinity to integer");
    }
    return _requireSafeJsInt(value, context);
}

function _toSafeJsBigInt(value, context) {
    return BigInt(_requireSafeJsInt(value, context));
}

function _fromSafeJsBigInt(value, context) {
    if (value < _MIN_SAFE_JS_BIGINT || value > _MAX_SAFE_JS_BIGINT) {
        throw _safeIntRangeError(context);
    }
    return _checkIntegerBits(_GENO_NUMBER(value));
}

// =============================================================================
// Constructor Base
// =============================================================================

function isConstructor(val) {
    return val !== null && typeof val === 'object' && '_tag' in val;
}

// =============================================================================
// Built-in Types
// =============================================================================

function Some(value) {
    return Object.freeze({ _tag: 'Some', value });
}

const None_ = Object.freeze({ _tag: 'None' });

function Ok(value) {
    return Object.freeze({ _tag: 'Ok', value });
}

function Err(error) {
    return Object.freeze({ _tag: 'Err', error });
}

// JsonValue constructors
function JsonString(value) { return Object.freeze({ _tag: 'JsonString', value }); }
function JsonInt(value) {
    return Object.freeze({
        _tag: 'JsonInt',
        value: _requireSafeJsInt(value, "JsonInt"),
    });
}
function JsonFloat(value) { return Object.freeze({ _tag: 'JsonFloat', value }); }
function JsonBool(value) { return Object.freeze({ _tag: 'JsonBool', value }); }
function JsonNull() { return Object.freeze({ _tag: 'JsonNull' }); }
function JsonArray(items) { return Object.freeze({ _tag: 'JsonArray', items }); }
function JsonObject(entries) { return Object.freeze({ _tag: 'JsonObject', entries }); }

// HttpRequest constructor
function HttpRequest(method, path, query, headers, body) {
    return Object.freeze({ _tag: 'HttpRequest', method, path, query, headers, body });
}

// HttpResponse constructor
function HttpResponse(status, body, headers) {
    return Object.freeze({ _tag: 'HttpResponse', status, body, headers });
}

// ProcessResult constructor
function ProcessResult(exit_code, stdout, stderr) {
    return Object.freeze({ _tag: 'ProcessResult', exit_code, stdout, stderr });
}

// Filesystem metadata constructors
function FileKindFile() { return Object.freeze({ _tag: 'FileKindFile' }); }
function FileKindDirectory() { return Object.freeze({ _tag: 'FileKindDirectory' }); }
function FileKindSymlink() { return Object.freeze({ _tag: 'FileKindSymlink' }); }
function FileKindOther() { return Object.freeze({ _tag: 'FileKindOther' }); }
function FileMetadata(kind, size, modified_ms) {
    return Object.freeze({ _tag: 'FileMetadata', kind, size, modified_ms });
}

// =============================================================================
// Mutable Array
// =============================================================================

class GenoArray {
    constructor(elements) {
        this._elements = elements;
    }
    get length() {
        return this._elements.length;
    }
    // A snapshot, like the interpreter and compiled Python: a write the loop
    // body makes to a later slot must not show up in the same loop (#241).
    [Symbol.iterator]() { return this._elements.slice()[Symbol.iterator](); }
}

function array_new(size, def_val) {
    if (!_GENO_NUMBER.isInteger(size)) throw new Error("array_new size must be an integer");
    if (size < 0) throw new Error("array_new size must be non-negative, got " + size);
    if (size > _MAX_COLLECTION_SIZE) {
        throw new Error(`Array size exceeds limit (${size} > ${_MAX_COLLECTION_SIZE})`);
    }
    return new GenoArray(Array.from({length: size}, () => _deepCopy(def_val)));
}

function array_from_list(lst) {
    if (!Array.isArray(lst)) throw new Error("array_from_list expects list");
    if (lst.length > _MAX_COLLECTION_SIZE) {
        throw new Error(`Array size exceeds limit (${lst.length} > ${_MAX_COLLECTION_SIZE})`);
    }
    return new GenoArray(lst.map(_deepCopy));
}

function array_get(arr, index) {
    if (!(arr instanceof GenoArray)) throw new Error("array_get expects array");
    if (!_GENO_NUMBER.isInteger(index)) throw new Error("array_get index must be an integer");
    if (index < 0 || index >= arr.length) throw new Error("array_get index " + index + " out of bounds (length " + arr.length + ")");
    return arr._elements[index];
}

function array_set(arr, index, value) {
    if (!(arr instanceof GenoArray)) throw new Error("array_set expects array");
    if (!_GENO_NUMBER.isInteger(index)) throw new Error("array_set index must be an integer");
    if (index < 0 || index >= arr.length) throw new Error("array_set index " + index + " out of bounds (length " + arr.length + ")");
    arr._elements[index] = _deepCopy(value);
    return null;
}

function array_length(arr) {
    if (!(arr instanceof GenoArray)) throw new Error("array_length expects array");
    return _requireSafeJsInt(arr.length, "array_length result");
}

function array_to_list(arr) {
    if (!(arr instanceof GenoArray)) throw new Error("array_to_list expects array");
    return [...arr._elements];
}

// =============================================================================
// Value Equality (Structural)
// =============================================================================

// Whether `value` contains a nan, so that it does not even equal itself.
function _holdsNan(value) {
    const pending = [value];
    const seen = new _GENO_SET();
    while (pending.length > 0) {
        const item = pending.pop();
        if (typeof item === 'number') {
            if (_GENO_NUMBER.isNaN(item)) return true;
            continue;
        }
        if (item === null || typeof item !== 'object' || seen.has(item)) continue;
        if (item instanceof globalThis.Uint8Array) continue;
        seen.add(item);
        let children;
        if (Array.isArray(item)) children = item;
        else if (item instanceof GenoArray || item instanceof GenoVec) children = item._elements;
        else if (item instanceof GenoSet) children = item._data.values();
        else if (item instanceof _GENO_MAP || item instanceof GenoMutableMap) {
            children = [];
            for (const [k, v] of item instanceof _GENO_MAP ? item : item._data) children.push(k, v);
        } else children = Object.values(item);
        for (const child of children) pending.push(child);
    }
    return false;
}

// `nanFree` tells that the static type has no Float, so that one shared part is
// equal without a look inside.
function _valuesEqual(a, b, nanFree = false) {
    if (a === b || a === null || b === null || typeof a !== 'object' || typeof b !== 'object') {
        return _leavesEqual(a, b, nanFree);
    }
    // The pairs of containers still to compare, so a linked value may nest
    // deeper than the host's stack.
    const walk = { nanFree, pairs: [a, b], met: null };
    while (walk.pairs.length > 0) {
        const right = walk.pairs.pop();
        const left = walk.pairs.pop();
        if (!_containersEqual(left, right, walk)) return false;
    }
    return true;
}

// Whether `a` equals `b`, where they are one value or one holds no other.
function _leavesEqual(a, b, nanFree) {
    if (a === b) return nanFree || a === null || typeof a !== 'object' || a === None_ || !_holdsNan(a);
    // Unit is `null`, but a function that ends without a `return` yields
    // `undefined`: both are the one Unit value.
    return (a === null || a === undefined) && (b === null || b === undefined);
}

// Compare two parts of containers, leaving those that hold others for later.
function _partsEqual(a, b, walk) {
    if (a === b || a === null || b === null || typeof a !== 'object' || typeof b !== 'object') {
        return _leavesEqual(a, b, walk.nanFree);
    }
    walk.pairs.push(a, b);
    return true;
}

function _containersEqual(a, b, walk) {
    if (isConstructor(a) && isConstructor(b)) {
        if (a._tag !== b._tag) return false;
        const keys = Object.keys(a);
        if (keys.length !== Object.keys(b).length) return false;
        for (const key of keys) {
            if (!_partsEqual(a[key], b[key], walk)) return false;
        }
        return true;
    }
    if (Array.isArray(a) && Array.isArray(b)) return _itemsEqual(a, b, walk);
    if (a instanceof _GENO_MAP && b instanceof _GENO_MAP) return _entriesEqual(a, b, walk);
    if (a instanceof globalThis.Uint8Array && b instanceof globalThis.Uint8Array) {
        if (a.length !== b.length) return false;
        for (let i = 0; i < a.length; i++) {
            if (a[i] !== b[i]) return false;
        }
        return true;
    }
    // A pair of reference collections that is met again is a cycle, equal as
    // far as it goes.
    const met = walk.met === null ? undefined : walk.met.get(a);
    if (met !== undefined && met.includes(b)) return true;
    const before = walk.pairs.length;
    if (!_collectionsEqual(a, b, walk)) return false;
    if (walk.pairs.length > before) {
        if (walk.met === null) walk.met = new _GENO_MAP();
        if (met === undefined) walk.met.set(a, [b]);
        else met.push(b);
    }
    return true;
}

// _containersEqual for the reference collections.
function _collectionsEqual(a, b, walk) {
    if ((a instanceof GenoArray && b instanceof GenoArray) || (a instanceof GenoVec && b instanceof GenoVec)) {
        return _itemsEqual(a._elements, b._elements, walk);
    }
    if (a instanceof GenoMutableMap && b instanceof GenoMutableMap) {
        return _entriesEqual(a._data, b._data, walk);
    }
    if (a instanceof GenoSet && b instanceof GenoSet) {
        if (a._data.size !== b._data.size) return false;
        for (const left of a._data.values()) {
            let matched = false;
            for (const right of b._data.values()) {
                if (_valuesEqual(left, right, walk.nanFree)) {
                    matched = true;
                    break;
                }
            }
            if (!matched) return false;
        }
        return true;
    }
    return false;
}

function _itemsEqual(a, b, walk) {
    if (a.length !== b.length) return false;
    for (let i = 0; i < a.length; i++) {
        if (!_partsEqual(a[i], b[i], walk)) return false;
    }
    return true;
}

function _entriesEqual(a, b, walk) {
    if (a.size !== b.size) return false;
    for (const [k, v] of a) {
        const other = _mapGetValue(b, k);
        if (other === _MAP_MISSING || (!walk.nanFree && _holdsNan(k)) || !_partsEqual(v, other, walk)) return false;
    }
    return true;
}

const _MAP_MISSING = {};

// The property of a Map that holds the index of its tuple, record and
// constructor keys: from the text that decides their equality to the stored
// key. The helpers below keep it up to date; its `size` shows a missed write.
const _GENO_KEY_INDEX = Symbol("geno.keyIndex");
// A smaller Map is scanned: that costs no more than writing the key's text.
const _GENO_KEY_INDEX_SIZE = 8;

// The text that decides whether `key` equals a stored key, or null: a number,
// string or boolean needs none, and a key that holds a nan, a function or a
// mutable collection has none, so it is compared with each stored key.
function _mapKeyText(m, key) {
    if (key === null || typeof key !== "object") return null;
    if (m.size < _GENO_KEY_INDEX_SIZE && m[_GENO_KEY_INDEX] === undefined) return null;
    const opaque = { found: false };
    try {
        const text = _setKey(key, opaque);
        return opaque.found ? null : text;
    } catch (_error) {
        return null;  // JSON cannot write it.
    }
}

function _mapKeyIndex(m) {
    let index = m[_GENO_KEY_INDEX];
    if (index === undefined || index.size !== m.size) {
        index = { texts: new _GENO_MAP(), opaque: [], size: m.size };
        m[_GENO_KEY_INDEX] = index;
        for (const key of m.keys()) _mapIndexKey(index, key, _mapKeyText(m, key));
    }
    return index;
}

function _mapIndexKey(index, key, text) {
    if (text !== null) index.texts.set(text, key);
    else if (key !== null && typeof key === "object") index.opaque.push(key);
}

function _mapFindKey(m, key, text = _mapKeyText(m, key)) {
    if (m.has(key)) return key;
    if (key === null || key === undefined) {
        // The two spellings of Unit (see _valuesEqual).
        const other = key === null ? undefined : null;
        return m.has(other) ? other : _MAP_MISSING;
    }
    // Map.has settles numbers, strings, booleans and functions.
    if (typeof key !== "object") return _MAP_MISSING;
    let candidates = m.keys();
    if (text !== null) {
        const index = _mapKeyIndex(m);
        const existingKey = index.texts.get(text);
        if (existingKey !== undefined) return existingKey;
        candidates = index.opaque;
    }
    for (const existingKey of candidates) {
        if (_valuesEqual(existingKey, key)) return existingKey;
    }
    return _MAP_MISSING;
}

function _mapGetValue(m, key) {
    const existingKey = _mapFindKey(m, key);
    return existingKey === _MAP_MISSING ? _MAP_MISSING : m.get(existingKey);
}

// Store `value` under `key`. `kind` names the collection for its size limit.
function _mapSet(m, key, value, kind = null) {
    const text = _mapKeyText(m, key);
    const existingKey = _mapFindKey(m, key, text);
    if (existingKey !== _MAP_MISSING) {
        // Preserve insertion order and the canonical stored key on updates.
        m.set(existingKey, value);
        return m;
    }
    if (kind !== null) _checkCollectionKind(kind, m.size + 1);
    m.set(key, value);
    const index = m[_GENO_KEY_INDEX];
    if (index !== undefined) {
        _mapIndexKey(index, key, text);
        index.size += 1;
    }
    return m;
}

function _mapDelete(m, key) {
    const text = _mapKeyText(m, key);
    const existingKey = _mapFindKey(m, key, text);
    if (existingKey === _MAP_MISSING) return;
    m.delete(existingKey);
    const index = m[_GENO_KEY_INDEX];
    if (index === undefined) return;
    if (text !== null && index.texts.get(text) === existingKey) {
        index.texts.delete(text);
        index.size -= 1;
    } else {
        m[_GENO_KEY_INDEX] = undefined;
    }
}

function _mapClone(m) {
    const result = new _GENO_MAP(m);
    const index = m[_GENO_KEY_INDEX];
    if (index !== undefined && index.size === m.size) {
        result[_GENO_KEY_INDEX] = {
            texts: new _GENO_MAP(index.texts),
            opaque: index.opaque.slice(),
            size: index.size,
        };
    }
    return result;
}

// Code point order. Code units order alike, except that a surrogate pair stands
// for a character after every single one.
function _comparePythonStrings(left, right) {
    if (left === right) return 0;
    const len = _GENO_MATH.min(left.length, right.length);
    let i = 0;
    while (i < len && left.charCodeAt(i) === right.charCodeAt(i)) i += 1;
    if (i === len) return left.length - right.length;
    // The texts may differ in the second half of a pair.
    if (i > 0 && (_isSurrogatePairAt(left, i - 1) || _isSurrogatePairAt(right, i - 1))) i -= 1;
    return left.codePointAt(i) - right.codePointAt(i);
}

// Ends the items of a container in a sort key: below every kind, so that a
// container sorts before a longer one that starts with the same items.
const _GENO_KEY_END = -1;

// A key that orders values by kind and then by content. It is flat: what a
// container holds follows it, up to _GENO_KEY_END, so comparing two keys does
// not recurse in the host.
function _genoSortKey(value) {
    const sortKey = [];
    if (_leafSortKey(value, sortKey)) return sortKey;
    const active = new _GENO_SET();
    // What is still to be added to the key, the next part last: a value with
    // the key to add it to, or a function that ends a container.
    const pending = [[value, sortKey]];
    while (pending.length > 0) {
        const next = pending.pop();
        if (typeof next === 'function') {
            next();
            continue;
        }
        const [item, key] = next;
        if (_leafSortKey(item, key)) continue;
        if (active.has(item)) {
            key.push(98, "cycle");
            continue;
        }
        active.add(item);
        let parts;
        let sorted = null;
        if (Array.isArray(item)) {
            key.push(5);
            parts = item;
        } else if (isConstructor(item)) {
            key.push(6, item._tag);
            parts = [];
            for (const name of Object.keys(item)) if (name !== '_tag') parts.push(item[name]);
        } else if (item instanceof GenoArray || item instanceof GenoVec) {
            key.push(item instanceof GenoArray ? 8 : 12);
            parts = item._elements;
        } else {
            // Each entry of a map or set sorts by a key of its own first.
            let entries;
            if (item instanceof GenoSet) {
                key.push(11);
                entries = [...item._data.values()].map((element) => [element]);
            } else {
                key.push(item instanceof GenoMutableMap ? 9 : 10);
                entries = [...(item instanceof GenoMutableMap ? item._data : item)];
            }
            if (entries.length > 1) sorted = entries.map((entry) => entry.map((part) => [part, []]));
            parts = sorted === null ? entries.flat(1) : [];
        }
        pending.push(() => {
            if (sorted !== null) {
                sorted.sort((left, right) => _compareGenoSortKeys(left[0][1], right[0][1]));
                for (const entry of sorted) {
                    for (const [_part, partKey] of entry) for (const element of partKey) key.push(element);
                }
            }
            key.push(_GENO_KEY_END);
            active.delete(item);
        });
        if (sorted !== null) {
            for (const entry of sorted) pending.push(...entry);
        } else {
            for (let index = parts.length - 1; index >= 0; index -= 1) pending.push([parts[index], key]);
        }
    }
    return sortKey;
}

// Add the key of a value that holds no other; false for a container.
function _leafSortKey(value, key) {
    if (value === null || value === undefined) key.push(0);
    else if (typeof value === 'boolean') key.push(1, value);
    else if (typeof value === 'number') {
        // nan sorts after every other number: nothing compares less or greater.
        if (_GENO_NUMBER.isNaN(value)) key.push(3);
        else key.push(2, value);
    } else if (typeof value === 'string') key.push(4, value);
    else if (value instanceof globalThis.Uint8Array) key.push(13, value);
    else if (
        Array.isArray(value)
        || isConstructor(value)
        || value instanceof GenoArray
        || value instanceof GenoMutableMap
        || value instanceof _GENO_MAP
        || value instanceof GenoSet
        || value instanceof GenoVec
    ) return false;
    else key.push(99, typeof value, _GENO_STRING(value));
    return true;
}

function _compareGenoSortKeys(left, right) {
    if (Array.isArray(left) && Array.isArray(right)) {
        const len = _GENO_MATH.min(left.length, right.length);
        for (let i = 0; i < len; i += 1) {
            const cmp = _compareGenoSortKeys(left[i], right[i]);
            if (cmp !== 0) return cmp;
        }
        return left.length - right.length;
    }
    if (typeof left === 'number' && typeof right === 'number') {
        return left < right ? -1 : left > right ? 1 : 0;
    }
    if (typeof left === 'boolean' && typeof right === 'boolean') {
        return left === right ? 0 : left ? 1 : -1;
    }
    if (typeof left === 'string' && typeof right === 'string') {
        return _comparePythonStrings(left, right);
    }
    if (left instanceof globalThis.Uint8Array && right instanceof globalThis.Uint8Array) {
        const len = _GENO_MATH.min(left.length, right.length);
        for (let i = 0; i < len; i += 1) {
            if (left[i] < right[i]) return -1;
            if (left[i] > right[i]) return 1;
        }
        return left.length - right.length;
    }
    const leftText = _GENO_STRING(left);
    const rightText = _GENO_STRING(right);
    return leftText < rightText ? -1 : leftText > rightText ? 1 : 0;
}

function _compareGenoValues(left, right) {
    return _compareGenoSortKeys(_genoSortKey(left), _genoSortKey(right));
}

function _compareOrderedValues(left, right) {
    if (typeof left === 'number' && typeof right === 'number') {
        // An unordered result must remain false for every relational operator.
        // Sorting uses its separate total-order comparator above.
        if (_GENO_NUMBER.isNaN(left) || _GENO_NUMBER.isNaN(right)) return _GENO_NUMBER.NaN;
        return left < right ? -1 : left > right ? 1 : 0;
    }
    if (typeof left === 'string' && typeof right === 'string') {
        return _comparePythonStrings(left, right);
    }
    if (left instanceof globalThis.Uint8Array && right instanceof globalThis.Uint8Array) {
        const len = _GENO_MATH.min(left.length, right.length);
        for (let i = 0; i < len; i += 1) {
            if (left[i] < right[i]) return -1;
            if (left[i] > right[i]) return 1;
        }
        return left.length - right.length;
    }
    if (typeof left === 'boolean' && typeof right === 'boolean') {
        return left === right ? 0 : left ? 1 : -1;
    }
    if (Array.isArray(left) && Array.isArray(right)) {
        const len = _GENO_MATH.min(left.length, right.length);
        for (let i = 0; i < len; i += 1) {
            const cmp = _compareOrderedValues(left[i], right[i]);
            if (cmp !== 0) return cmp;
        }
        return left.length - right.length;
    }
    throw new Error("Ordered comparison is not supported for these values");
}

// =============================================================================
// Value Formatting
// =============================================================================

// Where a constructor's value keeps the display shape of its type: its fields
// with a Float or a tuple print as what they are (#141).
const _GENO_FORMATTER = Symbol("geno.formatter");

function _withGenoFormatter(value, shape) {
    Object.defineProperty(value, _GENO_FORMATTER, {
        value: shape,
        enumerable: false,
    });
    return value;
}

function _formatBytes(value) {
    let hex = "";
    for (let i = 0; i < value.length; i++) {
        hex += value[i].toString(16).padStart(2, "0");
    }
    return "Bytes(" + hex + ")";
}

// The text `print` shows for `value`, of the static type `shape`.
function _formatValue(value, shape = null, topLevel = false) {
    if (topLevel && typeof value === "string") return value;
    const writer = new _GenoText();
    writer.appendValue(value, shape, topLevel);
    return writer.finish();
}

// Reject text that has no UTF-8 encoding: the host would write U+FFFD for it.
function _requireUtf8Text(funcName, text) {
    const lone = /[\ud800-\udfff]/u.exec(text);
    if (lone !== null) {
        throw new Error(
            funcName + ": text contains the unpaired surrogate U+" +
            lone[0].charCodeAt(0).toString(16).toUpperCase() +
            ", which UTF-8 cannot encode"
        );
    }
}

function _reprString(value) {
    return _GENO_JSON.stringify(value);
}

function _formatFloat(value) {
    if (_GENO_NUMBER.isNaN(value)) return "nan";
    if (!_GENO_NUMBER.isFinite(value)) return value < 0 ? "-inf" : "inf";
    if (Object.is(value, -0)) return "-0.0";
    const absValue = _GENO_MATH.abs(value);
    let rendered = (absValue >= 1e16 || (absValue > 0 && absValue < 1e-4))
        ? value.toExponential()
        : _GENO_STRING(value);
    rendered = rendered.replace(/e([+-])(\d)$/, (_match, sign, digit) => `e${sign}0${digit}`);
    if (rendered.includes("e")) return rendered;
    return _GENO_NUMBER.isInteger(value) ? (rendered + ".0") : rendered;
}

// =============================================================================
// Deep Copy
// =============================================================================

function _deepCopy(val) {
    if (val === null || typeof val !== 'object') return val;
    // Containers are made empty and filled from a list of those still to fill,
    // so a linked value may nest deeper than the host's stack.
    const unfilled = [];
    const result = _copyShell(val, unfilled);
    while (unfilled.length > 0) {
        const copy = unfilled.pop();
        const source = unfilled.pop();
        if (Array.isArray(source)) {
            for (let i = 0; i < copy.length; i++) {
                const item = copy[i];
                if (item !== null && typeof item === 'object') copy[i] = _copyShell(item, unfilled);
            }
        } else if (source instanceof _GENO_MAP) {
            for (const [k, v] of source) copy.set(_deepCopy(k), _copyShell(v, unfilled));
        } else {
            for (const key of Object.keys(source)) {
                const item = source[key];
                copy[key] = item === null || typeof item !== 'object' ? item : _copyShell(item, unfilled);
            }
            // The formatter is a non-enumerable symbol, so Object.keys skips it;
            // without it a copied Float field prints as an Int (#141).
            const formatter = source[_GENO_FORMATTER];
            if (formatter !== undefined) _withGenoFormatter(copy, formatter);
            if (Object.isFrozen(source)) Object.freeze(copy);
        }
    }
    return result;
}

// The copy of `val`, listed in `unfilled` while what it holds is missing. A
// reference collection, a scalar and a function are their own copy.
function _copyShell(val, unfilled) {
    if (val === null || typeof val !== 'object') return val;
    let copy;
    if (Array.isArray(val)) copy = val.slice();
    else if (val instanceof _GENO_MAP) copy = new _GENO_MAP();
    else if (!(val instanceof GenoArray) && '_tag' in val) copy = {};
    else return val;
    unfilled.push(val, copy);
    return copy;
}

// Copy one level of a value-type container that is about to be written.
function _genoUnsharedPart(val) {
    if (val === null || typeof val !== 'object') return val;
    if (Array.isArray(val)) return val.slice();
    if (val instanceof _GENO_MAP) return new _GENO_MAP(val);
    // A frozen record cannot be written, so it needs no copy of its own.
    if (val instanceof GenoArray || !('_tag' in val) || Object.isFrozen(val)) return val;
    const copy = {};
    for (const key of Object.keys(val)) copy[key] = val[key];
    const formatter = val[_GENO_FORMATTER];
    if (formatter !== undefined) _withGenoFormatter(copy, formatter);
    return copy;
}

// Read a field on the way to a field write, replacing it with its own copy
// first. Whatever was handed the stored value before the write (an argument,
// a loop variable) keeps the value it was given, as on the interpreter and
// compiled Python (#242).
function _genoOwnField(parent, fieldName) {
    const child = get_field(parent, fieldName);
    const unshared = _genoUnsharedPart(child);
    if (unshared !== child) parent[fieldName] = unshared;
    return unshared;
}

// Index on the way to a field write, replacing the element with its own copy.
function _genoOwnIndex(container, index) {
    const child = _safe_index(container, index);
    if (
        !Array.isArray(container) &&
        !(container instanceof GenoArray) &&
        !(container instanceof _GENO_MAP)
    ) {
        return child;
    }
    const unshared = _genoUnsharedPart(child);
    if (unshared !== child) {
        // The read accepted a negative index; store at the place it named,
        // since an assignment by index rejects one on an Array.
        _safe_index_set(
            container,
            index < 0 && !(container instanceof _GENO_MAP) ? index + container.length : index,
            unshared,
        );
    }
    return unshared;
}

// =============================================================================
// Field Access
// =============================================================================

function get_field(value, fieldName) {
    if (
        value !== null &&
        typeof value === 'object' &&
        Object.prototype.hasOwnProperty.call(value, fieldName)
    ) {
        return value[fieldName];
    }
    throw new Error("'" + ((value && value._tag) || typeof value) + "' has no field '" + fieldName + "'");
}

// =============================================================================
// Safe Operations
// =============================================================================

function _divZero() { throw new Error("Division by zero"); }

function _safe_div(a, b) {
    if (b === 0) throw new Error("Division by zero");
    if (_isFittingInt(a) && _isFittingInt(b)) return (a - a % b) / b + 0;
    if (_GENO_NUMBER.isInteger(a) && _GENO_NUMBER.isInteger(b)) {
        const quotient = _toSafeJsBigInt(a, "Integer division operand")
            / _toSafeJsBigInt(b, "Integer division operand");
        return _fromSafeJsBigInt(quotient, "Integer division result");
    }
    return a / b;
}

function _safe_mod(a, b) {
    if (b === 0) throw new Error("Division by zero");
    if (_isFittingInt(a) && _isFittingInt(b)) return a % b + 0;
    if (_GENO_NUMBER.isInteger(a) && _GENO_NUMBER.isInteger(b)) {
        const remainder = _toSafeJsBigInt(a, "Modulo operand")
            % _toSafeJsBigInt(b, "Modulo operand");
        return _fromSafeJsBigInt(remainder, "Modulo result");
    }
    return a % b;
}

function _float_div(a, b) {
    if (b === 0) throw new Error("Division by zero");
    return a / b;
}

function _float_add(a, b) { return a + b; }
function _float_sub(a, b) { return a - b; }
function _float_mul(a, b) { return a * b; }

function _float_power(a, b) {
    if (!_GENO_NUMBER.isFinite(a) || !_GENO_NUMBER.isFinite(b)) {
        // IEEE pow, which JavaScript's ** follows except for a base of 1.
        return a === 1 || (a === -1 && !_GENO_NUMBER.isNaN(b)) ? 1 : a ** b;
    }
    if (b < 0 && a === 0) _divZero();
    if (b === 0 || a === 1) return 1;
    if (a === 0) return b % 2 === 1 ? a : 0;
    if (a > 0) return _checkPowerNumberResult(_positivePower(a, b));
    if (!_GENO_NUMBER.isInteger(b)) return _checkPowerNumberResult(NaN);
    const size = _positivePower(-a, b);
    return _checkPowerNumberResult(b % 2 === 0 ? size : -size);
}

// Engines differ in the last digits of **, so powers are computed here: `a` to
// the `b`, rounded correctly, as C's pow does in all but about one in 1,500.
// The steps work on sums of two doubles, a high part and a low one, which hold
// twice the digits. These return the high part and leave the low one in
// _GENO_LOW[0].
const _GENO_LOW = new globalThis.Float64Array(1);

function _pairSum(a, b) {
    const sum = a + b;
    const part = sum - a;
    _GENO_LOW[0] = (a - (sum - part)) + (b - part);
    return sum;
}

function _pairProduct(a, b) {
    const product = a * b;
    // Each factor in two halves, whose products are exact.
    const aSplit = 134217729 * a;
    const aHigh = aSplit - (aSplit - a);
    const aLow = a - aHigh;
    const bSplit = 134217729 * b;
    const bHigh = bSplit - (bSplit - b);
    const bLow = b - bHigh;
    _GENO_LOW[0] = ((aHigh * bHigh - product) + aHigh * bLow + aLow * bHigh) + aLow * bLow;
    return product;
}

function _pairAdd(aHigh, aLow, bHigh, bLow) {
    const high = _pairSum(aHigh, bHigh);
    return _pairSum(high, _GENO_LOW[0] + (aLow + bLow));
}

function _pairMultiply(aHigh, aLow, bHigh, bLow) {
    const high = _pairProduct(aHigh, bHigh);
    return _pairSum(high, _GENO_LOW[0] + (aHigh * bLow + aLow * bHigh));
}

const _GENO_DOUBLE = new globalThis.DataView(new globalThis.ArrayBuffer(8));

function _twoTo(exponent) {
    _GENO_DOUBLE.setUint32(0, (exponent + 1023) * 0x100000);
    _GENO_DOUBLE.setUint32(4, 0);
    return _GENO_DOUBLE.getFloat64(0);
}

// value * 2^exponent, where the result is a double.
function _scaleByTwo(value, exponent) {
    return exponent < -968
        ? value * _twoTo(exponent + 54) * _twoTo(-54)
        : value * _twoTo(exponent - 1) * 2;
}

// ln 2, and 1/3, 1/5, 1/7 and 1/9, each as a sum of two doubles.
const _GENO_LN2 = [0.6931471805599453, 2.3190468138462996e-17];
const _GENO_ODD_PARTS = [
    [0.3333333333333333, 1.850371707708594e-17],
    [0.2, -1.1102230246251566e-17],
    [0.14285714285714285, 7.93016446160826e-18],
    [0.1111111111111111, 6.1679056923619804e-18],
];
const _GENO_MORE_ODD_PARTS = [1 / 31, 1 / 29, 1 / 27, 1 / 25, 1 / 23, 1 / 21, 1 / 19, 1 / 17, 1 / 15, 1 / 13, 1 / 11];

function _positivePower(a, b) {
    if (b === 2) return a * a;
    if (b === 1) return a;
    if (b === 0.5) return _GENO_MATH.sqrt(a);
    if (b === -1) return 1 / a;
    const estimate = b * _GENO_MATH.log(a);
    if (estimate > 710) return Infinity;
    if (estimate < -746) return 0;

    // a = fraction * 2^exponent, with the fraction near 1.
    let exponent = 0;
    let fraction = a;
    if (fraction < 2.2250738585072014e-308) {
        fraction *= 18014398509481984;
        exponent = -54;
    }
    _GENO_DOUBLE.setFloat64(0, fraction);
    const head = _GENO_DOUBLE.getUint32(0);
    exponent += (head >>> 20) - 1023;
    _GENO_DOUBLE.setUint32(0, (head & 0xfffff) | 0x3ff00000);
    fraction = _GENO_DOUBLE.getFloat64(0);
    if (fraction > 1.4142135623730951) {
        fraction /= 2;
        exponent += 1;
    }

    let twos;
    let high;
    let low;
    if (b >= -64 && b <= 64 && _GENO_NUMBER.isInteger(b)) {
        high = _pairIntPower(fraction, _GENO_MATH.abs(b));
        low = _GENO_LOW[0];
        twos = exponent * b;
        if (b < 0) {
            const inverse = 1 / high;
            const back = _pairProduct(inverse, high);
            high = _pairSum(inverse, (((1 - back) - _GENO_LOW[0]) - inverse * low) / high);
            low = _GENO_LOW[0];
        }
        _GENO_DOUBLE.setFloat64(0, high);
        const shift = (_GENO_DOUBLE.getUint32(0) >>> 20) - 1023;
        high *= _twoTo(-shift);
        low *= _twoTo(-shift);
        twos += shift;
        if (twos > 1023) return Infinity;
        if (twos < -1076) return 0;
    } else {
        // log(fraction) = 2 (s + s^3/3 + s^5/5 + ...) for s = (fraction - 1) / (fraction + 1)
        const above = fraction - 1;
        const below = _pairSum(fraction, 1);
        const belowLow = _GENO_LOW[0];
        const s = above / below;
        const back = _pairProduct(s, below);
        const sLow = (((above - back) - _GENO_LOW[0]) - s * belowLow) / below;
        const square = _pairMultiply(s, sLow, s, sLow);
        const squareLow = _GENO_LOW[0];
        let log = 0;
        for (let i = 0; i < 11; i++) log = log * square + _GENO_MORE_ODD_PARTS[i];
        let logLow = 0;
        for (let i = 3; i >= 0; i--) {
            log = _pairMultiply(log, logLow, square, squareLow);
            log = _pairAdd(_GENO_ODD_PARTS[i][0], _GENO_ODD_PARTS[i][1], log, _GENO_LOW[0]);
            logLow = _GENO_LOW[0];
        }
        log = _pairMultiply(log, logLow, square, squareLow);
        log = _pairMultiply(log, _GENO_LOW[0], s, sLow);
        log = _pairAdd(s, sLow, log, _GENO_LOW[0]);
        logLow = _GENO_LOW[0];
        const scale = _pairProduct(exponent, _GENO_LN2[0]);
        log = _pairAdd(scale, _GENO_LOW[0] + exponent * _GENO_LN2[1], 2 * log, 2 * logLow);

        // e^(b * log) = 2^twos * (e^rest)^64, with rest below 1/180
        const total = _pairMultiply(b, 0, log, _GENO_LOW[0]);
        const totalLow = _GENO_LOW[0];
        twos = _GENO_MATH.round(total / _GENO_LN2[0]);
        const part = _pairProduct(twos, _GENO_LN2[0]);
        const rest = _pairSum(total - part, totalLow - _GENO_LOW[0] - twos * _GENO_LN2[1]) / 64;
        const restLow = _GENO_LOW[0] / 64;
        // e^rest - 1 = rest + rest^2/2 + rest^3/6 + ...
        const small = rest * rest * rest
            * (1 / 6 + rest * (1 / 24 + rest * (1 / 120 + rest * (1 / 720 + rest * (1 / 5040 + rest / 40320)))));
        let grown = _pairMultiply(rest, restLow, rest, restLow);
        grown = _pairAdd(grown / 2, _GENO_LOW[0] / 2, small, 0);
        grown = _pairAdd(rest, restLow, grown, _GENO_LOW[0]);
        for (let i = 0; i < 6; i++) {
            // (1 + grown)^2 - 1
            const grownLow = _GENO_LOW[0];
            const grownSquare = _pairMultiply(grown, grownLow, grown, grownLow);
            grown = _pairAdd(2 * grown, 2 * grownLow, grownSquare, _GENO_LOW[0]);
        }
        high = _pairAdd(1, 0, grown, _GENO_LOW[0]);
        low = _GENO_LOW[0];
    }

    // Round once, at the last bit of the result: a subnormal has fewer. The
    // parts are off by less than 2^-66 (and the sum with the offset by less
    // than 2^-104 of it), so where that cannot change the result it is right.
    const offset = twos < -1022 || (twos === -1022 && high < 1) ? _twoTo(-1022 - twos) : 0;
    const sum = _pairSum(offset, high);
    const tail = _GENO_LOW[0];
    const error = 1.3552527156068805e-20 + offset * 4.930380657631324e-32;
    const rounded = sum + (tail + (low - error));
    if (rounded === sum + (tail + (low + error))) return _scaleByTwo(rounded - offset, twos);
    return _exactPower(fraction, exponent, b);
}

function _pairIntPower(base, exponent) {
    let high = 1;
    let low = 0;
    let baseLow = 0;
    for (let rest = exponent; rest > 0; rest >>= 1) {
        if (rest % 2 === 1) {
            high = _pairMultiply(high, low, base, baseLow);
            low = _GENO_LOW[0];
        }
        if (rest > 1) {
            base = _pairMultiply(base, baseLow, base, baseLow);
            baseLow = _GENO_LOW[0];
        }
    }
    _GENO_LOW[0] = low;
    return high;
}

// (fraction * 2^exponent)^b in integers of 2^-256, for the few powers that lie
// almost in the middle of two doubles.
function _exactPower(fraction, exponent, b) {
    const one = 1n << 256n;
    const exact = BigInt(fraction * 9007199254740992) << 203n;
    const ln2 = _bigLogarithm(one / 3n);
    const log = _bigLogarithm(((exact - one) << 256n) / (exact + one)) + BigInt(exponent) * ln2;
    let places = 0n;
    for (; !_GENO_NUMBER.isInteger(b); places += 1n) b *= 2;
    const total = (log * BigInt(b)) >> places;
    const twos = total / ln2;
    const rest = total - twos * ln2;
    let sum = one;
    let term = one;
    for (let i = 1n; term !== 0n; i += 1n) {
        term = term * rest / (i << 256n);
        sum += term;
    }
    // What is left of a power that is exactly in the middle is an error below 2^-170.
    return _nearestFloat((sum + (1n << 79n)) >> 80n, _GENO_NUMBER(twos) - 176);
}

// 2 (s + s^3/3 + s^5/5 + ...), the logarithm of (1 + s) / (1 - s).
function _bigLogarithm(s) {
    const square = s * s >> 256n;
    let sum = 0n;
    for (let power = s, i = 1n; power / i !== 0n; i += 2n) {
        sum += power / i;
        power = power * square / (1n << 256n);
    }
    return 2n * sum;
}

// The double nearest to value * 2^exponent, for an Int value of over 53 bits.
function _nearestFloat(value, exponent) {
    const last = _GENO_MATH.max(value.toString(2).length + exponent - 53, -1074);
    const shift = BigInt(last - exponent);
    let result = value >> shift;
    const twice = (value - (result << shift)) * 2n;
    const whole = 1n << shift;
    if (twice > whole || (twice === whole && result % 2n === 1n)) result += 1n;
    return _scaleByTwo(_GENO_NUMBER(result), last);
}

function _safe_add(a, b) {
    if (_isFittingInt(a) && _isFittingInt(b)) {
        const result = a + b;
        if (_isFittingInt(result)) return result + 0;
    }
    if (_GENO_NUMBER.isInteger(a) && _GENO_NUMBER.isInteger(b)) {
        const result = _toSafeJsBigInt(a, "Addition operand")
            + _toSafeJsBigInt(b, "Addition operand");
        return _fromSafeJsBigInt(result, "Addition result");
    }
    // List + List concatenates; JavaScript's own + would join them as text.
    if (Array.isArray(a) && Array.isArray(b)) return concat(a, b);
    if (a instanceof globalThis.Uint8Array && b instanceof globalThis.Uint8Array) {
        return bytes_concat(a, b);
    }
    if (typeof a === 'string' && typeof b === 'string') return _joinText(a, b);
    const result = a + b;
    if (typeof result === 'string') _checkTextSize(result);
    return result;
}

function _safe_sub(a, b) {
    if (_isFittingInt(a) && _isFittingInt(b)) {
        const result = a - b;
        if (_isFittingInt(result)) return result + 0;
    }
    if (_GENO_NUMBER.isInteger(a) && _GENO_NUMBER.isInteger(b)) {
        const result = _toSafeJsBigInt(a, "Subtraction operand")
            - _toSafeJsBigInt(b, "Subtraction operand");
        return _fromSafeJsBigInt(result, "Subtraction result");
    }
    return a - b;
}

function _safe_mul(a, b) {
    if (_isFittingInt(a) && _isFittingInt(b)) {
        const result = a * b;
        if (_isFittingInt(result)) return result + 0;
    }
    if (_GENO_NUMBER.isInteger(a) && _GENO_NUMBER.isInteger(b)) {
        const result = _toSafeJsBigInt(a, "Multiplication operand")
            * _toSafeJsBigInt(b, "Multiplication operand");
        return _fromSafeJsBigInt(result, "Multiplication result");
    }
    if (typeof a === 'string' && typeof b === 'number') {
        if (a.length * _GENO_MATH.max(b, 0) > _MAX_COLLECTION_SIZE) {
            throw new Error('String size exceeds limit');
        }
    }
    if (Array.isArray(a) && typeof b === 'number') {
        if (a.length * _GENO_MATH.max(b, 0) > _MAX_COLLECTION_SIZE) {
            throw new Error('List size exceeds limit');
        }
    }
    return a * b;
}

function _checkPowerNumberResult(result) {
    if (typeof result === 'number' && _GENO_NUMBER.isNaN(result)) {
        throw new Error("Exponentiation result is not a real number");
    }
    if (
        typeof result === 'number'
        && !_GENO_NUMBER.isFinite(result)
    ) {
        throw new Error("Exponentiation result too large");
    }
    return result;
}

// The power by exact multiplications, or null once one is not a safe integer.
function _safeIntPower(base, exponent) {
    let result = 1;
    for (let rest = exponent; rest > 0; rest = _GENO_MATH.floor(rest / 2)) {
        if (rest % 2 === 1) result *= base;
        if (rest > 1) base *= base;
        if (!_isFittingInt(result) || !_isFittingInt(base)) return null;
    }
    return result + 0;
}

// 1 / base^exponent, rounded once.
function _inverseIntPower(base, exponent) {
    const power = _safeIntPower(base, exponent);
    if (power !== null) return 1 / power;
    const sign = base < 0 && exponent % 2 === 1 ? -1 : 1;
    const size = _GENO_MATH.abs(base);
    if (exponent * _GENO_MATH.log2(size) > 1080) return sign * 0;
    const one = 1n << 1200n;
    const divisor = BigInt(size) ** BigInt(exponent);
    // The last bit says that something is left.
    const quotient = one / divisor * 2n + (one % divisor === 0n ? 0n : 1n);
    return sign * _nearestFloat(quotient, -1201);
}

function _safe_power(a, b) {
    if (typeof b === 'number' && b < 0) {
        if (a === 0) _divZero();
        if (_isFittingInt(a) && _isFittingInt(b)) return _inverseIntPower(a, -b);
        return _checkPowerNumberResult(a ** b);
    }
    if (_GENO_NUMBER.isInteger(a) && _GENO_NUMBER.isInteger(b)) {
        // Only -1, 0 and 1 have small powers of every exponent.
        if (_GENO_MATH.abs(a) > 1 && b > _MAX_INTEGER_BITS) throw new Error("Exponent too large (" + b + " bits)");
        const exact = _isFittingInt(a) && _isFittingInt(b) ? _safeIntPower(a, b) : null;
        if (exact !== null) return exact;
        const result = _toSafeJsBigInt(a, "Exponentiation operand")
            ** _toSafeJsBigInt(b, "Exponentiation operand");
        return _fromSafeJsBigInt(result, "Exponentiation result");
    }
    return _checkPowerNumberResult(a ** b);
}

function _isInt32(value) { return value === (value | 0); }

function _safe_lshift(a, b) {
    if (typeof b === 'number' && b < 0) throw new Error("Negative shift count");
    if (typeof b === 'number' && b > _MAX_INTEGER_BITS) throw new Error("Left shift amount too large (" + b + " bits)");
    if (_isFittingInt(a) && b < 31 && _isInt32(b)) {
        const result = a * (1 << b);
        if (_isFittingInt(result)) return result + 0;
    }
    const result = _toSafeJsBigInt(a, "Left shift operand")
        << _toSafeJsBigInt(b, "Left shift amount");
    return _fromSafeJsBigInt(result, "Left shift result");
}

function _safe_rshift(a, b) {
    if (typeof b === 'number' && b < 0) throw new Error("Negative shift count");
    if (typeof b === 'number' && b > _MAX_INTEGER_BITS) throw new Error("Right shift amount too large (" + b + " bits)");
    if (_SAFE_JS_INTS_FIT && _isInt32(a) && b < 32 && _isInt32(b)) return a >> b;
    const result = _toSafeJsBigInt(a, "Right shift operand")
        >> _toSafeJsBigInt(b, "Right shift amount");
    return _fromSafeJsBigInt(result, "Right shift result");
}

function _safe_bitor(a, b) {
    if (_SAFE_JS_INTS_FIT && _isInt32(a) && _isInt32(b)) return a | b;
    const result = _toSafeJsBigInt(a, "Bitwise or operand")
        | _toSafeJsBigInt(b, "Bitwise or operand");
    return _fromSafeJsBigInt(result, "Bitwise or result");
}

function _safe_bitand(a, b) {
    if (_SAFE_JS_INTS_FIT && _isInt32(a) && _isInt32(b)) return a & b;
    const result = _toSafeJsBigInt(a, "Bitwise and operand")
        & _toSafeJsBigInt(b, "Bitwise and operand");
    return _fromSafeJsBigInt(result, "Bitwise and result");
}

function _safe_bitxor(a, b) {
    if (_SAFE_JS_INTS_FIT && _isInt32(a) && _isInt32(b)) return a ^ b;
    const result = _toSafeJsBigInt(a, "Bitwise xor operand")
        ^ _toSafeJsBigInt(b, "Bitwise xor operand");
    return _fromSafeJsBigInt(result, "Bitwise xor result");
}

function _safe_bitnot(a) {
    if (_SAFE_JS_INTS_FIT && _isInt32(a)) return ~a;
    const result = ~_toSafeJsBigInt(a, "Bitwise not operand");
    return _fromSafeJsBigInt(result, "Bitwise not result");
}

function _safe_neg(a) {
    if (_isFittingInt(a)) return -a + 0;
    if (_GENO_NUMBER.isInteger(a)) {
        return _fromSafeJsBigInt(-_toSafeJsBigInt(a, "Negation operand"), "Negation result");
    }
    return -a;
}

// `keyShape` is the static type of a Map's keys, to show a missing one.
function _safe_index(target, index, keyShape = null) {
    // An out-of-bounds message names the index as written, as the other
    // backends do: `xs[-5]` is "Index -5", not the position it counted to.
    if (Array.isArray(target)) {
        if (!_GENO_NUMBER.isInteger(index)) throw new Error("List index must be integer");
        const position = index < 0 ? index + target.length : index;
        if (position < 0 || position >= target.length) throw new Error("Index " + index + " out of bounds for list of length " + target.length);
        return target[position];
    }
    if (target instanceof GenoArray) {
        if (!_GENO_NUMBER.isInteger(index)) throw new Error("Array index must be integer");
        const position = index < 0 ? index + target.length : index;
        if (position < 0 || position >= target.length) throw new Error("Index " + index + " out of bounds for array of length " + target.length);
        return target._elements[position];
    }
    if (typeof target === 'string') {
        if (!_GENO_NUMBER.isInteger(index)) throw new Error("String index must be integer");
        const size = _stringLength(target);
        const position = index < 0 ? index + size : index;
        if (position < 0 || position >= size) throw new Error("Index " + index + " out of bounds for string of length " + size);
        return size === target.length ? target[position] : _stringSlice(target, position, position + 1);
    }
    if (target instanceof globalThis.Uint8Array) {
        if (!_GENO_NUMBER.isInteger(index)) throw new Error("Bytes index must be integer");
        const position = index < 0 ? index + target.length : index;
        if (position < 0 || position >= target.length) throw new Error("Index " + index + " out of bounds for bytes of length " + target.length);
        return target[position];
    }
    if (target instanceof _GENO_MAP) {
        const value = _mapGetValue(target, index);
        if (value === _MAP_MISSING) throw new Error("Key not found: " + _formatValue(index, keyShape, true));
        return value;
    }
    throw new Error("Cannot index into " + typeof target);
}

// ---------------------------------------------------------------------------
// Format specs: f"{value:spec}"
//
// Python's format() defines what a spec writes, so these reproduce it. Number
// conversion is exact: a double is taken apart into an integer and a power of
// two, scaled in BigInt arithmetic and rounded half to even, which is what
// Python does. toFixed() rounds a tie away from zero and would differ.
// ---------------------------------------------------------------------------

// round-half-even(|x| * 10^power) as a BigInt, for a finite double x.
function _genoScaledDecimal(x, power) {
    const view = new globalThis.DataView(new globalThis.ArrayBuffer(8));
    view.setFloat64(0, Math.abs(x));
    const bits = view.getBigUint64(0);
    const biased = Number((bits >> 52n) & 0x7ffn);
    let mantissa = bits & 0xfffffffffffffn;
    if (biased !== 0) mantissa |= 1n << 52n;
    const exponent = (biased === 0 ? 1 : biased) - 1075;
    let numerator = mantissa;
    let denominator = 1n;
    if (exponent >= 0) numerator <<= BigInt(exponent);
    else denominator <<= BigInt(-exponent);
    if (power >= 0) numerator *= 10n ** BigInt(power);
    else denominator *= 10n ** BigInt(-power);
    let quotient = numerator / denominator;
    const twice = (numerator % denominator) * 2n;
    if (twice > denominator || (twice === denominator && quotient % 2n === 1n)) {
        quotient += 1n;
    }
    return quotient;
}

function _genoGroupDigits(digits) {
    return digits.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}

// The digits of |x| in fixed notation with `precision` decimals.
function _genoFixedDigits(x, precision, comma) {
    let digits = _genoScaledDecimal(x, precision).toString();
    if (digits.length <= precision) digits = "0".repeat(precision - digits.length + 1) + digits;
    let whole = digits.slice(0, digits.length - precision);
    if (comma) whole = _genoGroupDigits(whole);
    return precision === 0 ? whole : whole + "." + digits.slice(digits.length - precision);
}

// The digits of |x| in exponent notation with `precision` decimals.
function _genoExponentDigits(x, precision) {
    let exponent = 0;
    let digits = "0".repeat(precision + 1);
    if (x !== 0) {
        exponent = Math.floor(Math.log10(Math.abs(x)));
        for (;;) {
            digits = _genoScaledDecimal(x, precision - exponent).toString();
            if (digits.length > precision + 1) exponent += 1;
            else if (digits.length < precision + 1) exponent -= 1;
            else break;
        }
    }
    const mantissa = precision === 0 ? digits : digits[0] + "." + digits.slice(1);
    const magnitude = Math.abs(exponent).toString().padStart(2, "0");
    return mantissa + "e" + (exponent < 0 ? "-" : "+") + magnitude;
}

function _genoFormatSpec(value, kind, fill, align, sign, zero, width, comma, precision, type) {
    if (kind === null) {
        if ("dxXob".includes(type) && type !== "") kind = "int";
        else if ("fe%".includes(type) && type !== "") kind = "float";
        else if (type !== "s" && (typeof value === "bigint" || _GENO_NUMBER.isInteger(value))) kind = "int";
        else {
            kind = "text";
            if (typeof value !== "string") value = to_string(value);
        }
    }
    let body;
    let prefix = "";
    let numeric = true;
    if (kind === "int") {
        if (typeof value !== "bigint" && !_GENO_NUMBER.isInteger(value)) {
            throw new Error("Format spec needs an Int");
        }
        const whole = BigInt(value);
        const negative = whole < 0n;
        const magnitude = negative ? -whole : whole;
        const base = { x: 16, X: 16, o: 8, b: 2 }[type] || 10;
        body = magnitude.toString(base);
        if (type === "X") body = body.toUpperCase();
        if (comma) body = _genoGroupDigits(body);
        prefix = negative ? "-" : sign === "+" ? "+" : sign === " " ? " " : "";
    } else if (kind === "float") {
        if (typeof value !== "number") throw new Error("Format spec needs an Int or a Float");
        const negative = value < 0 || Object.is(value, -0);
        const digits = precision === null ? 6 : precision;
        // Like Python, % multiplies the double by 100 and then formats it.
        const shown = type === "%" ? value * 100 : value;
        if (_GENO_NUMBER.isNaN(shown)) body = "nan";
        else if (!_GENO_NUMBER.isFinite(shown)) body = "inf";
        else if (type === "e") body = _genoExponentDigits(shown, digits);
        else body = _genoFixedDigits(shown, digits, comma);
        if (type === "%") body += "%";
        prefix = negative && !_GENO_NUMBER.isNaN(value) ? "-" : sign === "+" ? "+" : sign === " " ? " " : "";
    } else {
        if (typeof value !== "string") throw new Error("Format spec needs a String here");
        numeric = false;
        body = precision === null ? value : _stringSlice(value, 0, _GENO_MATH.min(precision, _stringLength(value)));
    }
    const length = _stringLength(prefix + body);
    if (length >= width) return prefix + body;
    const missing = width - length;
    if (zero) return prefix + "0".repeat(missing) + body;
    const pad = fill === "" ? " " : fill;
    const side = align === "" ? (numeric ? ">" : "<") : align;
    if (side === "<") return prefix + body + pad.repeat(missing);
    if (side === ">") return pad.repeat(missing) + prefix + body;
    const left = Math.floor(missing / 2);
    return pad.repeat(left) + prefix + body + pad.repeat(missing - left);
}

// `target[start:stop]` on a List or a String. A bound is undefined when the
// slice left it out. As in Python, a negative bound counts from the end and
// one past either end is clamped. Strings slice by code point.
function _genoSlice(target, start, stop) {
    for (const bound of [start, stop]) {
        if (bound !== undefined && !_GENO_NUMBER.isInteger(bound)) {
            throw new Error("A slice bound must be an integer");
        }
    }
    if (Array.isArray(target)) return target.slice(start, stop);
    if (typeof target === 'string') {
        const size = _stringLength(target);
        const position = bound => bound < 0 ? _GENO_MATH.max(bound + size, 0) : _GENO_MATH.min(bound, size);
        return _stringSlice(
            target,
            start === undefined ? 0 : position(start),
            stop === undefined ? size : position(stop),
        );
    }
    if (target instanceof globalThis.Uint8Array) {
        return target.slice(start, stop);
    }
    throw new Error("A slice takes a List, a String, or Bytes");
}

function _safe_index_set(target, index, value) {
    _checkValueSize(index);
    _checkValueSize(value);
    if (target instanceof GenoArray) {
        if (!_GENO_NUMBER.isInteger(index)) throw new Error("Array index must be integer");
        if (index < 0 || index >= target.length) throw new Error("Index " + index + " out of bounds for array of length " + target.length);
        target._elements[index] = value;
        return;
    }
    if (target instanceof GenoVec) {
        if (!_GENO_NUMBER.isInteger(index)) throw new Error("Vec index must be integer");
        if (index < 0 || index >= target.length) throw new Error("Index " + index + " out of bounds for vec of length " + target.length);
        target._elements[index] = value;
        return;
    }
    if (target instanceof GenoMutableMap) {
        _mapSet(target._data, _deepCopy(index), value, "MutableMap");
        return;
    }
    if (Array.isArray(target)) {
        if (!_GENO_NUMBER.isInteger(index)) throw new Error("List index must be integer");
        if (index < 0) index += target.length;
        if (index < 0 || index >= target.length) throw new Error("Index " + index + " out of bounds for assignment");
        target[index] = value;
        return;
    }
    if (target instanceof _GENO_MAP) {
        _mapSet(target, _deepCopy(index), value, "Map");
        return;
    }
    throw new Error("Cannot assign to index of " + typeof target);
}

// =============================================================================
// List Operations
// =============================================================================

function length(lst) {
    if (typeof lst === 'string') return _requireSafeJsInt(_stringLength(lst), "length result");
    return _requireSafeJsInt(lst.length, "length result");
}

function head(lst) {
    if (lst.length === 0) throw new Error("head of empty list");
    return lst[0];
}

function tail(lst) {
    if (lst.length === 0) throw new Error("tail of empty list");
    return lst.slice(1);
}

function append(lst, item) {
    _checkCollectionKind("List", lst.length + 1);
    const result = [...lst, item];
    return result;
}

function concat(lst1, lst2) {
    _checkCollectionKind("List", lst1.length + lst2.length);
    const result = [...lst1, ...lst2];
    return result;
}

function set_at(lst, index, value) {
    if (index < 0 || index >= lst.length) throw new Error("set_at index out of range");
    const result = [...lst];
    result[index] = value;
    return result;
}

function filter_(lst, pred) {
    return lst.filter((x) => pred(x));
}

function map_(lst, func) {
    return lst.map((x) => _checkValueSize(func(x)));
}

function fold(lst, init, func) {
    let acc = init;
    for (const x of lst) {
        acc = func(acc, x);
        _checkValueSize(acc);
    }
    return acc;
}

function contains(lst, item) {
    for (const x of lst) {
        if (_valuesEqual(x, item)) return true;
    }
    return false;
}

// `element in container`, the operands evaluated in source order. `member` is
// the builtin the checker chose; unchecked code dispatches on the container.
function _geno_in(element, container, member) {
    if (member === undefined) {
        if (typeof container === 'string') member = string_contains;
        else if (Array.isArray(container)) member = contains;
        else if (container instanceof GenoSet) member = set_contains;
        else if (container instanceof GenoMutableMap) member = mutable_map_contains;
        else member = map_contains_key;
    }
    return member(container, element);
}

function reverse(lst) {
    return [...lst].reverse();
}

function bit_or(a, b) {
    return _safe_bitor(a, b);
}

function range_(...args) {
    let start, end, step;
    if (args.length === 1) {
        [start, end, step] = [0, args[0], 1];
    } else if (args.length === 2) {
        [start, end] = args;
        step = 1;
    } else if (args.length === 3) {
        [start, end, step] = args;
    } else {
        throw new Error(`range expects 1 to 3 arguments, got ${args.length}`);
    }
    _requireInt("range", start, "start");
    _requireInt("range", end, "end");
    _requireInt("range", step, "step");
    if (step === 0) throw new Error("range step cannot be zero");
    if (step > 0 && start >= end) return [];
    if (step < 0 && start <= end) return [];
    const size = _GENO_MATH.abs(_GENO_MATH.ceil((end - start) / step));
    if (size > _MAX_COLLECTION_SIZE) {
        throw new Error(`List size exceeds limit (${size} > ${_MAX_COLLECTION_SIZE})`);
    }
    const result = [];
    if (step > 0) {
        for (let i = start; i < end; i += step) result.push(_requireSafeJsInt(i, "range result"));
    } else {
        for (let i = start; i > end; i += step) result.push(_requireSafeJsInt(i, "range result"));
    }
    return result;
}

function take_while(lst, pred) {
    const result = [];
    for (const x of lst) {
        if (pred(x)) result.push(x);
        else break;
    }
    return result;
}

function all_(lst, pred) {
    return lst.every((x) => pred(x));
}

function sort(lst, cmp) {
    if (cmp === undefined) cmp = _compareGenoValues;
    const indexed = lst.map((x, i) => [x, i]);
    indexed.sort((a, b) => {
        const c = cmp(a[0], b[0]);
        return c !== 0 ? c : a[1] - b[1];
    });
    return indexed.map(t => t[0]);
}

function sort_by(lst, key_fn) {
    const keyed = lst.map((x, i) => [key_fn(x), i, x]);
    keyed.sort((a, b) => {
        const cmp = _compareGenoValues(a[0], b[0]);
        return cmp !== 0 ? cmp : a[1] - b[1];
    });
    return keyed.map(t => t[2]);
}

function slice_(lst, start, stop) {
    start = _GENO_MATH.max(0, start);
    stop = _GENO_MATH.min(lst.length, stop);
    return lst.slice(start, stop);
}

// =============================================================================
// String Operations
// =============================================================================

function split(s, sep) {
    _checkCollectionKind("List", _splitResultCount("split", s, sep));
    const result = s.split(sep);
    return result;
}

function join(lst, sep) {
    return _joinStringsUnderLimit("join", lst, sep);
}

function trim(s) { return _trimPythonWhitespace(s, true, true); }
function to_lower(s) { return _checkedPythonCase("to_lower", s, false); }
function to_upper(s) { return _checkedPythonCase("to_upper", s, true); }
function replace(text, old_str, new_str) {
    _checkStringResultSize("replace", _replaceResultSize(text, old_str, new_str));
    return _replacePython(text, old_str, new_str);
}
function ends_with(text, suffix) { return text.endsWith(suffix); }
function starts_with(s, prefix) { return s.startsWith(prefix); }

function to_chars(s) {
    const result = [...s];
    _checkCollectionSize(result);
    return result;
}

function split_once(s, sep) {
    if (sep === "") throw new Error("split_once: delimiter cannot be empty");
    const idx = s.indexOf(sep);
    if (idx === -1) return None_;
    _checkCollectionKind("Tuple", 2);
    return Some([s.slice(0, idx), s.slice(idx + sep.length)]);
}

function substring(s, start, stop) {
    return _stringSubstring(s, start, stop);
}

function format(template, values) {
    const parts = template.split("{}");
    if (parts.length - 1 !== values.length) {
        throw new Error("format: expected " + (parts.length - 1) + " values, got " + values.length);
    }
    const valueParts = values.map(value => _GENO_STRING(value));
    let size = 0;
    for (const part of parts) size += _stringLength(part);
    for (const part of valueParts) size += _stringLength(part);
    _checkStringResultSize("format", size);
    let result = parts[0];
    for (let i = 0; i < valueParts.length; i++) {
        result += valueParts[i] + parts[i + 1];
    }
    return result;
}

// =============================================================================
// Char Codes
// =============================================================================

function char_code(s) {
    if (typeof s !== 'string') throw new Error("char_code expects string");
    if (s.length === 0) throw new Error("char_code: empty string");
    return _requireSafeJsInt(s.codePointAt(0), "char_code result");
}

function from_char_code(n) {
    if (!_GENO_NUMBER.isInteger(n)) throw new Error("from_char_code expects integer");
    if (n < 0 || n > 0x10FFFF) throw new Error("from_char_code: code point " + n + " out of range");
    return _GENO_STRING.fromCodePoint(n);
}

// =============================================================================
// Math
// =============================================================================

function divide(a, b) {
    return _safe_div(a, b);
}

function sqrt(x) {
    if (x < 0) throw new Error("sqrt of negative number");
    return _GENO_MATH.sqrt(x);
}

function floor(x) { return _intFromRoundedFloat(_GENO_MATH.floor(x), "floor result"); }
function ceil(x) { return _intFromRoundedFloat(_GENO_MATH.ceil(x), "ceil result"); }
function _roundNearest(x, context) {
    const lower = _GENO_MATH.floor(x);
    const result = x - lower >= 0.5 ? lower + 1 : lower;
    return _intFromRoundedFloat(result, context);
}

function round_(x) { return _roundNearest(x, "round result"); }

function max_(a, b) { return a >= b ? a : b; }
function min_(a, b) { return a <= b ? a : b; }
function sum(lst) {
    let total = 0;
    for (const x of lst) total = _safe_add(total, x);
    return total;
}
function float_sum(lst) {
    let total = 0.0;
    for (const x of lst) total += x;
    return total;
}
function _listExtreme(lst, sign) {
    if (lst.length === 0) return None_;
    let best = lst[0];
    for (const x of lst) {
        if (sign * _compareGenoValues(x, best) < 0) best = x;
    }
    return Some(best);
}
function list_min(lst) { return _listExtreme(lst, 1); }
function list_max(lst) { return _listExtreme(lst, -1); }
function is_empty(lst) { return lst.length === 0; }
function list_index_of(lst, item) {
    for (let i = 0; i < lst.length; i++) {
        if (_valuesEqual(lst[i], item)) return Some(i);
    }
    return None_;
}
function count(lst, pred) {
    let n = 0;
    for (const x of lst) if (pred(x)) n += 1;
    return n;
}
function unique(lst) {
    // Geno equality decides; a key string would merge distinct maps and
    // functions. Numbers, strings and booleans are equal exactly when ===.
    const seen = new _GENO_SET();
    const result = [];
    for (const x of lst) {
        const kind = typeof x;
        if (kind === 'number' || kind === 'string' || kind === 'boolean') {
            if (seen.has(x) && !_GENO_NUMBER.isNaN(x)) continue;
            seen.add(x);
        } else if (result.some(y => _valuesEqual(x, y))) {
            continue;
        }
        result.push(x);
    }
    return result;
}
function abs_(x) { return _GENO_MATH.abs(x); }
// The compiler calls _float_add and its siblings where it knows the operands
// are Floats; these treat whole numbers as Ints.
function add(a, b) { return _safe_add(a, b); }
function subtract(a, b) { return _safe_sub(a, b); }
function multiply(a, b) { return _safe_mul(a, b); }

// =============================================================================
// Conversions
// =============================================================================

// parse_int and parse_float trim what string_trim trims (Python str.strip),
// not String.prototype.trim: that keeps U+001C-U+001F and U+0085 and removes
// U+FEFF, so the same text parsed differently on the Python backends.
function _isDecimalIntString(trimmed) { return /^-?[0-9]+$/.test(trimmed); }

function parse_int(s) {
    if (typeof s !== 'string' || s.length === 0) return None_;
    if (_stringLength(s) > 1000) {
        throw new Error("parse_int: input string too long (max 1000 characters)");
    }
    const trimmed = _trimPythonWhitespace(s, true, true);
    if (!_isDecimalIntString(trimmed)) return None_;
    let parsed;
    try {
        parsed = BigInt(trimmed);
    } catch (_error) {
        return None_;
    }
    if (parsed < _MIN_SAFE_JS_BIGINT || parsed > _MAX_SAFE_JS_BIGINT) return None_;
    return Some(_fromSafeJsBigInt(parsed, "parse_int"));
}

function parse_float(s) {
    if (typeof s !== 'string' || s.length === 0) return None_;
    if (_stringLength(s) > 1000) {
        throw new Error("parse_float: input string too long (max 1000 characters)");
    }
    const trimmed = _trimPythonWhitespace(s, true, true);
    if (!/^-?(?:[0-9]+\.?[0-9]*|\.[0-9]+)$/.test(trimmed)) return None_;
    const n = parseFloat(trimmed);
    if (!_GENO_NUMBER.isFinite(n)) return None_;
    return Some(n);
}

function to_string(x, shape = null) {
    const result = _formatValue(x, shape, true);
    _checkStringResultSize("to_string", _stringLength(result));
    return result;
}

// The text that `to_string` gives for a number, if it is within the limit. One
// character of it is one code point.
function _numberText(text) {
    if (text.length > _MAX_COLLECTION_SIZE) _checkStringResultSize("to_string", text.length);
    return text;
}

function float_to_int(x) { return _intFromRoundedFloat(_GENO_MATH.trunc(x), "float_to_int result"); }
function int_to_float(x) { return x; }

// =============================================================================
// Option Operations
// =============================================================================

class _PropagateReturn {
    constructor(value) { this.value = value; }
}
// A self tail call's request for the next logical call (proposal 0022). A
// function whose tail calls need their own bindings runs each logical call as
// an inner function, which returns one of these instead of calling itself;
// the loop around it makes the call, so the stack does not grow. `ensures`
// is the returning call's postcondition check, when it waits for the result.
class _GenoTailCall {
    constructor(...values) {
        this.arguments = values;
        this.ensures = null;
    }
}
// The error a panic throws: a plain Error marked as a panic. Provenance for
// classifiers (geno test --backend js): the runtime's resource limits are
// plain Errors recognized by their fixed messages, so a panic whose own text
// reads like one ("List size exceeds limit") carries the mark to stay a
// panic. Only the panicking builtins and compiler-emitted panics set it, as
// in compiled Python.
function _genoPanicError(message) {
    return Object.defineProperty(new Error(message), "_genoPanic", { value: true });
}
// End the program with `message`: Geno code cannot recover from a panic.
function _genoPanic(message) {
    throw _genoPanicError(message);
}
class _GenoContractViolation extends Error {
    constructor(message) {
        super(message);
        this.name = "_GenoContractViolation";
        // Structured fields (proposal 0018), set by the contract-failure factory.
        this.clause = null;
        this.reason = null;
        this.clauseIndex = null;
        this.function = null;
        this.clauseText = null;
        this.arguments = null;
        this.resultDisplay = null;
        this.checkedValues = [];
    }
}
function _propagate(val) {
    if (isConstructor(val) && val._tag === 'Some') return val.value;
    if (_valuesEqual(val, None_) || (isConstructor(val) && val._tag === 'None')) throw new _PropagateReturn(val);
    if (isConstructor(val) && val._tag === 'Ok') return val.value;
    if (isConstructor(val) && val._tag === 'Err') throw new _PropagateReturn(val);
    throw new Error("? operator requires Option or Result, got " + typeof val);
}

function is_some(opt) { return isConstructor(opt) && opt._tag === 'Some'; }
function is_none(opt) { return _valuesEqual(opt, None_) || (isConstructor(opt) && opt._tag === 'None'); }

function unwrap(opt) {
    if (isConstructor(opt) && opt._tag === 'Some') return opt.value;
    throw new Error("unwrap called on None");
}

function panic(message) {
    throw _genoPanicError(message);
}

function unwrap_or(opt, def) {
    if (isConstructor(opt) && opt._tag === 'Some') return opt.value;
    return def;
}

// =============================================================================
// Typed Holes
// =============================================================================

// Stop the program where it evaluates the typed hole `name`.
function _typedHole(name) {
    throw new Error(`Typed hole '?${name}' has not been filled`);
}

// =============================================================================
// Contract Failures
// =============================================================================

// The longest rendering of one value in a contract failure, in code points
// (geno/runtime_report.py ARGUMENT_DISPLAY_LIMIT; a test pins the copies).
const _GENO_ARGUMENT_DISPLAY_LIMIT = 64;

class _GenoDisplayLimitReached {}

// The f-string writer with a display budget instead of the collection
// limit: it stops (throws _GenoDisplayLimitReached) once more than its
// limit of code points is written.
class _GenoBoundedDisplay extends _GenoFString {
    constructor(displayLimit) {
        super();
        this.displayLimit = displayLimit;
        this.size = 0;
    }

    append(part) {
        this.size += _stringLength(part);
        this.text += part;
        if (this.size > this.displayLimit) throw new _GenoDisplayLimitReached();
    }
}

// The diagnostic rendering of `value` (strings quoted at every depth),
// truncated to `displayLimit` code points: equal to rendering it whole and
// keeping its first `displayLimit - 3` code points plus "...", but the walk
// stops once more than `displayLimit` code points are written. `shape` is the
// static display shape the compiler records (Float and tuple positions, as
// for f-strings), since JavaScript values cannot tell 2.0 from 2 or a tuple
// from a list.
function _formatValueBounded(value, displayLimit, shape = null) {
    const _boundedWriter = new _GenoBoundedDisplay(displayLimit);
    try {
        _boundedWriter.appendValue(value, shape, false);
    } catch (e) {
        if (!(e instanceof _GenoDisplayLimitReached)) throw e;
    }
    if (_boundedWriter.size <= displayLimit) return _boundedWriter.finish();
    return _stringSlice(_boundedWriter.finish(), 0, _GENO_MATH.max(displayLimit - 3, 0)) + "...";
}

// Copy of geno/runtime_report.py contract_message (a test pins it).
function _genoContractMessage(clause, reason, fn, clauseText, clauseIndex, shownArgs, shownResult, checked) {
    const _contractNotes = [];
    if (reason === "propagate") _contractNotes.push("'?' propagated None/Err");
    if (shownResult !== null) _contractNotes.push("result was " + shownResult);
    if (checked.length) {
        _contractNotes.push(checked.map(([name, value]) => name + " was " + value).join(", ") + " when checked");
    }
    return (clause === "requires" ? "Precondition failed" : "Postcondition failed")
        + ": " + fn + "(" + shownArgs.map(([name, value]) => name + ": " + value).join(", ") + ") "
        + clause + " " + (clauseText ? clauseText : "clause #" + _GENO_STRING(clauseIndex + 1))
        + (_contractNotes.length ? " (" + _contractNotes.join("; ") + ")" : "");
}

// The error a failed contract clause throws (the caller throws it). `values`
// are the call's arguments as [value, shape] pairs; `checked`, when given,
// are the parameters' values at an ensures check in a function whose body
// rebound a parameter, and those that render differently are reported too.
// The error a failed `assert` throws, worded as geno/runtime_report.py
// assertion_message (a test pins it). Each operand is a [value, shape].
function _genoAssertionError(text, displayLimit, ...operands) {
    let message = text ? "Assertion failed: " + text : "Assertion failed";
    if (operands.length > 0) {
        const [left, right] = operands.map(([value, shape]) => _formatValueBounded(value, displayLimit, shape));
        message += " (left was " + left + ", right was " + right + ")";
    }
    return new Error(message);
}

function _genoContractViolation(clause, reason, clauseIndex, fn, clauseText, names, values, hasResult = false, result = undefined, resultShape = null, checked = null) {
    const _shownArgs = names.map((name, index) => [
        name, _formatValueBounded(values[index][0], _GENO_ARGUMENT_DISPLAY_LIMIT, values[index][1]),
    ]);
    const _shownChecked = checked === null ? [] : names
        .map((name, index) => [
            name, _formatValueBounded(checked[index][0], _GENO_ARGUMENT_DISPLAY_LIMIT, checked[index][1]),
        ])
        .filter((pair, index) => pair[1] !== _shownArgs[index][1]);
    const _shownResult = hasResult
        ? _formatValueBounded(result, _GENO_ARGUMENT_DISPLAY_LIMIT, resultShape)
        : null;
    const _violation = new _GenoContractViolation(_genoContractMessage(
        clause, reason, fn, clauseText, clauseIndex, _shownArgs, _shownResult, _shownChecked,
    ));
    _violation.clause = clause;
    _violation.reason = reason;
    _violation.clauseIndex = clauseIndex;
    _violation.function = fn;
    _violation.clauseText = clauseText;
    _violation.arguments = _shownArgs;
    _violation.resultDisplay = _shownResult;
    _violation.checkedValues = _shownChecked;
    return _violation;
}

// =============================================================================
// Host Error Capture
// =============================================================================

// A Node entry build lifts Error.stackTraceLimit (proposal 0018), so building
// an Error costs time in proportion to the stack's depth. A builtin that turns
// a host failure into a Geno Err or None builds one on a success path, so it
// runs that host work through `_genoQuietly`, with stack capture off. The work
// must not run Geno code, whose failures need their stacks. An error the
// builtin rethrows as a real failure (a collection limit) gets a stack again
// from `_genoRestack`, captured where it is rethrown.
function _genoQuietly(work) {
    const _genoSavedStackLimit = Error.stackTraceLimit;
    Error.stackTraceLimit = 0;
    try {
        return work();
    } finally {
        Error.stackTraceLimit = _genoSavedStackLimit;
    }
}

function _genoRestack(error) {
    if (error instanceof Error && typeof Error.captureStackTrace === "function") {
        Error.captureStackTrace(error, _genoRestack);
    }
    return error;
}

// =============================================================================
// Runtime Failure Reports
// =============================================================================

// Proposal 0018. A Node entry build defines `_GENO_TRACE`, a table that maps
// host lines back to Geno source (geno/runtime_report.py documents the
// records), and `_genoTraceAnchor`, whose definition line is the table's host
// line 0. Only the entry path calls `_genoInstallReporter`, before `main`, so
// importing an ES module build changes no process-wide setting. When a
// failure escapes `main`, or an Async nothing awaits rejects,
// `_genoReportUncaught` prints the Geno report and ends the process at once.
// Mapping reads V8's structured call sites (or, when the error's stack was
// already formatted, its text) and the table, which it treats as untrusted
// data: anything malformed throws, and the report is then the message line
// alone. These copies of geno/runtime_report.py's constants and text layout
// keep compiled output standalone; geno/tests/test_runtime_report_parity.py
// pins that they agree.

const _GENO_STACK_HEAD = 10;
const _GENO_STACK_TAIL = 10;
const _GENO_STACK_HEADER = "Stack trace (most recent call last):";
const _GENO_TRACE_AWAIT_KEY = "<await>";
const _GENO_TRACE_CALL_KEY = "<call>";
const _GENO_HOST_TRACEBACK_HEADER = "Host traceback (GENO_TRACEBACK=host):";
const _GENO_TRACE_INTEGER = /^-?[0-9]+$/;

// Undo the trace table's escaping of one text field.
function _genoTraceText(field) {
    if (!field.includes("\\")) return field;
    let _grText = "";
    for (let index = 0; index < field.length; index += 1) {
        const _grChar = field[index];
        if (_grChar === "\\" && index + 1 < field.length) {
            const _grEscaped = field[index + 1];
            _grText += _grEscaped === "t" ? "\t" : _grEscaped === "n" ? "\n" : _grEscaped;
            index += 1;
        } else {
            _grText += _grChar;
        }
    }
    return _grText;
}

function _genoTraceInteger(field) {
    if (!_GENO_TRACE_INTEGER.test(field)) throw new Error("malformed runtime trace number");
    return _GENO_NUMBER(field);
}

// Parse a version-1 trace table; throws when it is malformed.
function _genoParseTrace(table) {
    if (typeof table !== "string") throw new Error("unsupported runtime trace table");
    const _grRecords = table.split("\n");
    if (_grRecords[0] !== "G\t1") throw new Error("unsupported runtime trace table");
    const _grFiles = new _GENO_MAP();
    const _grFunctions = [];
    const _grStatements = new _GENO_MAP();
    const _grMarks = [];
    const _grCandidates = new _GENO_MAP();
    let _grEnd = null;
    for (let index = 1; index < _grRecords.length; index += 1) {
        const _grFields = _grRecords[index].split("\t");
        const _grKind = _grFields[0];
        if (_grKind === "F" && _grFields.length === 3) {
            _grFiles.set(_genoTraceInteger(_grFields[1]), _genoTraceText(_grFields[2]));
        } else if (_grKind === "D" && _grFields.length === 5) {
            _grFunctions.push([
                _genoTraceInteger(_grFields[1]),
                _genoTraceInteger(_grFields[2]),
                _genoTraceText(_grFields[3]),
                _genoTraceText(_grFields[4]),
            ]);
        } else if (_grKind === "T" && _grFields.length === 5) {
            const _grFileIndex = _genoTraceInteger(_grFields[2]);
            if (!_grFiles.has(_grFileIndex)) throw new Error("malformed runtime trace record");
            _grStatements.set(_genoTraceInteger(_grFields[1]), [
                _grFiles.get(_grFileIndex),
                _genoTraceInteger(_grFields[3]),
                _genoTraceInteger(_grFields[4]),
            ]);
        } else if (_grKind === "S" && _grFields.length === 3) {
            _grMarks.push([_genoTraceInteger(_grFields[1]), _genoTraceInteger(_grFields[2])]);
        } else if (_grKind === "C" && _grFields.length === 5) {
            const _grStatementId = _genoTraceInteger(_grFields[1]);
            if (!_grCandidates.has(_grStatementId)) _grCandidates.set(_grStatementId, []);
            _grCandidates.get(_grStatementId).push([
                _genoTraceText(_grFields[2]),
                _genoTraceInteger(_grFields[3]),
                _genoTraceInteger(_grFields[4]),
            ]);
        } else if (_grKind === "E" && _grFields.length === 2) {
            _grEnd = _genoTraceInteger(_grFields[1]);
        } else {
            throw new Error("malformed runtime trace record");
        }
    }
    if (_grEnd === null) throw new Error("runtime trace table has no end record");
    return [_grFunctions, _grStatements, _grMarks, _grCandidates, _grEnd];
}

// The innermost function range containing host `line`, if any.
function _genoTraceFunction(functions, line) {
    let _grFound = null;
    for (const _grRange of functions) {
        if (_grRange[0] <= line && line < _grRange[1] && (_grFound === null || _grRange[0] >= _grFound[0])) {
            _grFound = _grRange;
        }
    }
    return _grFound;
}

// The statement host `line` belongs to (-1: none).
function _genoTraceStatement(marks, line) {
    let _grLow = 0;
    let _grHigh = marks.length;
    while (_grLow < _grHigh) {
        const _grMiddle = (_grLow + _grHigh) >> 1;
        if (marks[_grMiddle][0] <= line) _grLow = _grMiddle + 1;
        else _grHigh = _grMiddle;
    }
    return _grLow ? marks[_grLow - 1][1] : -1;
}

// The one position all of `sites` share, or null.
function _genoTraceSite(path, sites) {
    if (!sites.length) return null;
    for (const _grSite of sites) {
        if (_grSite[1] !== sites[0][1] || _grSite[2] !== sites[0][2]) return null;
    }
    return [path, sites[0][1], sites[0][2]];
}

// Where execution was in `statement`: a call site, or its start. A position
// is chosen only when exactly one site of the statement can have made the
// call: a candidate whose key names the callee, and every call through a
// function value ("<call>") when the callee is something a function value
// holds, a Geno function (one of `functionNames`, the table's host names) or
// a builtin. Runtime helpers, prelude names that start with "_" and that no
// Geno function has, are never function values (no builtin name starts with
// "_"). Several possible sites leave the statement's start.
function _genoTracePosition(statement, sites, key, direct, functionNames) {
    if (statement === undefined) return null;
    if (key !== null) {
        const _grMatches = sites.filter((site) => site[0] === key);
        const _grCalls = sites.filter((site) => site[0] === _GENO_TRACE_CALL_KEY);
        if (_grMatches.length) {
            // The callee may have been reached through a function value as
            // well as by name.
            const _grPossible = functionNames.has(key) || !key.startsWith("_")
                ? _grMatches.concat(_grCalls)
                : _grMatches;
            const _grSite = _genoTraceSite(statement[0], _grPossible);
            return _grSite === null ? statement : _grSite;
        }
        // A callee no candidate names was reached through a function value
        // (a parameter or a local): the statement's one indirect call.
        const _grIndirect = _genoTraceSite(statement[0], _grCalls);
        if (_grIndirect !== null) return _grIndirect;
    }
    if (direct) {
        // An awaited Async made elsewhere: positioned at the `await`.
        const _grAwaits = sites.filter((site) => site[0] === _GENO_TRACE_AWAIT_KEY);
        if (_grAwaits.length === 1) return [statement[0], _grAwaits[0][1], _grAwaits[0][2]];
    }
    return statement;
}

// One frame of a formatted V8 stack line ("    at name (file:line:col)").
function _genoParseStackLine(text) {
    const _grAt = /^\s*at (.*)$/.exec(text);
    if (_grAt === null) return null;
    let _grName = null;
    let _grWhere = _grAt[1];
    const _grCall = /^(.*?) \((.*)\)$/.exec(_grWhere);
    if (_grCall !== null) {
        _grName = _grCall[1].replace(/^(?:async |new )/, "").replace(/ \[as [^\]]*\]$/, "");
        _grName = _grName.slice(_grName.lastIndexOf(".") + 1);
        _grWhere = _grCall[2];
    }
    const _grPlace = /^(.*):([0-9]+):([0-9]+)$/.exec(_grWhere);
    return {
        name: _grName,
        file: _grPlace === null ? null : _grPlace[1],
        line: _grPlace === null ? null : _GENO_NUMBER(_grPlace[2]),
        enclosing: null,
    };
}

// The frames of `error`'s stack, innermost first, as {name, file, line,
// enclosing} records: from V8's structured call sites when the stack has not
// been formatted yet (V8 formats it lazily, on first access, through
// Error.prepareStackTrace, which this temporarily replaces; under
// `node --enable-source-maps` that also bypasses Node's rewriting), else
// parsed from its text, whose first lines are the error's own message.
function _genoStackRecords(error) {
    if (error === null || (typeof error !== "object" && typeof error !== "function")) return [];
    const _grPrevious = Error.prepareStackTrace;
    let _grStack;
    try {
        Error.prepareStackTrace = (_unused, callSites) => callSites;
        _grStack = error.stack;
    } finally {
        Error.prepareStackTrace = _grPrevious;
    }
    if (Array.isArray(_grStack)) {
        return _grStack.map((site) => ({
            name: site.getFunctionName(),
            file: site.getFileName(),
            line: site.getLineNumber(),
            enclosing: typeof site.getEnclosingLineNumber === "function"
                ? site.getEnclosingLineNumber()
                : null,
        }));
    }
    if (typeof _grStack !== "string") return [];
    let _grFrames = _grStack;
    const _grHead = _GENO_STRING(error);
    if (_grFrames.startsWith(_grHead)) _grFrames = _grFrames.slice(_grHead.length);
    return _grFrames.split("\n").map(_genoParseStackLine).filter((record) => record !== null);
}

// Map `error`'s stack through the trace `table` (proposal 0018). Returns
// [frames, omitted, location]: the Geno frames outermost first, each
// [name, position] with position a [path, line, column] array or null,
// bounded to the first _GENO_STACK_HEAD and the last _GENO_STACK_TAIL frames
// with `omitted` frames left out between them; and the failure location,
// the innermost frame's position.
//
// A frame is program code when its file is the anchor's and its line lies
// inside a Geno function's range; prelude frames lie before the anchor and
// the entry code after the table's end. Of those body frames, a Geno frame
// is one whose function is the one the range names (its name, and its
// definition line when V8 reports it); arrows, IIFEs and the ensures body
// helper are transparent. Frame i is positioned where its last body frame
// before frame i+1 was: at the candidate site of the callee it was calling
// there, or at the start of the statement.
function _genoFailureReport(error, table, anchor) {
    const [functions, statements, marks, candidates, end] = _genoParseTrace(table);
    const _grAnchorSite = _genoStackRecords(anchor())[0];
    if (_grAnchorSite === undefined || !_GENO_NUMBER.isInteger(_grAnchorSite.line)) {
        throw new Error("no runtime trace anchor");
    }
    const _grBase = _grAnchorSite.line;
    // Each body frame: its host line, function name, the callee it was
    // calling (undefined: none that is not program code), range and
    // definition line.
    const _grBody = [];
    let _grPreviousWasBody = false;
    for (const _grSite of _genoStackRecords(error).reverse()) {
        let _grOwner = null;
        const _grLine = _GENO_NUMBER.isInteger(_grSite.line) ? _grSite.line - _grBase : -1;
        if (_grSite.file === _grAnchorSite.file && _grSite.file !== null && 0 <= _grLine && _grLine < end) {
            _grOwner = _genoTraceFunction(functions, _grLine);
        }
        if (_grOwner !== null) {
            _grBody.push({
                line: _grLine,
                name: _grSite.name,
                callee: undefined,
                owner: _grOwner,
                enclosing: _GENO_NUMBER.isInteger(_grSite.enclosing) ? _grSite.enclosing - _grBase : null,
            });
            _grPreviousWasBody = true;
        } else {
            if (_grPreviousWasBody) _grBody[_grBody.length - 1].callee = _grSite.name;
            _grPreviousWasBody = false;
        }
    }
    const _grGeno = [];
    _grBody.forEach((entry, index) => {
        if (entry.owner[2] === entry.name && (entry.enclosing === null || entry.enclosing === entry.owner[0])) {
            _grGeno.push(index);
        }
    });
    const _grFunctionNames = new _GENO_SET(functions.map((range) => range[2]));
    const _grFrames = [];
    for (let number = 0; number < _grGeno.length; number += 1) {
        let _grEntry;
        let _grDirect = false;
        let _grKey;
        if (number + 1 < _grGeno.length) {
            _grEntry = _grBody[_grGeno[number + 1] - 1];
            _grDirect = _grEntry.callee === undefined;
            _grKey = _grDirect ? _grBody[_grGeno[number + 1]].name : _grEntry.callee;
        } else {
            _grEntry = _grBody[_grBody.length - 1];
            _grKey = _grEntry.callee;
        }
        const _grStatementId = _genoTraceStatement(marks, _grEntry.line);
        _grFrames.push([
            _grBody[_grGeno[number]].owner[3],
            _genoTracePosition(
                statements.get(_grStatementId),
                candidates.get(_grStatementId) || [],
                _grKey === undefined ? null : _grKey,
                _grDirect,
                _grFunctionNames,
            ),
        ]);
    }
    const _grLocation = _grFrames.length ? _grFrames[_grFrames.length - 1][1] : null;
    const _grTotal = _grFrames.length;
    if (_grTotal <= _GENO_STACK_HEAD + _GENO_STACK_TAIL) return [_grFrames, 0, _grLocation];
    return [
        _grFrames.slice(0, _GENO_STACK_HEAD).concat(_grFrames.slice(_grTotal - _GENO_STACK_TAIL)),
        _grTotal - _GENO_STACK_HEAD - _GENO_STACK_TAIL,
        _grLocation,
    ];
}

// The frame block of a runtime report, as geno/runtime_report.py renders it.
function _genoReportLines(frames, omitted, location) {
    const _grLines = [];
    if (frames.length) {
        _grLines.push(_GENO_STACK_HEADER);
        for (const [name, position] of frames) {
            _grLines.push(position === null ? "  in " + name : "  " + position.join(":") + " in " + name);
        }
        if (omitted > 0) {
            _grLines.splice(
                1 + _GENO_MATH.min(_GENO_STACK_HEAD, frames.length),
                0,
                "  ... " + omitted + (omitted === 1 ? " frame" : " frames") + " omitted ...",
            );
        }
    } else if (location !== null) {
        _grLines.push("  at " + location.join(":"));
    }
    return _grLines;
}

// An uncaught failure's message: the Python worker's rule for compiled code
// (a plain Error, or a contract violation, shows its message; any other
// error type is named before it). Running out of host stack has one text on
// every backend.
function _genoUncaughtMessage(error) {
    if (_isStackOverflow(error)) return "Maximum recursion depth exceeded. Check for infinite recursion.";
    if (error instanceof Error) {
        const _grDetail = _GENO_STRING(error.message) || error.name;
        if (error.name === "Error" || error.name === "_GenoContractViolation") return _grDetail;
        return error.name + ": " + _grDetail;
    }
    return _GENO_STRING(error);
}

// The host stack of `error`, as V8 formats it (GENO_TRACEBACK=host).
function _genoHostTraceback(error) {
    try {
        const _grHostStack = error !== null && typeof error === "object" ? error.stack : undefined;
        if (typeof _grHostStack === "string") return _grHostStack;
        if (Array.isArray(_grHostStack)) {
            return [_GENO_STRING(error)]
                .concat(_grHostStack.map((site) => "    at " + _GENO_STRING(site)))
                .join("\n");
        }
    } catch (_unused) {
        // Fall through to the error's own text.
    }
    return _GENO_STRING(error);
}

// Print the Geno report of a failure that escaped `main` and end the process
// with status 1 at once, so no pending asynchronous work runs after it (the
// interpreter and compiled Python never run an Async nothing awaits). The
// entry path made stdout and stderr blocking, so the output printed before
// the failure and the report are complete when the process ends. When the
// table or the mapping fails, the report is the message line alone, never a
// host traceback unless GENO_TRACEBACK=host asks for one.
function _genoReportUncaught(error, table, anchor) {
    let _grMessage;
    try {
        _grMessage = _genoUncaughtMessage(error);
    } catch (_unused) {
        _grMessage = "Error";
    }
    let _grReport;
    try {
        _grReport = _genoReportLines(..._genoFailureReport(error, table, anchor));
    } catch (_unused) {
        _grReport = [];
    }
    _grReport.push("Runtime Error: " + _grMessage);
    if (process.env.GENO_TRACEBACK === "host") {
        _grReport.push(_GENO_HOST_TRACEBACK_HEADER, _genoHostTraceback(error));
    }
    process.stderr.write(_grReport.join("\n") + "\n");
    process.exit(1);
}

// When Node has no work left and an async `main` is still running, it waits
// for an Async that waits for itself (or for a host promise that nothing
// settles). Node would exit with status 0 as if the program had ended.
let _genoMainRunning = false;

// The entry path's process-wide settings (never made when an ES module
// build is imported): an unlimited stack trace limit, since V8 keeps only
// the innermost frames of a deeper stack and a report shows the outermost
// too; the reporter for an Async that rejects with nothing awaiting it; and
// blocking writes to stdout and stderr when they are pipes, as compiled
// Python and the interpreter have. The reporter ends the process at once,
// which would drop anything still queued for a slow or full pipe: what a
// program printed before failing, or the report itself. A blocking write
// returns once the pipe has taken it, so nothing is queued at the exit
// (files and POSIX terminals are written synchronously already). It is set
// before `main` runs, because libuv keeps no order between writes queued
// before and after the mode changes. None of these is restored: errors
// raised later by asynchronous work still need them, and the entry path
// owns the process.
function _genoInstallReporter(table, anchor) {
    _genoOwnsProcess = true;
    Error.stackTraceLimit = Infinity;
    for (const _grStream of [process.stdout, process.stderr]) {
        const _grHandle = _grStream === undefined || _grStream === null ? undefined : _grStream._handle;
        if (_grHandle !== undefined && _grHandle !== null && typeof _grHandle.setBlocking === "function") {
            try {
                _grHandle.setBlocking(true);
            } catch (_unused) {
                // A handle that cannot block keeps Node's default.
            }
        }
    }
    process.on("unhandledRejection", (reason) => _genoReportUncaught(reason, table, anchor));
    process.on("beforeExit", () => {
        if (!_genoMainRunning) return;
        const _grError = new Error("main awaits an Async value that cannot finish");
        _genoReportUncaught(_grError, table, anchor);
    });
}

// =============================================================================
// Map Operations
// =============================================================================

function map_insert(m, key, value) {
    if (_mapFindKey(m, key) === _MAP_MISSING) {
        _checkCollectionKind("Map", m.size + 1);
    }
    const result = _mapClone(m);
    _mapSet(result, key, value);
    return result;
}

function map_size(m) {
    return m.size;
}

function map_is_empty(m) { return m.size === 0; }

function map_get_or(m, key, fallback) {
    const value = _mapGetValue(m, key);
    return value === _MAP_MISSING ? fallback : value;
}

function map_contains_key(m, key) {
    return _mapFindKey(m, key) !== _MAP_MISSING;
}

function map_remove(m, key) {
    const result = _mapClone(m);
    _mapDelete(result, key);
    return result;
}

function map_keys(m) {
    _checkCollectionKind("List", m.size);
    return Array.from(m.keys());
}

function map_values(m) {
    _checkCollectionKind("List", m.size);
    return Array.from(m.values());
}

function map_get(m, key) {
    const value = _mapGetValue(m, key);
    return value === _MAP_MISSING ? None_ : Some(value);
}

// =============================================================================
// IO
// =============================================================================

// Whether this is a Node entry build, run as the process: its entry path sets it.
let _genoOwnsProcess = false;

// Print a line of the program's output. `console.log` ignores a failed write,
// so a program that owns the process looks for one and ends: quietly when the
// reader of stdout went away (`node app.js | head`), as compiled Python and
// other Unix tools do.
function _genoWriteOutput(text) {
    console.log(text);
    const error = _genoOwnsProcess ? process.stdout.errored : null;
    if (error) {
        if (error.code !== "EPIPE") {
            process.stderr.write(`Error: cannot write output: ${error.message}\n`);
        }
        process.exit(1);
    }
}

function print_(value, shape = null) {
    _requireCap("print", "print");
    const text = _formatValue(value, shape, true);
    _requireUtf8Text("print", text);
    _genoWriteOutput(text);
}

// =============================================================================
// Clock / Random
// =============================================================================

function clock_now() {
    _requireCap("clock", "clock_now");
    return _requireSafeJsInt(_GENO_MATH.floor(_GENO_DATE.now() / 1000), "clock_now result");
}
function random_int(lo, hi) {
    _requireCap("random", "random_int");
    const min = _requireSafeJsInt(lo, "random_int lower bound");
    const max = _requireSafeJsInt(hi, "random_int upper bound");
    if (min > max) throw new Error("random_int: lower bound must be <= upper bound");
    const span = _fromSafeJsBigInt(
        _toSafeJsBigInt(max, "random_int upper bound")
        - _toSafeJsBigInt(min, "random_int lower bound")
        + 1n,
        "random_int span",
    );
    return _requireSafeJsInt(
        _GENO_MATH.floor(_GENO_MATH.random() * span) + min,
        "random_int result",
    );
}
function random_float() {
    _requireCap("random", "random_float");
    return _GENO_MATH.random();
}

// =============================================================================
// Array Helpers
// =============================================================================

function array_fill(arr, value) {
    if (!(arr instanceof GenoArray)) throw new Error("array_fill expects array");
    for (let i = 0; i < arr.length; i += 1) arr._elements[i] = _deepCopy(value);
    return null;
}

function array_copy(arr) {
    if (!(arr instanceof GenoArray)) throw new Error("array_copy expects array");
    return new GenoArray(arr._elements.map(_deepCopy));
}

// =============================================================================
// Graphics (App Mode)
// =============================================================================

function clear_screen(color) {
    if (typeof _geno_ctx !== 'undefined') {
        _geno_ctx.fillStyle = color;
        _geno_ctx.fillRect(0, 0, _geno_canvas.width, _geno_canvas.height);
    }
    return null;
}

function draw_rect(x, y, w, h, color) {
    if (typeof _geno_ctx !== 'undefined') {
        _geno_ctx.fillStyle = color;
        _geno_ctx.fillRect(x, y, w, h);
    }
    return null;
}

function draw_rect_outline(x, y, w, h, color) {
    if (typeof _geno_ctx !== 'undefined') {
        _geno_ctx.strokeStyle = color;
        _geno_ctx.strokeRect(x, y, w, h);
    }
    return null;
}

function draw_circle(x, y, radius, color) {
    if (typeof _geno_ctx !== 'undefined') {
        _geno_ctx.fillStyle = color;
        _geno_ctx.beginPath();
        _geno_ctx.arc(x, y, radius, 0, 2 * _GENO_MATH.PI);
        _geno_ctx.fill();
    }
    return null;
}

function draw_line(x1, y1, x2, y2, color) {
    if (typeof _geno_ctx !== 'undefined') {
        _geno_ctx.strokeStyle = color;
        _geno_ctx.beginPath();
        _geno_ctx.moveTo(x1, y1);
        _geno_ctx.lineTo(x2, y2);
        _geno_ctx.stroke();
    }
    return null;
}

function draw_text(text, x, y, size, color) {
    if (typeof _geno_ctx !== 'undefined') {
        _geno_ctx.fillStyle = color;
        _geno_ctx.font = size + 'px monospace';
        _geno_ctx.fillText(text, x, y);
    }
    return null;
}

function screen_width() {
    const width = typeof _geno_canvas !== 'undefined' ? _geno_canvas.width : 800;
    return _requireSafeJsInt(width, "screen_width result");
}

function screen_height() {
    const height = typeof _geno_canvas !== 'undefined' ? _geno_canvas.height : 600;
    return _requireSafeJsInt(height, "screen_height result");
}

// =============================================================================
// Input (App Mode)
// =============================================================================

const _geno_keys_down = new _GENO_SET();
const _geno_keys_pressed = new _GENO_SET();

if (typeof document !== 'undefined') {
    document.addEventListener('keydown', function(e) {
        _geno_keys_down.add(e.key);
        _geno_keys_pressed.add(e.key);
        e.preventDefault();
    });
    document.addEventListener('keyup', function(e) {
        _geno_keys_down.delete(e.key);
    });
    // A key released while the page is unfocused never delivers its `keyup`
    // here, so held state would survive the switch and resume stale movement
    // when the player returns. Drop it whenever focus or visibility is lost.
    document.addEventListener('visibilitychange', function() {
        if (document.hidden) {
            _geno_keys_down.clear();
            _geno_keys_pressed.clear();
        }
    });
}

if (typeof window !== 'undefined') {
    window.addEventListener('blur', function() {
        _geno_keys_down.clear();
        _geno_keys_pressed.clear();
    });
    // `pagehide` covers mobile/bfcache transitions that never fire `blur`.
    window.addEventListener('pagehide', function() {
        _geno_keys_down.clear();
        _geno_keys_pressed.clear();
    });
}

function is_key_down(key) {
    return _geno_keys_down.has(key);
}

function is_key_pressed(key) {
    return _geno_keys_pressed.has(key);
}

function _geno_clear_pressed_keys() {
    _geno_keys_pressed.clear();
}

// =============================================================================
// Mouse Input (App Mode)
// =============================================================================

let _geno_mouse_x = 0;
let _geno_mouse_y = 0;
let _geno_mouse_down = false;
let _geno_mouse_clicked = false;

if (typeof document !== 'undefined' && typeof _geno_canvas !== 'undefined') {
    _geno_canvas.addEventListener('mousemove', function(e) {
        // The shell scales the canvas with CSS to fit the viewport, so the
        // rendered box and the drawing surface differ. Report logical canvas
        // coordinates regardless: subtract the border, then rescale by the
        // ratio between the two. Both scales are 1 when nothing is scaled.
        const rect = _geno_canvas.getBoundingClientRect();
        const borderX = _geno_canvas.clientLeft || 0;
        const borderY = _geno_canvas.clientTop || 0;
        const shownWidth = _geno_canvas.clientWidth;
        const shownHeight = _geno_canvas.clientHeight;
        const scaleX = shownWidth > 0 ? _geno_canvas.width / shownWidth : 1;
        const scaleY = shownHeight > 0 ? _geno_canvas.height / shownHeight : 1;
        _geno_mouse_x = _GENO_MATH.floor((e.clientX - rect.left - borderX) * scaleX);
        _geno_mouse_y = _GENO_MATH.floor((e.clientY - rect.top - borderY) * scaleY);
    });
    _geno_canvas.addEventListener('mousedown', function(e) {
        _geno_mouse_down = true;
        _geno_mouse_clicked = true;
    });
    _geno_canvas.addEventListener('mouseup', function(e) {
        _geno_mouse_down = false;
    });
    // As with keys: a button released off-page never reports `mouseup` here,
    // which would leave the app dragging or firing after focus returns.
    document.addEventListener('visibilitychange', function() {
        if (document.hidden) {
            _geno_mouse_down = false;
            _geno_mouse_clicked = false;
        }
    });
    if (typeof window !== 'undefined') {
        window.addEventListener('blur', function() {
            _geno_mouse_down = false;
            _geno_mouse_clicked = false;
        });
        window.addEventListener('pagehide', function() {
            _geno_mouse_down = false;
            _geno_mouse_clicked = false;
        });
    }
}

function mouse_x() {
    return _requireSafeJsInt(_geno_mouse_x, "mouse_x result");
}

function mouse_y() {
    return _requireSafeJsInt(_geno_mouse_y, "mouse_y result");
}

function is_mouse_down() {
    return _geno_mouse_down;
}

function is_mouse_clicked() {
    return _geno_mouse_clicked;
}

function _geno_clear_mouse_clicked() {
    _geno_mouse_clicked = false;
}

// =============================================================================
// Text Input (App Mode)
// =============================================================================

let _geno_text_buffer = "";

if (typeof document !== 'undefined') {
    document.addEventListener('keydown', function(e) {
        if (e.key === 'Backspace') {
            _geno_text_buffer = _geno_text_buffer.slice(0, -1);
        } else if (e.key.length === 1 && _geno_text_buffer.length < 10000) {
            _geno_text_buffer += e.key;
        }
    });
}

function get_text_input() {
    return _geno_text_buffer;
}

function clear_text_input() {
    _geno_text_buffer = "";
    return null;
}

// =============================================================================
// MutableMap
// =============================================================================

class GenoMutableMap {
    constructor() {
        this._data = new _GENO_MAP();
    }
}

function mutable_map_new() {
    return new GenoMutableMap();
}

function mutable_map_set(m, key, value) {
    if (!(m instanceof GenoMutableMap)) throw new Error("mutable_map_set expects MutableMap");
    _mapSet(m._data, _deepCopy(key), _deepCopy(value), "MutableMap");
    return null;
}

function mutable_map_get(m, key) {
    if (!(m instanceof GenoMutableMap)) throw new Error("mutable_map_get expects MutableMap");
    const value = _mapGetValue(m._data, key);
    return value === _MAP_MISSING ? None_ : Some(value);
}

function mutable_map_contains(m, key) {
    if (!(m instanceof GenoMutableMap)) throw new Error("mutable_map_contains expects MutableMap");
    return _mapFindKey(m._data, key) !== _MAP_MISSING;
}

function mutable_map_delete(m, key) {
    if (!(m instanceof GenoMutableMap)) throw new Error("mutable_map_delete expects MutableMap");
    _mapDelete(m._data, key);
    return null;
}

function mutable_map_is_empty(m) {
    if (!(m instanceof GenoMutableMap)) throw new Error("mutable_map_is_empty expects MutableMap");
    return m._data.size === 0;
}

function mutable_map_size(m) {
    if (!(m instanceof GenoMutableMap)) throw new Error("mutable_map_size expects MutableMap");
    return _requireSafeJsInt(m._data.size, "mutable_map_size result");
}

function mutable_map_keys(m) {
    if (!(m instanceof GenoMutableMap)) throw new Error("mutable_map_keys expects MutableMap");
    return [...m._data.keys()];
}

// =============================================================================
// Vec (Growable List)
// =============================================================================

class GenoVec {
    constructor(elements) {
        this._elements = elements || [];
    }
    get length() { return this._elements.length; }
}

function vec_new() {
    return new GenoVec();
}

function vec_push(v, item) {
    if (!(v instanceof GenoVec)) throw new Error("vec_push expects Vec");
    _checkCollectionKind("Vec", v.length + 1);
    v._elements.push(_deepCopy(item));
    return null;
}

function vec_get(v, index) {
    if (!(v instanceof GenoVec)) throw new Error("vec_get expects Vec");
    if (!_GENO_NUMBER.isInteger(index)) throw new Error("vec_get index must be integer");
    if (index < 0 || index >= v.length) throw new Error("vec_get index " + index + " out of bounds (length " + v.length + ")");
    return v._elements[index];
}

function vec_set(v, index, value) {
    if (!(v instanceof GenoVec)) throw new Error("vec_set expects Vec");
    if (!_GENO_NUMBER.isInteger(index)) throw new Error("vec_set index must be integer");
    if (index < 0 || index >= v.length) throw new Error("vec_set index " + index + " out of bounds (length " + v.length + ")");
    v._elements[index] = _deepCopy(value);
    return null;
}

function vec_length(v) {
    if (!(v instanceof GenoVec)) throw new Error("vec_length expects Vec");
    return _requireSafeJsInt(v.length, "vec_length result");
}

function vec_pop(v) {
    if (!(v instanceof GenoVec)) throw new Error("vec_pop expects Vec");
    if (v.length === 0) return None_;
    return Some(v._elements.pop());
}

function vec_to_list(v) {
    if (!(v instanceof GenoVec)) throw new Error("vec_to_list expects Vec");
    _checkCollectionKind("List", v.length);
    return [...v._elements];
}

function vec_from_list(lst) {
    if (!Array.isArray(lst)) throw new Error("vec_from_list expects list");
    _checkCollectionKind("Vec", lst.length);
    return new GenoVec(lst.map(_deepCopy));
}

// =============================================================================
// Set
// =============================================================================

class GenoSet {
    constructor(data) {
        // _data is a Map keyed by _GENO_JSON.stringify(value) -> original value
        this._data = data || new _GENO_MAP();
    }
    get size() { return this._data.size; }
}

// The canonical text of a hashable value: equal values, and no others, share
// it. Sets `opaque.found`, when given, where the text does not tell values
// apart as _valuesEqual does.
function _setKey(item, opaque = null) {
    try {
        return _GENO_JSON.stringify(item, (_key, value) => _setKeyPart(value, opaque));
    } catch (error) {
        if (!_isStackOverflow(error)) throw error;
        return _deepSetKey(item, opaque);
    }
}

function _setKeyPart(value, opaque) {
    // Unit is `null`, but a function that ends without a `return` yields
    // `undefined`: normalize both to `null` so Set matches `_valuesEqual`.
    // JSON writes inf, -inf and nan as null too: wrap their names.
    if (value === undefined) return null;
    if (typeof value === "number" && !_GENO_NUMBER.isFinite(value)) {
        if (opaque !== null && _GENO_NUMBER.isNaN(value)) opaque.found = true;
        return { float: _GENO_STRING(value) };
    }
    if (opaque !== null && !_hasKeyText(value)) opaque.found = true;
    return value;
}

// What JSON.stringify writes in _setKey, for a value nested deeper than it goes.
function _deepSetKey(item, opaque) {
    let text = "";
    const pending = [["", item]];
    while (pending.length > 0) {
        const [before, raw] = pending.pop();
        text += before;
        if (raw === _MAP_MISSING) continue;
        const value = _setKeyPart(raw, opaque);
        if (value === null || typeof value !== "object") {
            text += typeof value === "function" ? "null" : _GENO_JSON.stringify(value);
            continue;
        }
        const isList = Array.isArray(value);
        text += isList ? "[" : "{";
        const parts = [];
        for (const name of Object.keys(value)) {
            // JSON leaves a function out of an object.
            if (!isList && typeof value[name] === "function") continue;
            const label = isList ? "" : _GENO_JSON.stringify(name) + ":";
            parts.push([(parts.length === 0 ? "" : ",") + label, value[name]]);
        }
        pending.push([isList ? "]" : "}", _MAP_MISSING]);
        while (parts.length > 0) pending.push(parts.pop());
    }
    return text;
}

function _hasKeyText(value) {
    if (value === null || typeof value !== "object") {
        return typeof value !== "function" && typeof value !== "bigint";
    }
    return Array.isArray(value) || isConstructor(value) || value instanceof globalThis.Uint8Array;
}

function set_new() {
    return new GenoSet();
}

function set_from_list(lst) {
    if (!Array.isArray(lst)) throw new Error("set_from_list expects list");
    const data = new _GENO_MAP();
    for (const item of lst) {
        // Of equal elements the first is kept, so 0.0 is not replaced by -0.0.
        const key = _setKey(item);
        if (data.has(key)) continue;
        _checkCollectionKind("Set", data.size + 1);
        data.set(key, _deepCopy(item));
    }
    return new GenoSet(data);
}

function set_add(s, item) {
    if (!(s instanceof GenoSet)) throw new Error("set_add expects Set");
    const key = _setKey(item);
    if (!s._data.has(key)) {
        _checkCollectionKind("Set", s._data.size + 1);
        s._data.set(key, _deepCopy(item));
    }
    return null;
}

function set_remove(s, item) {
    if (!(s instanceof GenoSet)) throw new Error("set_remove expects Set");
    s._data.delete(_setKey(item));
    return null;
}

function set_contains(s, item) {
    if (!(s instanceof GenoSet)) throw new Error("set_contains expects Set");
    return s._data.has(_setKey(item));
}

function set_is_empty(s) {
    if (!(s instanceof GenoSet)) throw new Error("set_is_empty expects Set");
    return s.size === 0;
}

function set_size(s) {
    if (!(s instanceof GenoSet)) throw new Error("set_size expects Set");
    return _requireSafeJsInt(s.size, "set_size result");
}

function set_to_list(s) {
    if (!(s instanceof GenoSet)) throw new Error("set_to_list expects Set");
    _checkCollectionKind("List", s._data.size);
    return [...s._data.values()].sort(_compareGenoValues);
}

function set_union(a, b) {
    if (!(a instanceof GenoSet) || !(b instanceof GenoSet)) throw new Error("set_union expects two Sets");
    let expected = a._data.size;
    for (const key of b._data.keys()) {
        if (!a._data.has(key)) expected += 1;
    }
    _checkCollectionKind("Set", expected);
    const result = new _GENO_MAP(a._data);
    for (const [k, v] of b._data) {
        if (!result.has(k)) result.set(k, v);
    }
    return new GenoSet(result);
}

function set_intersection(a, b) {
    if (!(a instanceof GenoSet) || !(b instanceof GenoSet)) throw new Error("set_intersection expects two Sets");
    const result = new _GENO_MAP();
    for (const [k, v] of a._data) {
        if (b._data.has(k)) result.set(k, v);
    }
    return new GenoSet(result);
}

// =============================================================================
// Clock Builtins
// =============================================================================

// Directives supported by the narrow clock/datetime format/parse contract.
// Mirrors Python's `_CLOCK_DIRECTIVES` in builtins.py and _runtime_support.py.
const _CLOCK_DIRECTIVES = new Set(['Y', 'm', 'd', 'H', 'M', 'S', '%']);

function _validateClockFmt(funcName, fmt) {
    if (typeof fmt !== 'string') {
        throw new Error(funcName + ": fmt must be a string");
    }
    const n = fmt.length;
    let i = 0;
    while (i < n) {
        if (fmt[i] === '%') {
            if (i + 1 >= n) {
                throw new Error(funcName + ": trailing '%' with no directive in format string");
            }
            const nxt = fmt[i + 1];
            if (!_CLOCK_DIRECTIVES.has(nxt)) {
                throw new Error(
                    funcName + ": unsupported format directive '%" + nxt +
                    "' (supported: %Y %m %d %H %M %S %%)"
                );
            }
            i += 2;
        } else {
            i++;
        }
    }
}

// Each directive names one field of the parsed time, so it may occur once.
function _rejectRepeatedClockDirective(fmt) {
    const seen = new _GENO_SET();
    for (let i = 0; i < fmt.length; i++) {
        if (fmt[i] !== '%') continue;
        const directive = fmt[++i];
        if (directive !== '%' && seen.has(directive)) {
            throw new Error(
                "clock_parse: directive '%" + directive +
                "' appears more than once in format string"
            );
        }
        seen.add(directive);
    }
}

// The first second of the year 10000.
const _CLOCK_FORMAT_END = 253402300800;

function _isValidUtcParts(y, mo, d, h, mi, s) {
    if (y < 1 || y > 9999) return false;
    if (mo < 1 || mo > 12) return false;
    if (h < 0 || h > 23) return false;
    if (mi < 0 || mi > 59) return false;
    if (s < 0 || s > 59) return false;
    const leap = y % 4 === 0 && (y % 100 !== 0 || y % 400 === 0);
    const mdays = [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
    return d >= 1 && d <= mdays[mo - 1];
}

function clock_format(timestamp, fmt) {
    _requireCap("clock", "clock_format");
    if (typeof timestamp !== 'number') {
        throw new Error("clock_format: timestamp must be a number");
    }
    if (timestamp < 0) {
        throw new Error("clock_format: negative timestamps (pre-1970) are not supported");
    }
    if (!(timestamp < _CLOCK_FORMAT_END)) {  // nan too
        throw new Error("clock_format: timestamp must be finite and before the year 10000");
    }
    _validateClockFmt("clock_format", fmt);
    const d = new _GENO_DATE(_GENO_MATH.floor(timestamp) * 1000);
    const pad = (n, w) => _GENO_STRING(n).padStart(w || 2, '0');
    // Handle %% (literal percent) via sentinel to avoid double-replacement
    const sentinel = '\x00PCT\x00';
    const result = fmt
        .split('%%').join(sentinel)
        .split('%Y').join(pad(d.getUTCFullYear(), 4))
        .split('%m').join(pad(d.getUTCMonth() + 1))
        .split('%d').join(pad(d.getUTCDate()))
        .split('%H').join(pad(d.getUTCHours()))
        .split('%M').join(pad(d.getUTCMinutes()))
        .split('%S').join(pad(d.getUTCSeconds()))
        .split(sentinel).join('%');
    _checkStringResultSize("clock_format", _stringLength(result));
    return result;
}

function clock_parse(text, fmt) {
    _requireCap("clock", "clock_parse");
    if (typeof text !== 'string') {
        throw new Error("clock_parse: text must be a string");
    }
    _validateClockFmt("clock_parse", fmt);
    _rejectRepeatedClockDirective(fmt);
    // Build regex: replace directives with capture groups, escape the rest
    const directives = {'%Y':'(?<Y>\\d{4})','%m':'(?<m>\\d{2})','%d':'(?<d>\\d{2})',
                        '%H':'(?<H>\\d{2})','%M':'(?<M>\\d{2})','%S':'(?<S>\\d{2})'};
    let pattern = '';
    for (let i = 0; i < fmt.length; i++) {
        const two = fmt.slice(i, i + 2);
        if (two === '%%') { pattern += '%'; i++; }
        else if (directives[two]) { pattern += directives[two]; i++; }
        else { pattern += fmt[i].replace(/[.*+?^${}()|[\]\\]/g, '\\$&'); }
    }
    try {
        const m = text.match(new RegExp('^' + pattern + '$'));
        if (!m) return None_;
        const g = m.groups || {};
        const y = parseInt(g.Y || '1970', 10);
        const mo = parseInt(g.m || '1', 10);
        const d = parseInt(g.d || '1', 10);
        const h = parseInt(g.H || '0', 10);
        const mi = parseInt(g.M || '0', 10);
        const s = parseInt(g.S || '0', 10);
        if (!_isValidUtcParts(y, mo, d, h, mi, s)) return None_;
        const dt = new _GENO_DATE(_GENO_DATE.UTC(
            y, mo - 1, d, h, mi, s
        ));
        if (y >= 1 && y <= 99) dt.setUTCFullYear(y);
        return Some(dt.getTime() / 1000);
    } catch (e) {
        return None_;
    }
}

function clock_elapsed(start, end_time) {
    _requireCap("clock", "clock_elapsed");
    return end_time - start;
}

// =============================================================================
// Capability Parsing (for standalone compiled output)
// =============================================================================

function _capsFromList(values) {
    const caps = new _GENO_SET();
    if (!Array.isArray(values)) return caps;
    values.forEach(value => {
        if (typeof value === "string" && value.length > 0) caps.add(value);
    });
    return caps;
}

// The names --cap takes (geno/capabilities.py KNOWN_CAPABILITIES; a test pins it).
const _GENO_CAPABILITY_NAMES = [
    "clock", "env", "ffi", "fs", "http", "print", "process", "random", "regex", "serve", "stdin",
];

// The capability names a standalone program is given, and what it ignores.
// Everything after the `--` separator is untrusted program input (it is
// exactly what cli_args() returns), so it must never grant a capability to
// its own host.
function _genoReadOptions(argv) {
    const names = [];
    const ignored = [];
    for (let i = 2; i < argv.length; i++) {
        if (argv[i] === "--") break;
        let value = null;
        if (argv[i].startsWith("--cap=")) {
            value = argv[i].slice("--cap=".length);
        } else if (argv[i] === "--cap" && i + 1 < argv.length && argv[i + 1] !== "--") {
            i += 1;
            value = argv[i];
        }
        if (value === null) ignored.push(argv[i]);
        else names.push(...value.split(",").map(name => name.trim()).filter(name => name !== ""));
    }
    return [names, ignored];
}

const _GENO_CAPS = (function() {
    try {
        if (
            typeof globalThis !== "undefined"
            && Array.isArray(globalThis.__GENO_CAPS)
        ) {
            return _capsFromList(globalThis.__GENO_CAPS);
        }
        if (typeof process === "undefined" || !process.argv) return new _GENO_SET();
        return new _GENO_SET(_genoReadOptions(process.argv)[0]);
    } catch (e) {
        return new _GENO_SET();
    }
})();

// Whether the grant came from this script's own --cap flags; only then is
// "pass --cap" advice true (hosts that set __GENO_CAPS decide grants).
const _GENO_CAPS_FROM_ARGV = !(
    typeof globalThis !== "undefined" && Array.isArray(globalThis.__GENO_CAPS)
) && typeof process !== "undefined" && !!process.argv;

// Report the arguments a standalone program cannot use, before `main`.
function _genoCheckArguments() {
    if (!_GENO_CAPS_FROM_ARGV) return;
    const [names, ignored] = _genoReadOptions(process.argv);
    const unknown = names.find(name => !_GENO_CAPABILITY_NAMES.includes(name));
    let message = null;
    if (unknown !== undefined) {
        message = "Unknown capability '" + unknown + "'. Valid capabilities: "
            + _GENO_CAPABILITY_NAMES.join(", ") + ".";
    } else if (ignored.includes("--cap")) {
        message = "--cap needs a capability name, as in --cap print";
    }
    if (message !== null) {
        process.stderr.write("Error: " + message + "\n");
        process.exit(2);
    }
    if (ignored.length > 0) {
        process.stderr.write(
            "Warning: ignored " + ignored.map(argument => "'" + argument + "'").join(", ")
            + ". The program's own arguments go after '--', and its only option is --cap NAME.\n"
        );
    }
}

// The variables that the host lets the program read, or null for all of them.
const _GENO_ENV_NAMES =
    typeof globalThis !== "undefined" && Array.isArray(globalThis.__GENO_ENV_NAMES)
        ? _capsFromList(globalThis.__GENO_ENV_NAMES)
        : null;

function _requireEnvName(builtinName, name) {
    if (_GENO_ENV_NAMES !== null && !_GENO_ENV_NAMES.has(name)) {
        // Same wording as geno.isolated_host.env_policy_denied_message.
        throw new Error(builtinName + ": environment variable '" + name + "' is not allowed by the host env policy");
    }
}

function _requireCap(capName, builtinName) {
    if (!_GENO_CAPS.has(capName)) {
        // Same wording as geno.capabilities.capability_denied_message.
        let message = "Capability denied: '" + builtinName + "' requires the '" + capName + "' capability";
        if (_GENO_CAPS_FROM_ARGV) message += "; pass '--cap " + capName + "' to grant it";
        throw new Error(message);
    }
}

function _minimalProcessEnv() {
    if (typeof process === "undefined" || !process.env) return {};
    const env = {};
    for (const key of [
        "PATH",
        "Path",
        "SystemRoot",
        "SYSTEMROOT",
        "WINDIR",
        "windir",
        "COMSPEC",
        "ComSpec",
        "PATHEXT",
    ]) {
        if (process.env[key] !== undefined) {
            env[key] = process.env[key];
        }
    }
    return env;
}

function _processEnv() {
    if (_GENO_CAPS.has("env")) return process.env;
    return _minimalProcessEnv();
}

// =============================================================================
// Bytes Operations (always available, immutable binary data)
// =============================================================================

const _BYTES_HEX_RE = /^[0-9a-fA-F]*$/;
const _BYTES_B64_RE = /^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$/;
const _BYTES_B64_ALPHA = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const _BYTES_B64_TABLE = (() => {
    const table = Object.create(null);
    for (let i = 0; i < _BYTES_B64_ALPHA.length; i++) {
        table[_BYTES_B64_ALPHA[i]] = i;
    }
    return table;
})();

function _requireBytes(funcName, value) {
    if (!(value instanceof globalThis.Uint8Array)) {
        throw new Error(funcName + ": expected Bytes, got " + typeof value);
    }
    return value;
}

function _bytesFromBase64Raw(text) {
    const n = text.length;
    if (n === 0) return new globalThis.Uint8Array(0);
    const pad = text.endsWith("==") ? 2 : (text.endsWith("=") ? 1 : 0);
    const outLen = (n / 4) * 3 - pad;
    _checkCollectionKind("Bytes", outLen);
    const out = new globalThis.Uint8Array(outLen);
    let pos = 0;
    for (let i = 0; i < n; i += 4) {
        const c0 = _BYTES_B64_TABLE[text[i]];
        const c1 = _BYTES_B64_TABLE[text[i + 1]];
        const p2 = text[i + 2];
        const p3 = text[i + 3];
        if (p2 === "=") {
            out[pos++] = ((c0 << 2) | (c1 >> 4)) & 255;
        } else if (p3 === "=") {
            const c2 = _BYTES_B64_TABLE[p2];
            out[pos++] = ((c0 << 2) | (c1 >> 4)) & 255;
            out[pos++] = (((c1 & 15) << 4) | (c2 >> 2)) & 255;
        } else {
            const c2 = _BYTES_B64_TABLE[p2];
            const c3 = _BYTES_B64_TABLE[p3];
            out[pos++] = ((c0 << 2) | (c1 >> 4)) & 255;
            out[pos++] = (((c1 & 15) << 4) | (c2 >> 2)) & 255;
            out[pos++] = (((c2 & 3) << 6) | c3) & 255;
        }
    }
    return out;
}

function bytes_from_list(xs) {
    if (!Array.isArray(xs)) {
        throw new Error("bytes_from_list expects list, got " + typeof xs);
    }
    _checkCollectionKind("Bytes", xs.length);
    const out = new globalThis.Uint8Array(xs.length);
    for (let i = 0; i < xs.length; i++) {
        const item = xs[i];
        if (typeof item !== "number" || !_GENO_NUMBER.isInteger(item)) {
            return Err("bytes_from_list: element " + i + " must be Int");
        }
        if (item < 0 || item > 255) {
            return Err("bytes_from_list: byte value " + item + " out of range 0..255");
        }
        out[i] = item;
    }
    return Ok(out);
}

function bytes_to_list(data) {
    const raw = _requireBytes("bytes_to_list", data);
    _checkCollectionKind("List", raw.length);
    return Array.from(raw);
}

function bytes_from_utf8(text) {
    if (typeof text !== "string") {
        throw new Error("bytes_from_utf8: text must be a string");
    }
    _checkCollectionKind("Bytes", text.length);
    _requireUtf8Text("bytes_from_utf8", text);
    const raw = new globalThis.TextEncoder().encode(text);
    _checkCollectionKind("Bytes", raw.length);
    return raw;
}

function bytes_to_utf8(data) {
    const raw = _requireBytes("bytes_to_utf8", data);
    let text;
    try {
        text = new globalThis.TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(raw);
    } catch (e) {
        // Fixed text, not the host decoder's message: the `Err` is a value
        // the program can observe, so it must match the Python backends.
        return Err("bytes_to_utf8: invalid UTF-8 encoding");
    }
    _checkStringResultSize("bytes_to_utf8", _stringLength(text));
    return Ok(text);
}

function bytes_from_hex(text) {
    if (typeof text !== "string") {
        throw new Error("bytes_from_hex: text must be a string");
    }
    if (_stringLength(text) % 2 !== 0) {
        return Err("bytes_from_hex: hex string must have even length");
    }
    if (!_BYTES_HEX_RE.test(text)) {
        return Err("bytes_from_hex: invalid hex character");
    }
    const outLen = text.length / 2;
    _checkCollectionKind("Bytes", outLen);
    const out = new globalThis.Uint8Array(outLen);
    for (let i = 0; i < outLen; i++) {
        out[i] = _GENO_NUMBER.parseInt(text.slice(i * 2, i * 2 + 2), 16);
    }
    return Ok(out);
}

function bytes_to_hex(data) {
    const raw = _requireBytes("bytes_to_hex", data);
    _checkStringResultSize("bytes_to_hex", raw.length * 2);
    let hex = "";
    for (let i = 0; i < raw.length; i++) {
        hex += raw[i].toString(16).padStart(2, "0");
    }
    return hex;
}

function bytes_from_base64(text) {
    if (typeof text !== "string") {
        throw new Error("bytes_from_base64: text must be a string");
    }
    if (!_BYTES_B64_RE.test(text)) {
        return Err("bytes_from_base64: invalid base64 encoding");
    }
    return Ok(_bytesFromBase64Raw(text));
}

function bytes_to_base64(data) {
    const raw = _requireBytes("bytes_to_base64", data);
    const n = raw.length;
    const outLen = _GENO_MATH.floor((n + 2) / 3) * 4;
    _checkStringResultSize("bytes_to_base64", outLen);
    if (n === 0) return "";
    const parts = [];
    const full = n - (n % 3);
    for (let i = 0; i < full; i += 3) {
        const v = (raw[i] << 16) | (raw[i + 1] << 8) | raw[i + 2];
        parts.push(
            _BYTES_B64_ALPHA[(v >> 18) & 63]
            + _BYTES_B64_ALPHA[(v >> 12) & 63]
            + _BYTES_B64_ALPHA[(v >> 6) & 63]
            + _BYTES_B64_ALPHA[v & 63]
        );
    }
    const rem = n - full;
    if (rem === 1) {
        const v = raw[full] << 16;
        parts.push(_BYTES_B64_ALPHA[(v >> 18) & 63] + _BYTES_B64_ALPHA[(v >> 12) & 63] + "==");
    } else if (rem === 2) {
        const v = (raw[full] << 16) | (raw[full + 1] << 8);
        parts.push(
            _BYTES_B64_ALPHA[(v >> 18) & 63]
            + _BYTES_B64_ALPHA[(v >> 12) & 63]
            + _BYTES_B64_ALPHA[(v >> 6) & 63]
            + "="
        );
    }
    return parts.join("");
}

function bytes_length(data) {
    return _requireBytes("bytes_length", data).length;
}

function bytes_slice(data, start, stop) {
    const raw = _requireBytes("bytes_slice", data);
    if (!_GENO_NUMBER.isInteger(start)) throw new Error("bytes_slice: start must be an integer");
    if (!_GENO_NUMBER.isInteger(stop)) throw new Error("bytes_slice: stop must be an integer");
    return raw.slice(start, stop);
}

function bytes_concat(left, right) {
    const lhs = _requireBytes("bytes_concat", left);
    const rhs = _requireBytes("bytes_concat", right);
    _checkCollectionKind("Bytes", lhs.length + rhs.length);
    const out = new globalThis.Uint8Array(lhs.length + rhs.length);
    out.set(lhs, 0);
    out.set(rhs, lhs.length);
    return out;
}

// =============================================================================
// File I/O Builtins (capability-gated: --cap fs, Node.js only)
// =============================================================================

function fs_read_text(path) {
    _requireCap("fs", "fs_read_text");
    if (typeof require === "undefined") {
        return { _tag: "Err", error: "fs_read_text is not available in browser context" };
    }
    const fs = require("fs");
    let raw;
    try {
        raw = _genoQuietly(() => fs.readFileSync(path));
    } catch (e) {
        return { _tag: "Err", error: e.message };
    }
    let result;
    try {
        // Reading as "utf-8" would replace invalid bytes with U+FFFD.
        result = new globalThis.TextDecoder("utf-8", { fatal: true, ignoreBOM: true })
            .decode(raw).replace(/\r\n?/g, "\n");
    } catch (e) {
        return Err("fs_read_text: invalid UTF-8 encoding");
    }
    _checkStringResultSize("fs_read_text", _stringLength(result));
    return Ok(result);
}

function fs_write_text(path, content) {
    _requireCap("fs", "fs_write_text");
    if (typeof require === "undefined") {
        return { _tag: "Err", error: "fs_write_text is not available in browser context" };
    }
    const fs = require("fs");
    try {
        _requireUtf8Text("fs_write_text", content);
        _genoQuietly(() => fs.writeFileSync(path, content, "utf-8"));
    } catch (e) {
        return { _tag: "Err", error: e.message };
    }
    return Ok(null);
}

function fs_read_bytes(path) {
    _requireCap("fs", "fs_read_bytes");
    if (typeof require === "undefined") {
        return { _tag: "Err", error: "fs_read_bytes is not available in browser context" };
    }
    const fs = require("fs");
    let fd;
    try {
        fd = _genoQuietly(() => fs.openSync(path, "r"));
    } catch (e) {
        return { _tag: "Err", error: e.message };
    }
    const chunks = [];
    let total = 0;
    const buf = new globalThis.Uint8Array(8192);
    try {
        while (true) {
            let bytesRead;
            try {
                bytesRead = _genoQuietly(() => fs.readSync(fd, buf, 0, buf.length, null));
            } catch (e) {
                return { _tag: "Err", error: e.message };
            }
            if (bytesRead === 0) break;
            total += bytesRead;
            _checkCollectionKind("Bytes", total);
            chunks.push(buf.slice(0, bytesRead));
        }
    } finally {
        try { fs.closeSync(fd); } catch (_ignored) {}
    }
    const result = new globalThis.Uint8Array(total);
    let offset = 0;
    for (const chunk of chunks) {
        result.set(chunk, offset);
        offset += chunk.length;
    }
    return Ok(result);
}

function fs_write_bytes(path, content) {
    _requireCap("fs", "fs_write_bytes");
    if (typeof require === "undefined") {
        return { _tag: "Err", error: "fs_write_bytes is not available in browser context" };
    }
    if (!(content instanceof globalThis.Uint8Array)) {
        return { _tag: "Err", error: "fs_write_bytes: content must be Bytes" };
    }
    const fs = require("fs");
    try {
        _genoQuietly(() => fs.writeFileSync(path, content));
    } catch (e) {
        return { _tag: "Err", error: e.message };
    }
    return Ok(null);
}

function fs_each_line(path, callback) {
    _requireCap("fs", "fs_each_line");
    if (typeof require === "undefined") {
        return { _tag: "Err", error: "fs_each_line is not available in browser context" };
    }
    const fs = require("fs");
    let fd;
    try {
        fd = _genoQuietly(() => fs.openSync(path, "r"));
    } catch (e) {
        return { _tag: "Err", error: e.message };
    }
    const decoder = new globalThis.TextDecoder("utf-8", { fatal: true, ignoreBOM: true });
    const buf = new globalThis.Uint8Array(8192);
    let pending = "";
    let skipLeadingLf = false;
    try {
        while (true) {
            let bytesRead;
            try {
                bytesRead = _genoQuietly(() => fs.readSync(fd, buf, 0, buf.length, null));
            } catch (e) {
                return { _tag: "Err", error: e.message };
            }
            let decoded;
            try {
                decoded = bytesRead === 0
                    ? decoder.decode()
                    : decoder.decode(buf.subarray(0, bytesRead), { stream: true });
            } catch (e) {
                return { _tag: "Err", error: e.message };
            }
            if (skipLeadingLf && decoded.length > 0) {
                if (decoded[0] === "\n") {
                    decoded = decoded.slice(1);
                }
                skipLeadingLf = false;
            }
            pending += decoded;
            let idx = 0;
            while (idx < pending.length) {
                const nl = pending.indexOf("\n", idx);
                const cr = pending.indexOf("\r", idx);
                let sep = -1;
                if (nl !== -1 && (cr === -1 || nl < cr)) {
                    sep = nl;
                } else if (cr !== -1) {
                    if (cr === pending.length - 1 && bytesRead !== 0) {
                        const line = pending.slice(idx, cr);
                        _checkCollectionKind("String", _stringLength(line));
                        const outcome = callback(line);
                        if (isConstructor(outcome) && outcome._tag === "Ok") {
                            if (outcome.value === false) return Ok(null);
                        } else if (isConstructor(outcome) && outcome._tag === "Err") {
                            return outcome;
                        } else {
                            throw new Error("fs_each_line: callback must return Result[Bool, String]");
                        }
                        idx = cr + 1;
                        skipLeadingLf = true;
                        break;
                    }
                    sep = cr;
                } else {
                    break;
                }
                const line = pending.slice(idx, sep);
                idx = (pending[sep] === "\r" && sep + 1 < pending.length && pending[sep + 1] === "\n")
                    ? sep + 2
                    : sep + 1;
                _checkCollectionKind("String", _stringLength(line));
                const outcome = callback(line);
                if (isConstructor(outcome) && outcome._tag === "Ok") {
                    if (outcome.value === false) return Ok(null);
                } else if (isConstructor(outcome) && outcome._tag === "Err") {
                    return outcome;
                } else {
                    throw new Error("fs_each_line: callback must return Result[Bool, String]");
                }
            }
            pending = pending.slice(idx);
            if (bytesRead === 0) {
                if (pending.length > 0) {
                    _checkCollectionKind("String", _stringLength(pending));
                    const outcome = callback(pending);
                    if (isConstructor(outcome) && outcome._tag === "Ok") {
                        return Ok(null);
                    } else if (isConstructor(outcome) && outcome._tag === "Err") {
                        return outcome;
                    } else {
                        throw new Error("fs_each_line: callback must return Result[Bool, String]");
                    }
                }
                break;
            }
            _checkCollectionKind("String", _stringLength(pending));
        }
    } finally {
        try { fs.closeSync(fd); } catch (_ignored) {}
    }
    return Ok(null);
}

function fs_each_chunk(path, chunkSize, callback) {
    _requireCap("fs", "fs_each_chunk");
    if (typeof require === "undefined") {
        return { _tag: "Err", error: "fs_each_chunk is not available in browser context" };
    }
    if (typeof chunkSize !== "number" || !_GENO_NUMBER.isInteger(chunkSize)) {
        return { _tag: "Err", error: "fs_each_chunk: chunk_size must be Int" };
    }
    if (chunkSize <= 0) {
        return { _tag: "Err", error: "fs_each_chunk: chunk_size must be positive" };
    }
    _checkCollectionKind("Bytes", chunkSize);
    const fs = require("fs");
    let fd;
    try {
        fd = _genoQuietly(() => fs.openSync(path, "r"));
    } catch (e) {
        return { _tag: "Err", error: e.message };
    }
    const buf = new globalThis.Uint8Array(chunkSize);
    try {
        while (true) {
            let bytesRead;
            try {
                bytesRead = _genoQuietly(() => fs.readSync(fd, buf, 0, chunkSize, null));
            } catch (e) {
                return { _tag: "Err", error: e.message };
            }
            if (bytesRead === 0) break;
            const chunk = buf.slice(0, bytesRead);
            _checkCollectionKind("Bytes", chunk.length);
            const outcome = callback(chunk);
            if (isConstructor(outcome) && outcome._tag === "Ok") {
                if (outcome.value === false) return Ok(null);
            } else if (isConstructor(outcome) && outcome._tag === "Err") {
                return outcome;
            } else {
                throw new Error("fs_each_chunk: callback must return Result[Bool, String]");
            }
        }
    } finally {
        try { fs.closeSync(fd); } catch (_ignored) {}
    }
    return Ok(null);
}

function fs_list_dir(path) {
    _requireCap("fs", "fs_list_dir");
    if (typeof require === "undefined") {
        return { _tag: "Err", error: "fs_list_dir is not available in browser context" };
    }
    const fs = require("fs");
    let entries;
    try {
        entries = _genoQuietly(() => fs.readdirSync(path)).sort(_comparePythonStrings);
    } catch (e) {
        return { _tag: "Err", error: e.message };
    }
    return _checkCollectionSize(Ok(entries));
}

function fs_exists(path) {
    _requireCap("fs", "fs_exists");
    if (typeof require === "undefined") {
        throw new Error("fs_exists is not available in browser context");
    }
    const fs = require("fs");
    return fs.existsSync(path);
}

function _fileMetadataFromStats(stats, fnName) {
    let kind;
    if (stats.isFile()) kind = FileKindFile();
    else if (stats.isDirectory()) kind = FileKindDirectory();
    else if (stats.isSymbolicLink()) kind = FileKindSymlink();
    else kind = FileKindOther();

    const size = _fromSafeJsBigInt(stats.size, fnName + " size");
    const divisor = 1000000n;
    let modifiedMs = stats.mtimeNs / divisor;
    if (stats.mtimeNs < 0n && stats.mtimeNs % divisor !== 0n) modifiedMs -= 1n;
    return FileMetadata(
        kind,
        size,
        _fromSafeJsBigInt(modifiedMs, fnName + " modified_ms")
    );
}

function fs_metadata(path) {
    _requireCap("fs", "fs_metadata");
    if (typeof require === "undefined") {
        return Err("fs_metadata is not available in browser context");
    }
    const fs = require("fs");
    let stats;
    try {
        stats = _genoQuietly(() => fs.statSync(path, { bigint: true }));
    } catch (e) {
        return Err(e.message);
    }
    return _checkCollectionSize(Ok(_fileMetadataFromStats(stats, "fs_metadata")));
}

function fs_symlink_metadata(path) {
    _requireCap("fs", "fs_symlink_metadata");
    if (typeof require === "undefined") {
        return Err("fs_symlink_metadata is not available in browser context");
    }
    const fs = require("fs");
    let stats;
    try {
        stats = _genoQuietly(() => fs.lstatSync(path, { bigint: true }));
    } catch (e) {
        return Err(e.message);
    }
    return _checkCollectionSize(
        Ok(_fileMetadataFromStats(stats, "fs_symlink_metadata"))
    );
}

function fs_canonicalize(path) {
    _requireCap("fs", "fs_canonicalize");
    if (typeof require === "undefined") {
        return Err("fs_canonicalize is not available in browser context");
    }
    const fs = require("fs");
    let canonical;
    try {
        canonical = _genoQuietly(() => fs.realpathSync(path)).replace(/\\/g, "/");
    } catch (e) {
        return Err(e.message);
    }
    _checkStringResultSize("fs_canonicalize", _stringLength(canonical));
    return _checkCollectionSize(Ok(canonical));
}

// =============================================================================
// HTTP Builtins (capability-gated: --cap http, Node.js/browser networking)
// =============================================================================

// Synchronous HTTP via child_process: the main compiled program remains
// synchronous while a constant child script performs asynchronous Node I/O.
// Request data travels over stdin, never argv. The child is an implementation
// detail of the http capability and does not grant Geno code process access.
function _validateHttpScheme(url, fnName) {
    // The blanks and line breaks that URL parsers drop.
    const text = String(url).replace(/^[\0-\x20]+|[\t\r\n]+/g, "");
    const match = /^[A-Za-z][A-Za-z0-9+.-]*:/.exec(text);
    const scheme = match ? match[0].slice(0, -1).toLowerCase() : "";
    if (scheme !== "http" && scheme !== "https") {
        throw new Error(
            fnName + ": scheme '" + scheme
            + "' is not allowed, only http and https"
        );
    }
    const authority = /^[\\/]{2}([^\\/?#]+)/.exec(text.slice(scheme.length + 1));
    if (!authority) {
        throw new Error(fnName + ": URL must include a hostname");
    }
    if (/^[^@[]*%/.test(authority[1])) {
        throw new Error(fnName + ": invalid host in URL");
    }
}

// Refuse a method or header that would write a malformed request.
function _validateHttpRequestParts(method, headers, fnName) {
    const token = /^[!#$%&'*+.^_`|~0-9A-Za-z-]+$/;
    if (!token.test(method)) {
        throw new Error(fnName + ": invalid HTTP method '" + method + "'");
    }
    if (method === "CONNECT") {
        throw new Error(fnName + ": HTTP method 'CONNECT' is not supported");
    }
    for (const [name, value] of headers) {
        if (!token.test(name)) {
            throw new Error(fnName + ": invalid header name '" + name + "'");
        }
        if (!/^[\t\x20-\x7e\x80-\xff]*$/.test(value)) {
            throw new Error(fnName + ": invalid value for header '" + name + "'");
        }
    }
}

function _parseBrowserResponseHeaders(rawHeaders) {
    const headers = [];
    if (!rawHeaders) return headers;
    rawHeaders.trim().split(/[\r\n]+/).forEach(line => {
        const idx = line.indexOf(":");
        if (idx <= 0) return;
        const key = line.slice(0, idx).trim();
        const value = line.slice(idx + 1).trim();
        if (key) headers.push([key, value]);
    });
    return headers;
}

function _normalizeHttpHeaderEntries(headers) {
    if (headers && headers._tag === "Some") headers = headers.value;
    if (headers === null || headers === undefined) return [];
    if (headers instanceof _GENO_MAP) return Array.from(headers.entries());
    if (Array.isArray(headers)) return headers;
    if (typeof headers === "object") return Object.entries(headers);
    return [];
}

function _syncBrowserFetch(method, url, headers, body) {
    if (typeof XMLHttpRequest === "undefined") {
        throw new Error("HTTP builtins are not available in this JavaScript context");
    }
    const xhr = new XMLHttpRequest();
    xhr.open(method, url, false);
    for (const [key, value] of _normalizeHttpHeaderEntries(headers)) {
        xhr.setRequestHeader(key, value);
    }
    try {
        xhr.send(body === null ? null : body);
        return {
            ok: true,
            status: xhr.status,
            body: xhr.responseText,
            headers: _parseBrowserResponseHeaders(xhr.getAllResponseHeaders()),
        };
    } catch (e) {
        return {ok: false, status: 0, body: "", headers: [], error: e.message};
    }
}

function _nodeHttpBridgeMain() {
    const dns = require("node:dns");
    const fs = require("node:fs");
    const http = require("node:http");
    const https = require("node:https");
    const net = require("node:net");

    const requestEnvelope = JSON.parse(fs.readFileSync(0, "utf8"));
    const allowPrivate = /^(1|true|yes|on)$/i.test(
        process.env.GENO_HTTP_ALLOW_PRIVATE || ""
    );
    const deniedIPv4 = [
        ["0.0.0.0", 8],
        ["10.0.0.0", 8],
        ["100.64.0.0", 10],
        ["127.0.0.0", 8],
        ["169.254.0.0", 16],
        ["172.16.0.0", 12],
        ["192.0.0.0", 24],
        ["192.0.2.0", 24],
        ["192.88.99.0", 24],
        ["192.168.0.0", 16],
        ["198.18.0.0", 15],
        ["198.51.100.0", 24],
        ["203.0.113.0", 24],
        ["224.0.0.0", 4],
        ["240.0.0.0", 4],
    ];
    const deniedIPv6 = [
        ["::", 128],
        ["::1", 128],
        ["100::", 64],
        ["5f00::", 16],
        ["2001::", 23],
        ["2001:20::", 28],
        ["2001:30::", 28],
        ["2001:db8::", 32],
        ["3fff::", 20],
        ["fc00::", 7],
        ["fe80::", 10],
        ["fec0::", 10],
        ["ff00::", 8],
    ];
    const blockedAddresses = new net.BlockList();
    for (const [address, prefix] of deniedIPv4) {
        blockedAddresses.addSubnet(address, prefix, "ipv4");
    }
    for (const [address, prefix] of deniedIPv6) {
        blockedAddresses.addSubnet(address, prefix, "ipv6");
    }

    function ipv4Number(address) {
        const parts = address.split(".").map(Number);
        if (
            parts.length !== 4
            || parts.some(part => !Number.isInteger(part) || part < 0 || part > 255)
        ) {
            return null;
        }
        return (
            ((parts[0] << 24) >>> 0)
            + (parts[1] << 16)
            + (parts[2] << 8)
            + parts[3]
        ) >>> 0;
    }

    function isPublicIPv4(address) {
        const value = ipv4Number(address);
        if (value === null) return false;
        for (const [network, prefix] of deniedIPv4) {
            const base = ipv4Number(network);
            const mask = prefix === 0 ? 0 : (0xffffffff << (32 - prefix)) >>> 0;
            if ((value & mask) === (base & mask)) return false;
        }
        return true;
    }

    function ipv4FromGroups(high, low) {
        return [
            high >>> 8,
            high & 0xff,
            low >>> 8,
            low & 0xff,
        ].join(".");
    }

    function ipv6Groups(address) {
        let normalized = address.toLowerCase().split("%", 1)[0];
        if (normalized.includes(".")) {
            const lastColon = normalized.lastIndexOf(":");
            const ipv4 = ipv4Number(normalized.slice(lastColon + 1));
            if (ipv4 === null) return null;
            normalized = (
                normalized.slice(0, lastColon + 1)
                + ((ipv4 >>> 16) & 0xffff).toString(16)
                + ":"
                + (ipv4 & 0xffff).toString(16)
            );
        }
        const halves = normalized.split("::");
        if (halves.length > 2) return null;
        const left = halves[0] ? halves[0].split(":") : [];
        const right = halves.length === 2 && halves[1] ? halves[1].split(":") : [];
        const missing = 8 - left.length - right.length;
        if (
            missing < 0
            || (halves.length === 1 && missing !== 0)
            || (halves.length === 2 && missing < 1)
        ) {
            return null;
        }
        const groups = [
            ...left,
            ...Array(missing).fill("0"),
            ...right,
        ].map(part => Number.parseInt(part, 16));
        if (
            groups.length !== 8
            || groups.some(group => (
                !Number.isInteger(group) || group < 0 || group > 0xffff
            ))
        ) {
            return null;
        }
        return groups;
    }

    function embeddedIPv4(address) {
        const groups = ipv6Groups(address);
        if (groups === null) return null;
        const firstFiveZero = groups.slice(0, 5).every(group => group === 0);
        const firstSixZero = groups.slice(0, 6).every(group => group === 0);
        if (firstSixZero || (firstFiveZero && groups[5] === 0xffff)) {
            return ipv4FromGroups(groups[6], groups[7]);
        }
        if (
            groups[0] === 0x64
            && groups[1] === 0xff9b
            && groups.slice(2, 6).every(group => group === 0)
        ) {
            return ipv4FromGroups(groups[6], groups[7]);
        }
        if (
            groups.slice(0, 3).every(group => group === 0)
            && groups[3] === 0xffff
            && groups[4] === 0
            && groups[5] === 0
        ) {
            return ipv4FromGroups(groups[6], groups[7]);
        }
        if (groups[0] === 0x2002) {
            return ipv4FromGroups(groups[1], groups[2]);
        }
        return null;
    }

    function validateAddress(address, family, fnName) {
        if (allowPrivate) return;
        if (family === 4) {
            if (!isPublicIPv4(address)) {
                throw new Error(
                    fnName + ": non-public network targets are not allowed"
                );
            }
            return;
        }
        const groups = ipv6Groups(address);
        if (groups === null) {
            throw new Error(fnName + ": cannot validate resolved host " + address);
        }
        if (
            groups[0] === 0x64
            && groups[1] === 0xff9b
            && groups[2] === 1
        ) {
            throw new Error(
                fnName + ": non-public network targets are not allowed"
            );
        }
        const embedded = embeddedIPv4(address);
        if (
            (embedded !== null && !isPublicIPv4(embedded))
            || (
                embedded === null
                && blockedAddresses.check(address.split("%", 1)[0], "ipv6")
            )
        ) {
            throw new Error(
                fnName + ": non-public network targets are not allowed"
            );
        }
    }

    async function validatedAddresses(target, fnName) {
        let parsed;
        try {
            parsed = new URL(target);
        } catch (_error) {
            throw new Error(fnName + ": invalid host or port in URL");
        }
        if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
            throw new Error(
                fnName + ": scheme '" + parsed.protocol.slice(0, -1)
                + "' is not allowed, only http and https"
            );
        }
        if (parsed.username || parsed.password) {
            throw new Error(
                fnName + ": URL must not include credentials,"
                + " use an Authorization header"
            );
        }
        let hostname = parsed.hostname;
        if (hostname.startsWith("[") && hostname.endsWith("]")) {
            hostname = hostname.slice(1, -1);
        }
        if (!hostname) {
            throw new Error(fnName + ": URL must include a hostname");
        }
        const literalFamily = net.isIP(hostname);
        let addresses;
        if (literalFamily) {
            addresses = [{address: hostname, family: literalFamily}];
        } else {
            try {
                addresses = await dns.promises.lookup(
                    hostname,
                    {all: true, verbatim: true}
                );
            } catch (_error) {
                throw new Error(
                    fnName + ": cannot resolve host '" + hostname + "'"
                );
            }
        }
        if (!addresses.length) {
            throw new Error(fnName + ": cannot resolve host '" + hostname + "'");
        }
        for (const entry of addresses) {
            validateAddress(entry.address, entry.family, fnName);
        }
        return {parsed, hostname, addresses};
    }

    // The header lines of a request, as Node's flat [name, value, ...] list. It
    // sends them as they are, where an object would join two Cookie values and
    // refuse a second Host; in return it adds neither Host nor Content-Length.
    function requestHeaders(entries, host, body) {
        const names = entries.map(([name]) => name.toLowerCase());
        const headers = names.includes("host") ? [] : ["Host", host];
        headers.push(...entries.flat());
        if (
            body !== null
            && !names.includes("content-length")
            && !names.includes("transfer-encoding")
        ) {
            headers.push("Content-Length", String(Buffer.byteLength(body)));
        }
        return headers;
    }

    function pinnedLookup(addresses) {
        return (_hostname, options, callback) => {
            if (options && options.all) {
                callback(null, addresses);
            } else {
                callback(null, addresses[0].address, addresses[0].family);
            }
        };
    }

    async function openResponse(method, target, headers, body, fnName) {
        const validated = await validatedAddresses(target, fnName);
        const {parsed, hostname, addresses} = validated;
        const transport = parsed.protocol === "https:" ? https : http;
        // `search` is empty for a URL that ends in "?", which is still sent.
        const query = parsed.search || (/^[^#]*\?(#|$)/.test(parsed.href) ? "?" : "");
        const options = {
            protocol: parsed.protocol,
            hostname,
            port: parsed.port || undefined,
            path: parsed.pathname + query,
            method,
            headers: requestHeaders(headers, parsed.host, body),
            lookup: pinnedLookup(addresses),
            agent: false,
        };
        return new Promise((resolve, reject) => {
            let req;
            try {
                req = transport.request(options, resolve);
            } catch (error) {
                reject(error);
                return;
            }
            req.setTimeout(30000, () => {
                req.destroy(new Error(fnName + ": request timed out"));
            });
            req.on("error", reject);
            let interim = 0;
            req.on("information", () => {
                interim += 1;
                if (interim > 100) {
                    reject(new Error(fnName + ": too many interim responses"));
                    req.destroy();
                }
            });
            req.on("upgrade", (response, socket) => {
                socket.destroy();
                resolve(response);
            });
            // With a string body, Node would write the headers as UTF-8 too.
            if (body !== null && body !== undefined) req.write(Buffer.from(String(body)));
            req.end();
        });
    }

    function rawHeaderEntries(response) {
        const entries = [];
        for (let index = 0; index < response.rawHeaders.length; index += 2) {
            entries.push([
                response.rawHeaders[index],
                response.rawHeaders[index + 1],
            ]);
        }
        return entries;
    }

    async function readBodyBytes(response) {
        const chunks = [];
        let size = 0;
        for await (const chunk of response) {
            size += chunk.length;
            if (size > requestEnvelope.maxCollectionSize) {
                response.destroy();
                const error = new Error(
                    "Bytes size exceeds limit ("
                    + size + " > " + requestEnvelope.maxCollectionSize + ")"
                );
                error.code = "GENO_COLLECTION_LIMIT";
                throw error;
            }
            chunks.push(chunk);
        }
        return Buffer.concat(chunks).toString("base64");
    }

    async function readBody(response) {
        const decoder = new TextDecoder("utf-8", {ignoreBOM: true});
        const parts = [];
        let size = 0;
        for await (const chunk of response) {
            const text = decoder.decode(chunk, {stream: true});
            size += Array.from(text).length;
            if (size > requestEnvelope.maxCollectionSize) {
                response.destroy();
                const error = new Error(
                    "String size exceeds limit ("
                    + size + " > " + requestEnvelope.maxCollectionSize + ")"
                );
                error.code = "GENO_COLLECTION_LIMIT";
                throw error;
            }
            parts.push(text);
        }
        const tail = decoder.decode();
        size += Array.from(tail).length;
        if (size > requestEnvelope.maxCollectionSize) {
            const error = new Error(
                "String size exceeds limit ("
                + size + " > " + requestEnvelope.maxCollectionSize + ")"
            );
            error.code = "GENO_COLLECTION_LIMIT";
            throw error;
        }
        parts.push(tail);
        return parts.join("");
    }

    function redirectMethod(status, method) {
        if (status === 303 && method !== "HEAD") return "GET";
        if ((status === 301 || status === 302) && method === "POST") return "GET";
        return method;
    }

    function withoutContentHeaders(headers) {
        return (headers || []).filter(entry => {
            const name = String(entry[0]).toLowerCase();
            return (
                name !== "content-length"
                && name !== "content-type"
                && name !== "transfer-encoding"
            );
        });
    }

    async function perform() {
        let method = String(requestEnvelope.method).toUpperCase();
        let target = String(requestEnvelope.url);
        let headers = requestEnvelope.headers || [];
        let body = requestEnvelope.body;
        for (let redirects = 0; ; redirects += 1) {
            const response = await openResponse(
                method,
                target,
                headers,
                body,
                requestEnvelope.builtinName
            );
            // Node decodes header bytes as Latin-1.
            const location = (response.headers.location || "").replace(
                /[\x80-\xff]/g,
                char => "%" + char.charCodeAt(0).toString(16).toUpperCase()
            );
            if (
                location
                && [301, 302, 303, 307, 308].includes(response.statusCode)
            ) {
                if (redirects >= 10) {
                    response.destroy();
                    throw new Error(
                        requestEnvelope.builtinName + ": too many redirects"
                    );
                }
                const redirected = new URL(location, target).toString();
                if (new URL(target).origin !== new URL(redirected).origin) {
                    headers = [];
                }
                const nextMethod = redirectMethod(response.statusCode, method);
                if (nextMethod !== method) {
                    headers = withoutContentHeaders(headers);
                    body = null;
                }
                method = nextMethod;
                target = redirected;
                response.destroy();
                continue;
            }
            if (requestEnvelope.binary) {
                return {
                    ok: true,
                    status: response.statusCode || 0,
                    bodyBase64: await readBodyBytes(response),
                    headers: rawHeaderEntries(response),
                };
            }
            return {
                ok: true,
                status: response.statusCode || 0,
                body: await readBody(response),
                headers: rawHeaderEntries(response),
            };
        }
    }

    perform().then(result => {
        process.stdout.write(JSON.stringify(result));
    }).catch(error => {
        process.stdout.write(JSON.stringify({
            ok: false,
            error: error && error.message ? error.message : String(error),
            limitError: Boolean(error && error.code === "GENO_COLLECTION_LIMIT"),
        }));
    });
}

function _syncFetch(method, url, headers, body, builtinName, binary = false) {
    const normalizedMethod = String(method).toUpperCase();
    const requestBody = (
        (normalizedMethod === "GET" || normalizedMethod === "HEAD") && body === ""
    ) ? null : body;
    if (typeof require === "undefined") {
        if (binary) {
            return { ok: false, status: 0, bodyBase64: "", headers: [], error: builtinName + " is not supported synchronously in browser context" };
        }
        return _syncBrowserFetch(normalizedMethod, url, headers, requestBody);
    }
    const cp = require("child_process");
    const headerEntries = _normalizeHttpHeaderEntries(headers);
    const envelope = _GENO_JSON.stringify({
        method: normalizedMethod,
        url: String(url),
        headers: headerEntries,
        body: requestBody,
        builtinName,
        binary,
        maxCollectionSize: _MAX_COLLECTION_SIZE,
    });
    const script = "(" + _nodeHttpBridgeMain.toString() + ")()";
    // JSON may use six transport characters for one Geno code point (or 4/3 for base64).
    const maxBuffer = _GENO_MATH.min(
        _GENO_NUMBER.MAX_SAFE_INTEGER,
        _MAX_COLLECTION_SIZE * (binary ? 2 : 6) + 65536
    );
    let result;
    try {
        result = cp.execFileSync(process.execPath, ["-e", script], {
            encoding: "utf-8",
            input: envelope,
            timeout: 30000,
            maxBuffer,
        });
    } catch (error) {
        // Its message names this child process, not the request.
        if (error.code === "ETIMEDOUT") throw new Error("timed out");
        throw error;
    }
    const parsed = _GENO_JSON.parse(result);
    if (parsed.limitError) {
        const error = new Error(parsed.error);
        error._genoCollectionLimit = true;
        throw error;
    }
    return parsed;
}

// One request whose response body is the result: Err for scheme, transport,
// redirect-policy and network-policy failures, but not for the output limit.
function _httpBody(method, url, headers, body, builtinName) {
    let r;
    try {
        _validateHttpScheme(url, builtinName);
        r = _syncFetch(method, url, headers, body, builtinName);
    } catch (e) {
        if (e && e._genoCollectionLimit) throw e;
        return { _tag: "Err", error: e.message };
    }
    if (!r.ok) return { _tag: "Err", error: r.error };
    _checkStringResultSize(builtinName, _stringLength(r.body));
    return Ok(r.body);
}

function http_fetch(url) {
    _requireCap("http", "http_fetch");
    return _httpBody("GET", url, null, null, "http_fetch");
}

function http_fetch_bytes(url) {
    _requireCap("http", "http_fetch_bytes");
    let r;
    try {
        _validateHttpScheme(url, "http_fetch_bytes");
        r = _syncFetch("GET", url, null, null, "http_fetch_bytes", true);
    } catch (e) {
        if (e && e._genoCollectionLimit) throw e;
        return { _tag: "Err", error: e.message };
    }
    if (!r.ok) return { _tag: "Err", error: r.error };
    const raw = _bytesFromBase64Raw(r.bodyBase64 || "");
    _checkCollectionKind("Bytes", raw.length);
    return Ok(raw);
}

function http_post(url, body) {
    _requireCap("http", "http_post");
    return _httpBody(
        "POST", url, [["Content-Type", "application/json"]], body, "http_post"
    );
}

function http_request(method, url, headers, body) {
    _requireCap("http", "http_request");
    try {
        _validateHttpScheme(url, "http_request");
    } catch (e) {
        return { _tag: "Err", error: e.message };
    }
    const headerEntries = _normalizeHttpHeaderEntries(headers);
    try {
        _validateHttpRequestParts(
            String(method).toUpperCase(), headerEntries, "http_request"
        );
    } catch (e) {
        return { _tag: "Err", error: e.message };
    }
    const bodyStr = (body && body._tag === "Some") ? body.value : (typeof body === "string" ? body : null);
    let r;
    try {
        r = _syncFetch(method, url, headerEntries, bodyStr, "http_request");
    } catch (e) {
        if (e && e._genoCollectionLimit) throw e;
        return { _tag: "Err", error: e.message };
    }
    if (!r.ok) return { _tag: "Err", error: r.error };
    const responseHeaderEntries = _normalizeHttpHeaderEntries(r.headers);
    _checkStringResultSize("http_request", _stringLength(r.body));
    _checkCollectionKind("List", responseHeaderEntries.length);
    _checkedPairs(responseHeaderEntries);
    for (const [key, value] of responseHeaderEntries) {
        _checkStringResultSize("http_request", _stringLength(key));
        _checkStringResultSize("http_request", _stringLength(String(value)));
    }
    return {
        _tag: "Ok",
        value: HttpResponse(r.status, r.body, responseHeaderEntries)
    };
}

// =============================================================================
// Regex Builtins
// =============================================================================

const _MAX_REGEX_PATTERN_LEN = 1000;
const _MAX_REGEX_TEXT_LEN = 10000;
const _MAX_REGEX_REPEAT = _MAX_REGEX_TEXT_LEN;
const _MAX_REGEX_GROUP_DEPTH = 128;
// Why the validator refuses a construct; the Python runtimes say the same.
const _REGEX_DIFFERS =
    "is not supported, because Python and JavaScript may read it differently";
const _REGEX_TOO_SLOW = "is not supported, because matching could take too long";
const _BACKREF_RE = /\\[1-9]|\(\?P=[A-Za-z_][A-Za-z0-9_]*\)/;

const _PORTABLE_REGEX_LITERAL_ESCAPES = new _GENO_SET("\\.^$|?*+()[]{}");
const _PORTABLE_REGEX_CLASS_ESCAPES = new _GENO_SET("\\^-]");

function _isAsciiRegexDigit(character) {
    return character >= "0" && character <= "9";
}

function _regexGroupDepthExceedsLimit(pattern) {
    let depth = 0;
    let inClass = false;
    let i = 0;
    while (i < pattern.length) {
        const character = pattern[i];
        if (character === "\\") {
            i += 2;
            continue;
        }
        if (character === "[" && !inClass) {
            inClass = true;
        } else if (character === "]" && inClass) {
            inClass = false;
        } else if (!inClass && character === "(") {
            depth++;
            if (depth > _MAX_REGEX_GROUP_DEPTH) return true;
        } else if (!inClass && character === ")" && depth > 0) {
            depth--;
        }
        i++;
    }
    return false;
}

function _portableRegexQuantifierEnd(pattern, start) {
    let i = start + 1;
    const lowerStart = i;
    while (i < pattern.length && _isAsciiRegexDigit(pattern[i])) i++;
    if (i === lowerStart) return null;
    const lowerText = pattern.slice(lowerStart, i);
    const lowerSignificant = lowerText.replace(/^0+/, "");
    if (lowerSignificant.length > 5) return null;
    const lower = lowerSignificant === "" ? 0 : Number(lowerSignificant);
    let upper = lower;
    if (i < pattern.length && pattern[i] === ",") {
        i++;
        const upperStart = i;
        while (i < pattern.length && _isAsciiRegexDigit(pattern[i])) i++;
        const upperText = pattern.slice(upperStart, i);
        const upperSignificant = upperText.replace(/^0+/, "");
        if (upperSignificant.length > 5) return null;
        upper = upperText === ""
            ? null : (upperSignificant === "" ? 0 : Number(upperSignificant));
    }
    if (i >= pattern.length || pattern[i] !== "}") return null;
    if (
        lower > _MAX_REGEX_REPEAT ||
        (upper !== null && (upper > _MAX_REGEX_REPEAT || lower > upper))
    ) return null;
    let end = i + 1;
    if (end < pattern.length && pattern[end] === "?") end++;
    return end;
}

// The members of a character class, each with the end of its range.
const _REGEX_CLASS_ITEM_RE = /(\\[^]|[^])(?:-(\\[^]|[^]))?/gu;

// The code point of a class member, which may be escaped.
function _regexMember(text) {
    return text.codePointAt(text[0] === "\\" ? 1 : 0);
}

function _unsupportedRegexConstruct(pattern) {
    let i = 0;
    let inClass = false;
    let classStart = 0;
    let openGroups = 0;
    let repeatable = false;
    while (i < pattern.length) {
        const ch = pattern[i];
        if (ch === "\\") {
            if (i + 1 >= pattern.length) {
                return "a '\\' at the end of the pattern escapes nothing";
            }
            const escaped = String.fromCodePoint(pattern.codePointAt(i + 1));
            if (inClass && !_PORTABLE_REGEX_CLASS_ESCAPES.has(escaped)) {
                return "'\\" + escaped + "' in a character class " + _REGEX_DIFFERS +
                    "; only \\ ^ - ] can be escaped there";
            }
            if (!inClass && !_PORTABLE_REGEX_LITERAL_ESCAPES.has(escaped)) {
                return "'\\" + escaped + "' " + _REGEX_DIFFERS + "; escape only " +
                    "\\ . ^ $ | ? * + ( ) [ ] { } and write a character class " +
                    "such as [0-9] for a set of characters";
            }
            repeatable = true;
            i += 2;
            continue;
        }
        if (inClass) {
            if (ch === "]") {
                inClass = false;
                const members = pattern.slice(classStart, i);
                for (const [, low, high] of members.matchAll(_REGEX_CLASS_ITEM_RE)) {
                    if (high !== undefined && _regexMember(low) > _regexMember(high)) {
                        return "'" + low + "-" + high + "' in a character class is not " +
                            "supported, because the range runs backwards";
                    }
                }
            }
            i++;
            continue;
        }
        const hasOperand = repeatable;
        repeatable = !"^|(".includes(ch);
        if (ch === "[") {
            const member = pattern[i + 1] === "^" ? i + 2 : i + 1;
            if (pattern[member] === "]") {
                return "'" + pattern.slice(i, member + 1) + "' " + _REGEX_DIFFERS +
                    "; write '\\]' for a ']' in a character class";
            }
            inClass = true;
            classStart = member;
        } else if ("].$}".includes(ch)) {
            return "'" + ch + "' " + _REGEX_DIFFERS + "; write '\\" + ch +
                "' for the character itself";
        } else if (ch === "|") {
            if (
                i === 0 || i + 1 === pattern.length ||
                "(|".includes(pattern[i - 1]) || ")|".includes(pattern[i + 1])
            ) {
                return "'|' directly after '(' or '|', directly before ')' or '|', or " +
                    "at an end of the pattern is not supported, because an " +
                    "alternative may not be empty";
            }
        } else if ("*+?{".includes(ch)) {
            const end = ch === "{"
                ? _portableRegexQuantifierEnd(pattern, i)
                : i + (pattern[i + 1] === "?" ? 2 : 1);
            if (end === null) {
                return "'{' must start a count such as {2}, {2,} or {2,5} of at most " +
                    _MAX_REGEX_REPEAT + "; write '\\{' for the character itself";
            }
            if (!hasOperand) {
                return "'" + pattern.slice(i, end) + "' has nothing before it to repeat; " +
                    "write '\\" + ch + "' for the character itself";
            }
            // Python 3.11 reads a second quantifier as possessive (`a{2}+`);
            // Python 3.10 and JavaScript refuse it.
            if (end < pattern.length && "*+?{".includes(pattern[end])) {
                return "'" + pattern.slice(i, end + 1) + "' " + _REGEX_DIFFERS +
                    "; a quantifier cannot follow another";
            }
            repeatable = false;
            i = end;
            continue;
        } else if (ch === "(") {
            if (pattern[i + 1] === "?") {
                return "'(?' " + _REGEX_DIFFERS + "; only plain groups '(...)' are supported";
            }
            if (pattern[i + 1] === ")") {
                return "'()' is not supported, because an empty group matches nothing";
            }
            openGroups++;
        } else if (ch === ")") {
            if (openGroups === 0) {
                return "')' has no opening '('; write '\\)' for the character itself";
            }
            openGroups--;
        }
        i++;
    }
    if (inClass) return "'[' has no closing ']'; write '\\[' for the character itself";
    if (openGroups > 0) {
        return "'(' has no closing ')'; write '\\(' for the character itself";
    }
    return null;
}

function _countVariableRegexQuantifiers(pattern) {
    let count = 0;
    let i = 0;
    while (i < pattern.length) {
        const ch = pattern[i];
        if (ch === "\\") { i += 2; continue; }
        if (ch === "[") {
            const classEnd = _regexCharClassEnd(pattern, i);
            if (classEnd === null) return count;
            i = classEnd + 1;
            continue;
        }
        if (ch === "*" || ch === "+" || ch === "?") {
            count++;
            i++;
            if (i < pattern.length && pattern[i] === "?") i++;
            continue;
        }
        if (ch === "{" && i + 1 < pattern.length && _isAsciiRegexDigit(pattern[i + 1])) {
            let end = i + 2;
            while (end < pattern.length && _isAsciiRegexDigit(pattern[end])) end++;
            if (end < pattern.length && pattern[end] === ",") {
                end++;
                while (end < pattern.length && _isAsciiRegexDigit(pattern[end])) end++;
                if (end < pattern.length && pattern[end] === "}") {
                    count++;
                    i = end + 1;
                    if (i < pattern.length && pattern[i] === "?") i++;
                    continue;
                }
            }
        }
        i++;
    }
    return count;
}

function _countRegexAlternationSites(pattern) {
    const sites = new _GENO_SET();
    const stack = [0];
    let nextGroup = 1;
    let i = 0;
    while (i < pattern.length) {
        if (pattern[i] === "\\") { i += 2; continue; }
        if (pattern[i] === "[") {
            const classEnd = _regexCharClassEnd(pattern, i);
            if (classEnd === null) return sites.size;
            i = classEnd + 1;
            continue;
        }
        if (pattern[i] === "(") {
            stack.push(nextGroup++);
        } else if (pattern[i] === ")" && stack.length > 1) {
            stack.pop();
        } else if (pattern[i] === "|") {
            sites.add(stack[stack.length - 1]);
        }
        i++;
    }
    return sites.size;
}

// Find a quantified group that contains inner quantifiers (ReDoS risk).
// Mirrors Python's `_nested_quantifier` in geno/_runtime_support.py.
function _nestedQuantifier(pattern) {
    const n = pattern.length;
    let i = 0;
    while (i < n) {
        if (pattern[i] === "\\") { i += 2; continue; }
        if (pattern[i] === ")") {
            let j = i + 1;
            while (j < n && (pattern[j] === " " || pattern[j] === "\t")) j++;
            if (j < n && (pattern[j] === "+" || pattern[j] === "*" || pattern[j] === "?" || pattern[j] === "{")) {
                // Walk backwards to find the matching '('
                let depth = 1;
                let k = i - 1;
                while (k >= 0 && depth > 0) {
                    if (pattern[k] === ")" && (k === 0 || pattern[k - 1] !== "\\")) depth++;
                    else if (pattern[k] === "(" && (k === 0 || pattern[k - 1] !== "\\")) depth--;
                    k--;
                }
                const groupStart = k + 2;
                const group = pattern.slice(groupStart - 1, i + 1);
                let m = groupStart;
                while (m < i) {
                    if (pattern[m] === "\\") { m += 2; continue; }
                    if (pattern[m] === "+" || pattern[m] === "*") return group;
                    if (
                        pattern[m] === "?" &&
                        m > groupStart &&
                        pattern[m - 1] !== "("
                    ) return group;
                    if (pattern[m] === "{" && m + 1 < i && _isAsciiRegexDigit(pattern[m + 1])) return group;
                    m++;
                }
            }
        }
        i++;
    }
    return null;
}

// Find a repeated group with overlapping top-level alternation branches.
// Mirrors Python's `_repeated_alternation`.
// Repeated alternation is outside Geno's safe regex subset. Equivalent atoms
// can be spelled differently (for example `a` and `[a]`), so comparing branch
// source text cannot prove that a backtracking expression is safe.
function _repeatedAlternation(pattern) {
    const n = pattern.length;
    let i = 0;
    while (i < n) {
        if (pattern[i] === "\\") { i += 2; continue; }
        if (pattern[i] === "[") {
            i++;
            while (i < n) {
                if (pattern[i] === "\\") { i += 2; continue; }
                if (pattern[i] === "]") { i++; break; }
                i++;
            }
            continue;
        }
        if (pattern[i] !== "(") { i++; continue; }

        const groupStart = i;
        let depth = 1;
        let hasAlternation = false;
        let inCharClass = false;
        let j = i + 1;
        while (j < n && depth > 0) {
            const ch = pattern[j];
            if (ch === "\\") { j += 2; continue; }
            if (inCharClass) {
                if (ch === "]") inCharClass = false;
                j++;
                continue;
            }
            if (ch === "[") inCharClass = true;
            else if (ch === "(") depth++;
            else if (ch === ")") {
                depth--;
                if (depth === 0) break;
            } else if (ch === "|") hasAlternation = true;
            j++;
        }

        if (depth !== 0) return null;

        let quantIdx = j + 1;
        while (quantIdx < n && (pattern[quantIdx] === " " || pattern[quantIdx] === "\t")) quantIdx++;
        if (
            hasAlternation &&
            quantIdx < n &&
            (pattern[quantIdx] === "+" || pattern[quantIdx] === "*" ||
                pattern[quantIdx] === "?" || pattern[quantIdx] === "{")
        ) return pattern.slice(groupStart, j + 1);

        // Continue inside this group so quantified nested groups are checked.
        i = groupStart + 1;
    }
    return null;
}

function _regexCharClassEnd(pattern, start) {
    let i = start + 1;
    while (i < pattern.length) {
        if (pattern[i] === "\\") { i += 2; continue; }
        if (pattern[i] === "]") return i;
        i++;
    }
    return null;
}

function _regexGroupEnd(pattern, start) {
    let depth = 1;
    let i = start + 1;
    while (i < pattern.length) {
        if (pattern[i] === "\\") { i += 2; continue; }
        if (pattern[i] === "[") {
            const classEnd = _regexCharClassEnd(pattern, i);
            if (classEnd === null) return null;
            i = classEnd + 1;
            continue;
        }
        if (pattern[i] === "(") depth++;
        else if (pattern[i] === ")") {
            depth--;
            if (depth === 0) return i;
        }
        i++;
    }
    return null;
}

function _regexQuantifierEnd(pattern, start) {
    if (start >= pattern.length) return null;
    if (pattern[start] === "*" || pattern[start] === "+" || pattern[start] === "?") {
        const marker = pattern[start];
        let end = start + 1;
        if (end < pattern.length && pattern[end] === "?") end++;
        return { end, ambiguous: true, canConsume: true, required: marker === "+" };
    }
    if (pattern[start] !== "{" || start + 1 >= pattern.length) return null;

    let i = start + 1;
    while (i < pattern.length && _isAsciiRegexDigit(pattern[i])) i++;
    const hasComma = i < pattern.length && pattern[i] === ",";
    const minimumText = pattern.slice(start + 1, i).replace(/^0+/, "");
    let maximumText = minimumText;
    if (hasComma) {
        i++;
        const maximumStart = i;
        while (i < pattern.length && _isAsciiRegexDigit(pattern[i])) i++;
        maximumText = pattern.slice(maximumStart, i).replace(/^0+/, "");
    }
    if (i >= pattern.length || pattern[i] !== "}") return null;
    let end = i + 1;
    if (end < pattern.length && pattern[end] === "?") end++;
    const required = minimumText !== "" && minimumText !== "0";
    const canConsume = required || (hasComma && maximumText !== "0");
    return { end, ambiguous: hasComma, canConsume, required };
}

function _regexCharClassKey(pattern, start, end) {
    const content = pattern.slice(start + 1, end);
    const codePoints = Array.from(content);
    if (codePoints.length === 1) return "literal:" + content;
    if (codePoints.length === 2 && codePoints[0] === "\\") return "literal:" + codePoints[1];
    return "class:" + content;
}

function _regexQuantifiedAtomsOverlap(left, right) {
    if (left === right) return true;
    if (left === "literal:." || right === "literal:.") return true;
    return !left.startsWith("literal:") || !right.startsWith("literal:");
}


function _followedRegexRepeat(pattern) {
    let previousKey = null;
    let previousText = "";
    let i = 0;
    while (i < pattern.length) {
        const ch = pattern[i];
        let key;
        let atomEnd;

        if (ch === "|") {
            previousKey = null;
            i++;
            continue;
        }
        if (ch === "\\") {
            if (i + 1 >= pattern.length) return null;
            key = "escape:" + pattern[i + 1];
            atomEnd = i + 2;
        } else if (ch === "[") {
            const classEnd = _regexCharClassEnd(pattern, i);
            if (classEnd === null) return null;
            key = _regexCharClassKey(pattern, i, classEnd);
            atomEnd = classEnd + 1;
        } else if (ch === "(") {
            const groupEnd = _regexGroupEnd(pattern, i);
            if (groupEnd === null) return null;
            const followed = _followedRegexRepeat(pattern.slice(i + 1, groupEnd));
            if (followed !== null) return followed;
            key = "group:" + pattern.slice(i + 1, groupEnd);
            atomEnd = groupEnd + 1;
        } else if (ch === ")" || ch === "^" || ch === "$") {
            i++;
            continue;
        } else {
            const codePoint = pattern.codePointAt(i);
            const literal = String.fromCodePoint(codePoint);
            key = "literal:" + literal;
            atomEnd = i + literal.length;
        }

        const quantifier = _regexQuantifierEnd(pattern, atomEnd);
        let quantifierEnd;
        let ambiguous;
        let canConsume;
        let required;
        if (quantifier === null) {
            quantifierEnd = atomEnd;
            ambiguous = false;
            canConsume = true;
            required = true;
        } else {
            ({ end: quantifierEnd, ambiguous, canConsume, required } = quantifier);
        }

        if (
            previousKey !== null
            && canConsume
            && _regexQuantifiedAtomsOverlap(previousKey, key)
        ) {
            return [previousText, pattern.slice(i, quantifierEnd)];
        }
        if (previousKey !== null && required) previousKey = null;
        if (ambiguous && canConsume) {
            previousKey = key;
            previousText = pattern.slice(i, quantifierEnd);
        }
        i = quantifierEnd;
    }
    return null;
}

function _hasRegexAlternationWithQuantifier(pattern) {
    let hasAlternation = false;
    let hasQuantifier = false;
    let i = 0;
    while (i < pattern.length) {
        if (pattern[i] === "\\") { i += 2; continue; }
        if (pattern[i] === "[") i = _regexCharClassEnd(pattern, i) || pattern.length;
        else if (pattern[i] === "|") hasAlternation = true;
        else if ("^*+?{".includes(pattern[i])) hasQuantifier = true;
        i++;
    }
    return hasAlternation && hasQuantifier;
}

function _validateRegexPattern(pattern, funcName) {
    if (typeof pattern !== "string") {
        throw new Error(funcName + ": pattern must be a string");
    }
    if (_stringLength(pattern) > _MAX_REGEX_PATTERN_LEN) {
        throw new Error(
            funcName + ": pattern too long (max " + _MAX_REGEX_PATTERN_LEN + " chars)"
        );
    }
    const backreference = pattern.match(_BACKREF_RE);
    if (backreference !== null) {
        throw new Error(
            funcName + ": the backreference '" + backreference[0] + "' " + _REGEX_TOO_SLOW
        );
    }
    if (_regexGroupDepthExceedsLimit(pattern)) {
        throw new Error(
            funcName + ": group nesting too deep (max " + _MAX_REGEX_GROUP_DEPTH + ")"
        );
    }
    const problem = _unsupportedRegexConstruct(pattern);
    if (problem !== null) throw new Error(funcName + ": " + problem);
    let repeated = _nestedQuantifier(pattern);
    if (repeated !== null) {
        throw new Error(
            funcName + ": repeating '" + repeated + "', which has a quantifier inside, " +
            _REGEX_TOO_SLOW
        );
    }
    repeated = _repeatedAlternation(pattern);
    if (repeated !== null) {
        throw new Error(
            funcName + ": repeating '" + repeated + "', which has '|' inside, " +
            _REGEX_TOO_SLOW
        );
    }
    const followed = _followedRegexRepeat(pattern);
    if (followed !== null) {
        throw new Error(
            funcName + ": '" + followed[1] + "' after '" + followed[0] + "' " +
            _REGEX_TOO_SLOW + "; a repeated part must end the pattern or its group, " +
            "unless it and the next part are different plain characters, as in 'a*b'"
        );
    }
    if (_countVariableRegexQuantifiers(pattern) > 1) {
        throw new Error(
            funcName + ": more than one variable quantifier " +
            "(*, +, ?, {m,} or {m,n}) " + _REGEX_TOO_SLOW
        );
    }
    if (_countRegexAlternationSites(pattern) > 1) {
        throw new Error(funcName + ": '|' in more than one place " + _REGEX_TOO_SLOW);
    }
    if (_hasRegexAlternationWithQuantifier(pattern)) {
        throw new Error(
            funcName + ": '|' together with '^' or a quantifier " + _REGEX_TOO_SLOW
        );
    }
}

function _validateRegexText(text, funcName, argName) {
    const name = argName || "text";
    if (typeof text !== "string") {
        throw new Error(funcName + ": " + name + " must be a string");
    }
    if (_stringLength(text) > _MAX_REGEX_TEXT_LEN) {
        throw new Error(
            funcName + ": " + name + " too long (max " + _MAX_REGEX_TEXT_LEN + " chars)"
        );
    }
}

function _expandRegexReplacement(replacement, match, totalBefore) {
    const pieces = [];
    let literal = "";
    let added = 0;

    function flushLiteral() {
        if (literal === "") return;
        const size = _stringLength(literal);
        _checkStringResultSize("regex_replace", totalBefore + added + size);
        pieces.push(literal);
        added += size;
        literal = "";
    }

    for (let i = 0; i < replacement.length; i++) {
        if (
            replacement[i] === "\\" &&
            i + 1 < replacement.length &&
            replacement[i + 1] !== "0" && _isAsciiRegexDigit(replacement[i + 1])
        ) {
            flushLiteral();
            let end = i + 1;
            while (end < replacement.length && _isAsciiRegexDigit(replacement[end])) end += 1;
            const groupIndex = Number(replacement.slice(i + 1, end));
            if (!Number.isSafeInteger(groupIndex) || groupIndex >= match.length) {
                throw new Error("regex_replace: invalid replacement group reference");
            }
            const value = match[groupIndex] === undefined ? "" : match[groupIndex];
            const size = _stringLength(value);
            _checkStringResultSize("regex_replace", totalBefore + added + size);
            pieces.push(value);
            added += size;
            i = end - 1;
        } else {
            // Dollar signs and non-reference backslashes are literals in the
            // portable Geno replacement dialect.
            literal += replacement[i];
        }
    }
    flushLiteral();
    return { text: pieces.join(""), size: added };
}

function _advanceRegexEmptyMatchIndex(text, index) {
    if (index >= text.length) return index + 1;
    const codePoint = text.codePointAt(index);
    return index + (codePoint > 0xFFFF ? 2 : 1);
}

// Calls onMatch(match, index) for every match of `re`, as Python's re.finditer
// finds them: after an empty match it looks for a non-empty one at the same
// index before moving on. Only a lazy quantifier (`a??`) prefers the empty
// match where a non-empty one exists.
function _forEachRegexMatch(re, text, onMatch) {
    let atStart = null;
    let afterStart = null;
    if (/[*+?}]\?/.test(re.source)) {
        // The assertion refuses a match that ends where it began: at the
        // start of the text, or one character after it.
        const body = "(?:" + re.source + ")";
        atStart = new RegExp(body + "(?!^)", "uy");
        afterStart = new RegExp(body + "(?<!^[^])", "uy");
    }
    let match;
    while ((match = re.exec(text)) !== null) {
        const index = match.index;
        onMatch(match, index);
        if (match[0] !== "") continue;
        re.lastIndex = _advanceRegexEmptyMatchIndex(text, index);
        if (atStart === null || index >= text.length) continue;
        // Search from one character before `index`, so that `^` cannot match
        // there and no more than that character is scanned again.
        let from = _GENO_MATH.max(index - 1, 0);
        if (from > 0 && text.codePointAt(from - 1) > 0xFFFF) from -= 1;
        const nonEmpty = index === 0 ? atStart : afterStart;
        nonEmpty.lastIndex = index - from;
        const longer = nonEmpty.exec(text.slice(from));
        if (longer === null) continue;
        onMatch(longer, index);
        re.lastIndex = index + longer[0].length;
    }
}

function regex_match(pattern, text) {
    _requireCap("regex", "regex_match");
    _validateRegexPattern(pattern, "regex_match");
    _validateRegexText(text, "regex_match");
    try {
        const re = new RegExp(pattern, "u");
        const m = text.match(re);
        if (m === null) return None_;
        return Some(m[0]);
    } catch (e) {
        throw new Error("regex_match: invalid pattern: " + e.message);
    }
}

function regex_find_all(pattern, text) {
    _requireCap("regex", "regex_find_all");
    _validateRegexPattern(pattern, "regex_find_all");
    _validateRegexText(text, "regex_find_all");
    let re;
    try {
        re = new RegExp(pattern, "gu");
    } catch (e) {
        throw new Error("regex_find_all: invalid pattern: " + e.message);
    }
    const result = [];
    _forEachRegexMatch(re, text, (match) => {
        const value = match[0];
        _checkStringResultSize("regex_find_all", _stringLength(value));
        _checkCollectionKind("List", result.length + 1);
        result.push(value);
    });
    return result;
}

function regex_replace(pattern, replacement, text) {
    _requireCap("regex", "regex_replace");
    _validateRegexPattern(pattern, "regex_replace");
    _validateRegexText(replacement, "regex_replace", "replacement");
    _validateRegexText(text, "regex_replace");
    let re;
    try {
        re = new RegExp(pattern, "gu");
    } catch (e) {
        throw new Error("regex_replace: invalid pattern: " + e.message);
    }
    const pieces = [];
    let total = 0;
    let lastEnd = 0;
    _forEachRegexMatch(re, text, (match, index) => {
        const prefix = text.slice(lastEnd, index);
        const prefixSize = _stringLength(prefix);
        _checkStringResultSize("regex_replace", total + prefixSize);
        const expanded = _expandRegexReplacement(
            replacement, match, total + prefixSize
        );
        pieces.push(prefix);
        pieces.push(expanded.text);
        total += prefixSize + expanded.size;
        lastEnd = index + match[0].length;
    });
    const tail = text.slice(lastEnd);
    const tailSize = _stringLength(tail);
    _checkStringResultSize("regex_replace", total + tailSize);
    pieces.push(tail);
    return pieces.join("");
}

// =============================================================================
// JSON Builtins
// =============================================================================

function _jsonFloatToString(value, errorMessage) {
    if (!_GENO_NUMBER.isFinite(value)) {
        throw new Error(errorMessage);
    }
    return _formatFloat(value);
}

function _jsonStringLiteral(value) {
    return _escapeJsonAscii(_GENO_JSON.stringify(value));
}

// The errors, their order and their positions (in code points) are those of
// Python's json module: the text is an `Err` value the program can observe.
function _jsonParseError(parser, message, index = parser.index) {
    const before = _stringCodePoints(parser.text.slice(0, index));
    const line = before.filter((ch) => ch === "\n").length + 1;
    const column = before.length - before.lastIndexOf("\n");
    throw new Error(`${message}: line ${line} column ${column} (char ${before.length})`);
}

function _jsonSkipWhitespace(parser) {
    while (parser.index < parser.text.length) {
        const ch = parser.text[parser.index];
        if (ch !== " " && ch !== "\n" && ch !== "\r" && ch !== "\t") return;
        parser.index += 1;
    }
}

function _jsonParseLiteral(parser, literal, value) {
    if (!parser.text.startsWith(literal, parser.index)) {
        _jsonParseError(parser, "Expecting value");
    }
    parser.index += literal.length;
    return value;
}

function _jsonParseConstant(parser, name) {
    if (!parser.text.startsWith(name, parser.index)) return;
    throw new Error("Invalid JSON constant: " + name);
}

function _jsonParseStringToken(parser) {
    const text = parser.text;
    const start = parser.index;
    let i = start + 1;
    while (i < text.length && text[i] !== "\"") {
        if (text[i] < " ") _jsonParseError(parser, "Invalid control character at", i);
        if (text[i] !== "\\") {
            i += 1;
        } else if (text[i + 1] === "u") {
            if (!/^[0-9a-fA-F]{4}$/.test(text.slice(i + 2, i + 6))) {
                _jsonParseError(parser, "Invalid \\uXXXX escape", i + 1);
            }
            i += 6;
        } else if (i + 1 < text.length && !"\"\\/bfnrt".includes(text[i + 1])) {
            _jsonParseError(parser, "Invalid \\escape", i);
        } else {
            i += 2;
        }
    }
    if (i >= text.length) _jsonParseError(parser, "Unterminated string starting at", start);
    parser.index = i + 1;
    return _GENO_JSON.parse(text.slice(start, parser.index));
}

function _jsonParseNumber(parser) {
    const rest = parser.text.slice(parser.index);
    const match = /^-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?/.exec(rest);
    if (match === null) {
        _jsonParseConstant(parser, "-Infinity");
        _jsonParseError(parser, "Expecting value");
    }
    const token = match[0];
    parser.index += token.length;
    const isInt = !/[.eE]/.test(token);
    if (isInt) {
        if (parser.wideInts && !_GENO_NUMBER.isSafeInteger(_GENO_NUMBER(token))) {
            // Enforce the language-wide integer size limit consistently with
            // the Python backends before treating a wide literal as a Float.
            const digits = token.startsWith("-") ? token.slice(1) : token;
            if (3 * (digits.length - 1) >= _MAX_INTEGER_BITS) {
                throw new Error(
                    `Integer exceeds maximum size (more than ${_MAX_INTEGER_BITS} bits)`
                );
            }
            if (digits.length * 4 > _MAX_INTEGER_BITS) {
                const bits = BigInt(digits).toString(2).length;
                if (bits > _MAX_INTEGER_BITS) {
                    throw new Error(`Integer exceeds maximum size (${bits} bits)`);
                }
            }
            // json_decode: a Float may hold it, as on the other backends; an
            // Int or a JsonValue still cannot (_genoJsonFrom decides).
            parser.sawWideInt = true;
            return { _tag: "JsonInt", value: _GENO_NUMBER(token), _genoWideInt: true };
        }
        return {
            _tag: "JsonInt",
            value: _fromSafeJsBigInt(BigInt(token), "json_parse integer literal"),
        };
    }
    const value = _GENO_NUMBER(token);
    if (!_GENO_NUMBER.isFinite(value)) parser.sawNonFinite = true;
    return { _tag: "JsonFloat", value };
}

// Step over the comma after an array item or object entry.
function _jsonParseComma(parser, close, kind) {
    if (parser.text[parser.index] !== ",") {
        _jsonParseError(parser, "Expecting ',' delimiter");
    }
    const comma = parser.index;
    parser.index += 1;
    _jsonSkipWhitespace(parser);
    if (parser.text[parser.index] === close) {
        _jsonParseError(parser, "Illegal trailing comma before end of " + kind, comma);
    }
}

function _jsonParseArray(parser) {
    parser.index += 1;
    const items = [];
    _jsonSkipWhitespace(parser);
    if (parser.text[parser.index] === "]") {
        parser.index += 1;
        return { _tag: "JsonArray", items };
    }
    while (true) {
        const item = _jsonParseValue(parser);
        _checkCollectionKind("List", items.length + 1);
        items.push(item);
        _jsonSkipWhitespace(parser);
        const ch = parser.text[parser.index];
        if (ch === "]") {
            parser.index += 1;
            return { _tag: "JsonArray", items };
        }
        _jsonParseComma(parser, "]", "array");
    }
}

function _jsonParseObject(parser) {
    parser.index += 1;
    const entries = [];
    const entryIndexes = new _GENO_MAP();
    _jsonSkipWhitespace(parser);
    if (parser.text[parser.index] === "}") {
        parser.index += 1;
        return { _tag: "JsonObject", entries };
    }
    while (true) {
        if (parser.text[parser.index] !== "\"") {
            _jsonParseError(parser, "Expecting property name enclosed in double quotes");
        }
        const key = _jsonParseStringToken(parser);
        _checkCollectionKind("String", _stringLength(key));
        _jsonSkipWhitespace(parser);
        if (parser.text[parser.index] !== ":") {
            _jsonParseError(parser, "Expecting ':' delimiter");
        }
        parser.index += 1;
        const value = _jsonParseValue(parser);
        if (entryIndexes.has(key)) {
            entries[entryIndexes.get(key)][1] = value;
        } else {
            _checkCollectionKind("Map", entries.length + 1);
            entryIndexes.set(key, entries.length);
            entries.push([key, value]);
        }
        _jsonSkipWhitespace(parser);
        const ch = parser.text[parser.index];
        if (ch === "}") {
            parser.index += 1;
            return { _tag: "JsonObject", entries };
        }
        _jsonParseComma(parser, "}", "object");
    }
}

function _jsonParseValue(parser) {
    _jsonSkipWhitespace(parser);
    const ch = parser.text[parser.index];
    if (ch === "\"") {
        const value = _jsonParseStringToken(parser);
        _checkCollectionKind("String", _stringLength(value));
        return { _tag: "JsonString", value };
    }
    if (ch === "{") return _jsonParseObject(parser);
    if (ch === "[") return _jsonParseArray(parser);
    if (ch === "t") return _jsonParseLiteral(parser, "true", { _tag: "JsonBool", value: true });
    if (ch === "f") return _jsonParseLiteral(parser, "false", { _tag: "JsonBool", value: false });
    if (ch === "n") return _jsonParseLiteral(parser, "null", { _tag: "JsonNull" });
    if (ch === "-" || (ch >= "0" && ch <= "9")) return _jsonParseNumber(parser);
    _jsonParseConstant(parser, "NaN");
    _jsonParseConstant(parser, "Infinity");
    _jsonParseError(parser, "Expecting value");
}

const _MAX_JSON_NESTING_DEPTH = 128;

function _ensureJsonNestingLimit(text) {
    let depth = 0;
    let inString = false;
    let escaped = false;
    for (const ch of text) {
        if (inString) {
            if (escaped) escaped = false;
            else if (ch === "\\") escaped = true;
            else if (ch === '"') inString = false;
            continue;
        }
        if (ch === '"') {
            inString = true;
        } else if (ch === "[" || ch === "{") {
            depth += 1;
            if (depth > _MAX_JSON_NESTING_DEPTH) {
                throw new Error(
                    "json_parse: input nested too deeply (max "
                    + _MAX_JSON_NESTING_DEPTH + ")",
                );
            }
        } else if ((ch === "]" || ch === "}") && depth > 0) {
            depth -= 1;
        }
    }
}

// Call visit() on every node of a parsed document.
function _jsonForEachNode(node, visit) {
    const items = [node];
    while (items.length > 0) {
        const item = items.pop();
        visit(item);
        // One push per child: spreading a large array into one call would
        // pass more arguments than the engine allows.
        if (item._tag === "JsonArray") {
            for (const child of item.items) items.push(child);
        } else if (item._tag === "JsonObject") {
            for (const [, child] of item.entries) items.push(child);
        }
    }
}

function _jsonParseText(text, parser = { text, index: 0 }) {
    if (text[0] === "\uFEFF") {
        _jsonParseError(parser, "Unexpected UTF-8 BOM (decode using utf-8-sig)");
    }
    const value = _jsonParseValue(parser);
    _jsonSkipWhitespace(parser);
    if (parser.index !== text.length) _jsonParseError(parser, "Extra data");
    // Checked last: a syntax error further on, or a later duplicate key that
    // drops the number, comes first on the Python backends.
    if (parser.sawNonFinite) {
        _jsonForEachNode(value, (node) => {
            if (node._tag === "JsonFloat" && !_GENO_NUMBER.isFinite(node.value)) {
                throw new Error("json_parse: non-finite JSON number");
            }
        });
    }
    return value;
}

// An integer literal past the safe range, as json_parse reports one.
const _GENO_JSON_WIDE_INT_ERROR = "json_parse integer literal exceeds JavaScript safe integer range";

function _genoJsonRejectWideInts(node) {
    _jsonForEachNode(node, (item) => {
        if (item._genoWideInt) throw new _GenoJsonMismatch(_GENO_JSON_WIDE_INT_ERROR);
    });
}

function _jsonValueToString(value, context) {
    let text = "";
    // What is still to be written, the next part last: text or a JsonValue.
    const pending = [value];
    while (pending.length > 0) {
        const next = pending.pop();
        if (typeof next === "string") {
            text += next;
            continue;
        }
        if (!next || !next._tag) {
            throw new Error(`${context}: expected JsonValue`);
        }
        switch (next._tag) {
            case "JsonNull":
                text += "null";
                break;
            case "JsonBool":
                text += next.value ? "true" : "false";
                break;
            case "JsonInt":
                text += _GENO_STRING(_requireSafeJsInt(next.value, `${context} JsonInt`));
                break;
            case "JsonFloat":
                text += _jsonFloatToString(
                    next.value,
                    `${context}: JsonFloat must be finite`,
                );
                break;
            case "JsonString":
                text += _jsonStringLiteral(next.value);
                break;
            case "JsonArray":
                text += "[";
                pending.push("]");
                for (let index = next.items.length - 1; index >= 0; index -= 1) {
                    pending.push(next.items[index]);
                    if (index > 0) pending.push(",");
                }
                break;
            case "JsonObject": {
                // The last duplicate key wins, at its first position, as in the
                // Python serializer.
                const entries = new _GENO_MAP();
                for (const [key, entry] of next.entries) {
                    // One that is replaced must still be a value JSON can hold.
                    if (entries.has(key)) _jsonValueToString(entries.get(key), context);
                    entries.set(key, entry);
                }
                text += "{";
                const parts = [];
                for (const [key, entry] of entries) {
                    parts.push((parts.length === 0 ? "" : ",") + _jsonStringLiteral(key) + ":", entry);
                }
                pending.push("}");
                while (parts.length > 0) pending.push(parts.pop());
                break;
            }
            default:
                throw new Error(`${context}: unknown JsonValue constructor: ${next._tag}`);
        }
    }
    return text;
}

function _escapeJsonAscii(text) {
    let result = "";
    for (const ch of _stringCodePoints(text)) {
        const cp = ch.codePointAt(0);
        if (cp < 0x7f) {
            result += ch;
        } else if (cp <= 0xffff) {
            result += "\\u" + cp.toString(16).padStart(4, "0");
        } else {
            const shifted = cp - 0x10000;
            const high = 0xd800 + (shifted >> 10);
            const low = 0xdc00 + (shifted & 0x3ff);
            result += "\\u" + high.toString(16).padStart(4, "0");
            result += "\\u" + low.toString(16).padStart(4, "0");
        }
    }
    return result;
}

function json_parse(text) {
    try {
        const value = _genoQuietly(() => {
            _ensureJsonNestingLimit(text);
            return _jsonParseText(text);
        });
        return _checkCollectionSize({ _tag: "Ok", value });
    } catch (e) {
        const message = String(e.message);
        if (
            message.includes("size exceeds limit")
            || message.startsWith("Integer exceeds maximum size (")
        ) {
            throw _genoRestack(e);
        }
        return _checkCollectionSize(Err(e.message));
    }
}

function json_stringify(value) {
    _checkCollectionSize(value);
    const result = _jsonValueToString(value, "json_stringify");
    _checkStringResultSize("json_stringify", _stringLength(result));
    return result;
}

function json_stringify_pretty(value, indent) {
    if (!Number.isInteger(indent)) {
        throw new Error("json_stringify_pretty: indent must be Int");
    }
    _checkCollectionSize(value);
    const width = indent <= 0 ? 0 : _GENO_MATH.min(indent, 10);
    const result = _jsonValueToPrettyString(value, width, 0);
    _checkStringResultSize("json_stringify_pretty", _stringLength(result));
    return result;
}

function _jsonValueToPrettyString(value, indent, depth) {
    const context = "json_stringify_pretty";
    if (!value || !value._tag) {
        throw new Error(`${context}: expected JsonValue`);
    }
    if (value._tag === "JsonString") return _GENO_JSON.stringify(value.value);
    const object = value._tag === "JsonObject";
    if (!object && value._tag !== "JsonArray") {
        return _jsonValueToString(value, context);
    }
    // Last duplicate key wins, retaining its first insertion position, as in
    // the Python serializer; a Map also treats __proto__ as ordinary data.
    const items = object ? [...new _GENO_MAP(value.entries)] : value.items;
    const open = object ? "{" : "[";
    const close = object ? "}" : "]";
    if (items.length === 0) return open + close;
    const padding = " ".repeat(indent * (depth + 1));
    const pieces = items.map((item) => {
        const child = object ? item[1] : item;
        const key = object ? _GENO_JSON.stringify(item[0]) + (indent ? ": " : ":") : "";
        return key + _jsonValueToPrettyString(child, indent, depth + 1);
    });
    if (!indent) return open + pieces.join(",") + close;
    return open + "\n" + padding + pieces.join(",\n" + padding)
        + "\n" + " ".repeat(indent * depth) + close;
}

// Typed JSON (proposal 0021): json_decode and json_encode. The compiler
// passes each call the codec of its type (geno/json_shape.py): a shape and
// the user types it reaches. Decoding is json_parse followed by a walk of the
// JsonValue tree and the shape together; encoding is the reverse walk
// followed by json_stringify, so parsing, size limits and number rules are
// theirs. The walk mirrors _geno_json_from and _geno_json_to in the Python
// runtime, message for message.

// === Field Defaults ===
// Defining type scope + constructor + field -> zero-arg default factory.
const _GENO_FIELD_DEFAULTS = new _GENO_MAP();

// === Typed JSON ===
// Defining type scope and constructor name -> constructor function.
const _GENO_JSON_CTORS = new _GENO_MAP([
    [".HttpResponse", HttpResponse],
    [".HttpRequest", HttpRequest],
    [".ProcessResult", ProcessResult],
    [".FileKindFile", FileKindFile],
    [".FileKindDirectory", FileKindDirectory],
    [".FileKindSymlink", FileKindSymlink],
    [".FileKindOther", FileKindOther],
    [".FileMetadata", FileMetadata],
]);
const _GENO_JSON_KINDS = {
    JsonString: "String", JsonInt: "Int", JsonFloat: "Float", JsonBool: "Bool",
    JsonNull: "null", JsonArray: "array", JsonObject: "object",
};
class _GenoJsonMismatch extends Error {}

function _genoJsonPath(path) {
    const parts = [];
    while (path !== null) {
        parts.push(path[1]);
        path = path[0];
    }
    return "$" + parts.reverse().join("");
}
function _genoJsonKey(key) {
    return /^[A-Za-z_][A-Za-z0-9_]*$/.test(key) ? "." + key : "[" + _GENO_JSON.stringify(key) + "]";
}
function _genoJsonFail(path, message) {
    throw new _GenoJsonMismatch(_genoJsonPath(path) + ": " + message);
}
function _genoJsonExpected(path, wanted, tag) {
    _genoJsonFail(path, "expected " + wanted + ", got " + _GENO_JSON_KINDS[tag]);
}
function _genoJsonOneOf(names) {
    return "one of " + names.map((name) => _GENO_JSON.stringify(name)).join(", ");
}
// A JsonObject's entries by key (json_parse keeps the last duplicate).
function _genoJsonObject(node) {
    return new _GENO_MAP(node.entries);
}
const _MAX_JSON_DECODE_DEPTH = 320;

function _genoJsonFields(entries, fields, types, path, visit, depth, scope, constructor, rejectUnknown, isUnion) {
    if (rejectUnknown) {
        const known = new _GENO_SET(fields.map((field) => field[2]));
        if (isUnion) known.add("type");
        for (const key of entries.keys()) {
            if (!known.has(key)) {
                _genoJsonFail(path, "unknown field " + _GENO_JSON.stringify(key));
            }
        }
    }
    const values = [];
    for (const [genoName, shape, wireName, hasDefault] of fields) {
        if (entries.has(wireName)) {
            values.push(_genoJsonFrom(entries.get(wireName), shape, types,
                [path, _genoJsonKey(wireName)], visit, depth));
        } else if (hasDefault) {
            visit(depth, true);
            values.push(_GENO_FIELD_DEFAULTS.get(scope + "." + constructor + "." + genoName)());
        } else if (shape[0] === "option") {
            // An absent field is an absent value.
            visit(depth, true);
            values.push(None_);
        } else {
            _genoJsonFail(path, "missing field " + _GENO_JSON.stringify(wireName));
        }
    }
    return values;
}
function _genoJsonFrom(node, shape, types, path, visit, depth) {
    visit(depth, false);
    depth += 1;
    const kind = shape[0];
    const tag = node._tag;
    if (kind === "json") {
        if (visit.wide) _genoJsonRejectWideInts(node);
        return node;
    }
    if (kind === "string") {
        if (tag !== "JsonString") _genoJsonExpected(path, "String", tag);
        return node.value;
    }
    if (kind === "int") {
        if (tag !== "JsonInt") _genoJsonExpected(path, "Int", tag);
        if (node._genoWideInt) throw new _GenoJsonMismatch(_GENO_JSON_WIDE_INT_ERROR);
        return node.value;
    }
    if (kind === "float") {
        if (tag !== "JsonFloat" && tag !== "JsonInt") _genoJsonExpected(path, "Float", tag);
        if (node._genoWideInt && !_GENO_NUMBER.isFinite(node.value)) {
            _genoJsonFail(path, "expected Float, got an Int out of its range");
        }
        return node.value;
    }
    if (kind === "bool") {
        if (tag !== "JsonBool") _genoJsonExpected(path, "Bool", tag);
        return node.value;
    }
    if (kind === "unit") {
        if (tag !== "JsonNull") _genoJsonExpected(path, "null", tag);
        return null;
    }
    if (kind === "option") {
        if (tag === "JsonNull") return None_;
        visit(depth, true);
        return Some(_genoJsonFrom(node, shape[1], types, path, visit, depth));
    }
    if (kind === "list" || kind === "array" || kind === "vec" || kind === "set") {
        if (tag !== "JsonArray") _genoJsonExpected(path, "array", tag);
        const items = node.items.map(
            (item, index) => _genoJsonFrom(item, shape[1], types, [path, "[" + index + "]"], visit, depth));
        if (kind === "list") return items;
        if (kind === "array") return array_from_list(items);
        if (kind === "vec") return vec_from_list(items);
        return set_from_list(items);
    }
    if (kind === "tuple") {
        if (tag !== "JsonArray") _genoJsonExpected(path, "array", tag);
        if (node.items.length !== shape[1].length) {
            _genoJsonFail(path, "expected an array of " + shape[1].length
                + " items, got " + node.items.length);
        }
        return node.items.map(
            (item, index) => _genoJsonFrom(item, shape[1][index], types, [path, "[" + index + "]"], visit, depth));
    }
    if (kind === "map") {
        if (tag !== "JsonObject") _genoJsonExpected(path, "object", tag);
        const pairs = [];
        for (const [key, value] of _genoJsonObject(node)) {
            pairs.push([key, _genoJsonFrom(value, shape[1], types, [path, _genoJsonKey(key)], visit, depth)]);
        }
        return _mapLiteral(pairs);
    }
    if (kind === "result") {
        const entries = tag === "JsonObject" ? _genoJsonObject(node) : new _GENO_MAP();
        if (entries.has("ok") === entries.has("err")) {
            _genoJsonFail(path, 'expected an object with "ok" or "err"');
        }
        if (entries.has("ok")) {
            return Ok(_genoJsonFrom(entries.get("ok"), shape[1], types, [path, ".ok"], visit, depth));
        }
        return Err(_genoJsonFrom(entries.get("err"), shape[2], types, [path, ".err"], visit, depth));
    }
    const described = types.get(shape[1]);
    if (described[0] === "enum") {
        if (tag !== "JsonString") _genoJsonExpected(path, "String", tag);
        for (const [constructor, wireTag] of described[1]) {
            if (wireTag === node.value) {
                return _GENO_JSON_CTORS.get(shape[2] + "." + constructor)();
            }
        }
        _genoJsonFail(path, "expected "
            + _genoJsonOneOf(described[1].map((entry) => entry[1]))
            + ", got " + _GENO_JSON.stringify(node.value));
    }
    if (tag !== "JsonObject") _genoJsonExpected(path, "object", tag);
    const entries = _genoJsonObject(node);
    if (described[0] === "record") {
        return _GENO_JSON_CTORS.get(shape[2] + "." + described[1])(
            ..._genoJsonFields(entries, described[2], types, path, visit, depth,
                shape[2], described[1], described[3], false));
    }
    if (!entries.has("type")) _genoJsonFail(path, 'missing field "type"');
    const chosen = entries.get("type");
    const typePath = [path, ".type"];
    if (chosen._tag !== "JsonString") _genoJsonExpected(typePath, "String", chosen._tag);
    for (const [constructor, wireTag, fields] of described[1]) {
        if (wireTag === chosen.value) {
            return _GENO_JSON_CTORS.get(shape[2] + "." + constructor)(
                ..._genoJsonFields(entries, fields, types, path, visit, depth,
                    shape[2], constructor, described[2], true));
        }
    }
    _genoJsonFail(typePath, "expected "
        + _genoJsonOneOf(described[1].map((variant) => variant[1]))
        + ", got " + _GENO_JSON.stringify(chosen.value));
}
function _genoJsonContainerDepth(depth) {
    if (depth >= _MAX_JSON_NESTING_DEPTH) {
        throw new Error("json_encode: value nested too deeply (max "
            + _MAX_JSON_NESTING_DEPTH + ")");
    }
    return depth + 1;
}
function _genoJsonTextSize(text) {
    // One or two UTF-16 code units per output character, before escapes.
    return _GENO_MATH.ceil(text.length / 2);
}
function _genoJsonReserveValue(value, depth, reserve) {
    const tag = value._tag;
    if (tag === "JsonArray") {
        depth = _genoJsonContainerDepth(depth);
        reserve(2 + _GENO_MATH.max(0, value.items.length - 1));
        for (const item of value.items) {
            _genoJsonReserveValue(item, depth, reserve);
        }
    } else if (tag === "JsonObject") {
        depth = _genoJsonContainerDepth(depth);
        // The last of duplicate keys is written, as on the Python backends.
        const entries = new _GENO_MAP(value.entries);
        reserve(2 + _GENO_MATH.max(0, entries.size - 1));
        for (const [key, item] of entries) {
            reserve(_genoJsonTextSize(key) + 3);
            _genoJsonReserveValue(item, depth, reserve);
        }
    } else if (tag === "JsonString") {
        reserve(_genoJsonTextSize(value.value) + 2);
    } else if (tag === "JsonBool") {
        reserve(value.value ? 4 : 5);
    } else if (tag === "JsonNull") {
        reserve(4);
    } else {
        reserve(1);
    }
}
function _genoJsonTo(value, shape, types, depth, reserve) {
    // Some wrappers do not add JSON nesting.
    while (shape[0] === "option") {
        if (value._tag === "None") {
            reserve(4);
            return JsonNull();
        }
        value = value.value;
        shape = shape[1];
    }
    const kind = shape[0];
    if (kind === "json") {
        _genoJsonReserveValue(value, depth, reserve);
        return value;
    }
    if (kind === "string") {
        reserve(_genoJsonTextSize(value) + 2);
        return JsonString(value);
    }
    if (kind === "int") {
        reserve(1);
        return JsonInt(value);
    }
    if (kind === "float") {
        reserve(1);
        if (!_GENO_NUMBER.isFinite(_GENO_NUMBER(value))) {
            throw new Error("json_encode: a Float must be finite");
        }
        return JsonFloat(_GENO_NUMBER(value));
    }
    if (kind === "bool") {
        reserve(value ? 4 : 5);
        return JsonBool(value);
    }
    if (kind === "unit") {
        reserve(4);
        return JsonNull();
    }
    if (kind === "unknown") throw new Error("json_encode: value is not of its declared type");
    if (kind !== "ref") depth = _genoJsonContainerDepth(depth);
    if (kind === "list" || kind === "array" || kind === "vec" || kind === "set") {
        if (kind === "array") value = array_to_list(value);
        else if (kind === "vec") value = vec_to_list(value);
        else if (kind === "set") value = set_to_list(value);
        reserve(2 + _GENO_MATH.max(0, value.length - 1));
        return JsonArray(value.map((item) => _genoJsonTo(item, shape[1], types, depth, reserve)));
    }
    if (kind === "tuple") {
        reserve(2 + _GENO_MATH.max(0, shape[1].length - 1));
        return JsonArray(value.map(
            (item, index) => _genoJsonTo(item, shape[1][index], types, depth, reserve)));
    }
    if (kind === "map") {
        const pairs = map_entries(value);
        reserve(2 + _GENO_MATH.max(0, pairs.length - 1));
        return JsonObject(pairs.map(([key, item]) => {
            reserve(_genoJsonTextSize(key) + 3);
            return [key, _genoJsonTo(item, shape[1], types, depth, reserve)];
        }));
    }
    if (kind === "result") {
        if (value._tag === "Ok") {
            reserve(7);
            return JsonObject([["ok", _genoJsonTo(value.value, shape[1], types, depth, reserve)]]);
        }
        reserve(8);
        return JsonObject([["err", _genoJsonTo(value.error, shape[2], types, depth, reserve)]]);
    }
    const described = types.get(shape[1]);
    if (described[0] === "enum") {
        for (const [constructor, wireTag] of described[1]) {
            if (value._tag === constructor) {
                reserve(_genoJsonTextSize(wireTag) + 2);
                return JsonString(wireTag);
            }
        }
        throw new Error("json_encode: value is not of its declared type");
    }
    depth = _genoJsonContainerDepth(depth);
    const variants = described[0] === "record"
        ? [[described[1], "", described[2]]]
        : described[1];
    for (const [constructor, wireTag, fields] of variants) {
        if (value._tag !== constructor) continue;
        let entries;
        if (described[0] === "record") {
            reserve(2 + _GENO_MATH.max(0, fields.length - 1));
            entries = [];
        } else {
            reserve(2 + fields.length + 7 + _genoJsonTextSize(wireTag) + 2);
            entries = [["type", JsonString(wireTag)]];
        }
        for (const [genoName, fieldShape, wireName] of fields) {
            reserve(_genoJsonTextSize(wireName) + 3);
            entries.push([wireName, _genoJsonTo(value[genoName], fieldShape, types, depth, reserve)]);
        }
        return JsonObject(entries);
    }
    throw new Error("json_encode: value is not of its declared type");
}
function _genoJsonReserve(name) {
    // Measure compact output as we walk, including each occurrence of a
    // shared input value. Final serialization still checks the exact size.
    let total = 0;
    return (size) => {
        total += size;
        _checkStringResultSize(name, total);
    };
}
function _genoJsonStringifyBounded(value, width, pretty, name) {
    const reserve = _genoJsonReserve(name);
    const pieces = [];
    function append(text) {
        let size = 0;
        for (const _ of text) size += 1;
        reserve(size);
        pieces.push(text);
    }
    function appendString(raw) {
        let size = 2; // Quotes.
        for (const char of raw) {
            const code = char.codePointAt(0);
            if (char === '"' || char === "\\" || "\b\f\n\r\t".includes(char)) {
                size += 2;
            } else if (code < 0x20 || (code >= 0xd800 && code <= 0xdfff)) {
                size += 6;
            } else if (!pretty && code >= 0x7f) {
                size += code > 0xffff ? 12 : 6;
            } else {
                size += 1;
            }
        }
        reserve(size);
        pieces.push(pretty ? _GENO_JSON.stringify(raw) : _jsonStringLiteral(raw));
    }
    function write(node, depth) {
        if (node._tag === "JsonString") {
            appendString(node.value);
            return;
        }
        const object = node._tag === "JsonObject";
        if (!object && node._tag !== "JsonArray") {
            append(_jsonValueToString(node, name));
            return;
        }
        // An object writes the last of duplicate keys, compact or pretty,
        // as the Python backends' json_encode does.
        const items = object ? new _GENO_MAP(node.entries) : node.items;
        append(object ? "{" : "[");
        let hasItems = false;
        for (const item of items) {
            if (hasItems) append(",");
            if (width) append("\n" + " ".repeat(width * (depth + 1)));
            hasItems = true;
            if (object) {
                appendString(item[0]);
                append(width ? ": " : ":");
            }
            write(object ? item[1] : item, depth + 1);
        }
        if (hasItems && width) append("\n" + " ".repeat(width * depth));
        append(object ? "}" : "]");
    }
    _checkCollectionSize(value);
    write(value, 0);
    return pieces.join("");
}
function _genoJsonCodec(name, shape, types) {
    if (shape === undefined || shape === null) {
        throw new Error(name + " needs the type it works on: call it directly, in checked code");
    }
    return new _GENO_MAP(types || []);
}
function json_decode(text, shape, types) {
    const known = _genoJsonCodec("json_decode", shape, types);
    // As json_parse, except that an integer literal past the safe range is
    // kept for a Float to take (json_parse itself rejects one).
    const parser = { text, index: 0, wideInts: true, sawWideInt: false };
    let parsed;
    try {
        const value = _genoQuietly(() => {
            _ensureJsonNestingLimit(text);
            return _jsonParseText(text, parser);
        });
        parsed = _checkCollectionSize({ _tag: "Ok", value });
    } catch (e) {
        const message = String(e.message);
        if (
            message.includes("size exceeds limit")
            || message.startsWith("Integer exceeds maximum size (")
        ) {
            throw _genoRestack(e);
        }
        return _checkCollectionSize(Err(e.message));
    }

    let extraValues = 0;
    function visit(depth, extra) {
        if (depth >= _MAX_JSON_DECODE_DEPTH) {
            _genoJsonFail(null, "decoded value nested too deeply");
        }
        if (extra) {
            extraValues += 1;
            _checkCollectionKind("Decoded JSON", extraValues);
        }
    }
    try {
        if (parser.sawWideInt) visit.wide = true;
        return Ok(_genoJsonFrom(parsed.value, shape, known, null, visit, 0));
    } catch (error) {
        if (error instanceof _GenoJsonMismatch) return Err(error.message);
        throw error;
    }
}
function json_encode(value, shape, types) {
    const known = _genoJsonCodec("json_encode", shape, types);
    const reserve = _genoJsonReserve("json_encode");
    const node = _genoJsonTo(value, shape, known, 0, reserve);
    return _genoJsonStringifyBounded(node, 0, false, "json_encode");
}
function json_encode_pretty(value, indent, shape, types) {
    const known = _genoJsonCodec("json_encode_pretty", shape, types);
    if (!_GENO_NUMBER.isInteger(indent)) {
        throw new Error("json_stringify_pretty: indent must be Int");
    }
    const reserve = _genoJsonReserve("json_encode_pretty");
    const node = _genoJsonTo(value, shape, known, 0, reserve);
    const width = indent <= 0 ? 0 : _GENO_MATH.min(indent, 10);
    return _genoJsonStringifyBounded(node, width, true, "json_encode_pretty");
}

// Extern functions (proposal 0025). An extern's arguments become host values
// and its result is checked against its declared type, by the shape the
// checker gives it (geno/extern.py). Messages match the Python runtime's.

class _GenoExternFailure extends Error {}
class _GenoExternMismatch extends Error {}
const _GENO_EXTERN_LIMIT_ERRORS = new globalThis.WeakSet();
const _GENO_EXTERN_MAX_DEPTH = 320;
const _GENO_EXTERN_HOSTS = new _GENO_MAP();

function _genoExternSize(kind, size) {
    try {
        _checkCollectionKind(kind, size);
    } catch (e) {
        if (e && typeof e === "object") _GENO_EXTERN_LIMIT_ERRORS.add(e);
        throw e;
    }
}

function _genoExternRefName(key) {
    const out = key.startsWith(".") ? key.slice(1) : key;
    return out.replaceAll("[.", "[").replaceAll(", .", ", ").replaceAll("(.", "(");
}

function _genoExternTypeText(shape) {
    const simple = {
        int: "Int", float: "Float", string: "String", bool: "Bool",
        unit: "Unit", json: "JsonValue",
    };
    const kind = shape[0];
    if (_GENO_OBJECT_HAS(simple, kind)) return simple[kind];
    if (kind === "list") return "List[" + _genoExternTypeText(shape[1]) + "]";
    if (kind === "option") return "Option[" + _genoExternTypeText(shape[1]) + "]";
    if (kind === "map") return "Map[String, " + _genoExternTypeText(shape[1]) + "]";
    if (kind === "ref") return _genoExternRefName(shape[1]);
    if (kind === "extern_result") return "Result[" + _genoExternTypeText(shape[1]) + ", String]";
    return "(" + shape[1].map(_genoExternTypeText).join(", ") + ")";
}

function _genoExternTypes(types) {
    return types ? new _GENO_MAP(types) : new _GENO_MAP();
}

function _GENO_OBJECT_HAS(object, key) {
    return globalThis.Object.prototype.hasOwnProperty.call(object, key);
}

function _genoExternKind(value) {
    if (value === null) return "null";
    if (value === undefined) return "undefined";
    if (Array.isArray(value)) return "array";
    if (value instanceof _GENO_MAP) return "Map";
    if (typeof value === "number" && !_GENO_NUMBER.isInteger(value)) return "a non-integer number";
    return typeof value;
}

function _genoExternWhere(path) {
    return path === null ? "" : _genoJsonPath(path) + ": ";
}

function _genoExternMismatch(path, wanted, value) {
    throw new _GenoExternMismatch(
        _genoExternWhere(path) + "expected " + wanted + ", got " + _genoExternKind(value));
}

function _genoExternObject(pairs) {
    // Own data properties, so a key such as "__proto__" stays a key.
    const out = {};
    for (const [key, value] of pairs) {
        globalThis.Object.defineProperty(out, key, {
            value, enumerable: true, writable: true, configurable: true,
        });
    }
    return out;
}

function _genoExternToHost(value, shape, types = null, depth = 0) {
    const kind = shape[0];
    if (kind === "json") return _genoExternJsonToHost(value, depth);
    if (depth >= _GENO_EXTERN_MAX_DEPTH) {
        throw new _GenoExternMismatch(
            "an argument nested more than " + _GENO_EXTERN_MAX_DEPTH + " levels deep");
    }
    if (kind === "int" || kind === "float" || kind === "string" || kind === "bool") return value;
    if (kind === "bytes") return new globalThis.Uint8Array(value);
    if (kind === "unit") return null;
    if (kind === "list") return value.map(item => _genoExternToHost(item, shape[1], types, depth + 1));
    if (kind === "tuple") {
        return value.map((item, index) => _genoExternToHost(item, shape[1][index], types, depth + 1));
    }
    if (kind === "option") {
        return value._tag === "Some" ? _genoExternToHost(value.value, shape[1], types, depth) : null;
    }
    if (kind === "map") {
        return _genoExternObject(
            map_entries(value).map(([key, item]) => [key, _genoExternToHost(item, shape[1], types, depth + 1)]));
    }
    const described = types.get(shape[1]);
    if (described[0] === "enum") {
        if (described[1].includes(value._tag)) return value._tag;
        throw new _GenoExternMismatch("a value that is not of its declared type");
    }
    if (described[0] === "record") {
        return _genoExternObject(
            described[2].map(([name, fieldShape]) => [
                name,
                _genoExternToHost(value[name], fieldShape, types, depth + 1),
            ])
        );
    }
    for (const [constructor, fields] of described[1]) {
        if (value._tag === constructor) {
            const pairs = [["type", constructor]];
            for (const [name, fieldShape] of fields) {
                pairs.push([name, _genoExternToHost(value[name], fieldShape, types, depth + 1)]);
            }
            return _genoExternObject(pairs);
        }
    }
    throw new _GenoExternMismatch("a value that is not of its declared type");
}

function _genoExternJsonToHost(node, depth) {
    if (depth >= _GENO_EXTERN_MAX_DEPTH) {
        // _genoExternCall names the extern in front of this, as compiled
        // Python does.
        throw new _GenoExternMismatch(
            "a JsonValue argument nested more than " + _GENO_EXTERN_MAX_DEPTH + " levels deep");
    }
    if (node._tag === "JsonNull") return null;
    if (node._tag === "JsonArray") return node.items.map(item => _genoExternJsonToHost(item, depth + 1));
    if (node._tag === "JsonObject") {
        return _genoExternObject(
            node.entries.map(([key, item]) => [key, _genoExternJsonToHost(item, depth + 1)]));
    }
    return node.value;
}

function _genoExternEntries(value, path) {
    if (value instanceof _GENO_MAP) {
        _genoExternSize("Map", value.size);
        const entries = [];
        for (const [key, item] of value) {
            if (typeof key !== "string") _genoExternMismatch(path, "an object with string keys", key);
            _genoExternSize("String", _stringLength(key));
            entries.push([key, item]);
        }
        return entries;
    }
    if (value === null || typeof value !== "object" || Array.isArray(value)) {
        _genoExternMismatch(path, "an object", value);
    }
    // Only a plain object is data: a Promise, a Date or a class instance has
    // a value its enumerable properties do not hold.
    const prototype = globalThis.Object.getPrototypeOf(value);
    if (prototype !== globalThis.Object.prototype && prototype !== null) {
        const kind = value.constructor && typeof value.constructor.name === "string"
            && value.constructor.name !== "" ? value.constructor.name : "object";
        throw new _GenoExternMismatch(_genoExternWhere(path)
            + "expected a plain object, got " + kind);
    }
    const keys = globalThis.Object.keys(value);
    _genoExternSize("Map", keys.length);
    return keys.map(key => {
        _genoExternSize("String", _stringLength(key));
        return [key, value[key]];
    });
}

function _genoExternFields(entries, fields, types, path, depth) {
    const values = [];
    for (const [name, fieldShape] of fields) {
        if (entries.has(name)) {
            values.push(_genoExternFromHost(
                entries.get(name), fieldShape, [path, _genoJsonKey(name)], depth, types));
        } else if (fieldShape[0] === "option") {
            values.push(None_);
        } else {
            throw new _GenoExternMismatch(
                _genoExternWhere(path) + "missing field " + _GENO_JSON.stringify(name));
        }
    }
    return values;
}

function _genoExternFromHost(value, shape, path, depth, types = null) {
    if (depth >= _GENO_EXTERN_MAX_DEPTH) {
        throw new _GenoExternMismatch("the result is nested too deeply");
    }
    depth += 1;
    const kind = shape[0];
    if (kind === "int") {
        if (typeof value !== "number" || !_GENO_NUMBER.isSafeInteger(value)) {
            _genoExternMismatch(path, "Int", value);
        }
        // An Int has no negative zero.
        return value === 0 ? 0 : value;
    }
    if (kind === "float") {
        if (typeof value !== "number") _genoExternMismatch(path, "Float", value);
        return value;
    }
    if (kind === "string") {
        if (typeof value !== "string") _genoExternMismatch(path, "String", value);
        _genoExternSize("String", _stringLength(value));
        return value;
    }
    if (kind === "bytes") {
        if (!(value instanceof globalThis.Uint8Array)) _genoExternMismatch(path, "Bytes", value);
        _genoExternSize("Bytes", value.length);
        return new globalThis.Uint8Array(value);
    }
    if (kind === "bool") {
        if (typeof value !== "boolean") _genoExternMismatch(path, "Bool", value);
        return value;
    }
    if (kind === "unit") {
        if (value !== null && value !== undefined) _genoExternMismatch(path, "undefined", value);
        return null;
    }
    if (kind === "option") {
        if (value === null || value === undefined) return None_;
        return Some(_genoExternFromHost(value, shape[1], path, depth, types));
    }
    if (kind === "list") {
        if (!Array.isArray(value)) _genoExternMismatch(path, "an array", value);
        _genoExternSize("List", value.length);
        // Array.from visits every index, so a hole is checked as undefined.
        return Array.from(value, (item, index) =>
            _genoExternFromHost(item, shape[1], [path, "[" + index + "]"], depth, types));
    }
    if (kind === "tuple") {
        if (!Array.isArray(value)) _genoExternMismatch(path, "an array", value);
        if (value.length !== shape[1].length) {
            throw new _GenoExternMismatch(_genoExternWhere(path) + "expected a tuple of "
                + shape[1].length + " items, got " + value.length);
        }
        return Array.from(value, (item, index) =>
            _genoExternFromHost(item, shape[1][index], [path, "[" + index + "]"], depth, types));
    }
    if (kind === "map") {
        const entries = _genoExternEntries(value, path);
        _genoExternSize("Map", entries.length);
        return _mapLiteral(entries.map(([key, item]) =>
            [key, _genoExternFromHost(item, shape[1], [path, _genoJsonKey(key)], depth, types)]));
    }
    if (kind === "ref") {
        const described = types.get(shape[1]);
        if (described[0] === "enum") {
            if (typeof value !== "string") _genoExternMismatch(path, "String", value);
            _genoExternSize("String", _stringLength(value));
            if (!described[1].includes(value)) {
                throw new _GenoExternMismatch(_genoExternWhere(path) + "expected "
                    + _genoJsonOneOf(described[1]) + ", got " + _GENO_JSON.stringify(value));
            }
            return _GENO_JSON_CTORS.get(shape[2] + "." + value)();
        }
        const entries = new _GENO_MAP(_genoExternEntries(value, path));
        if (described[0] === "record") {
            return _GENO_JSON_CTORS.get(shape[2] + "." + described[1])(
                ..._genoExternFields(entries, described[2], types, path, depth));
        }
        if (!entries.has("type")) {
            throw new _GenoExternMismatch(_genoExternWhere(path) + 'missing field "type"');
        }
        const chosen = entries.get("type");
        const typePath = [path, ".type"];
        if (typeof chosen !== "string") _genoExternMismatch(typePath, "String", chosen);
        _genoExternSize("String", _stringLength(chosen));
        for (const [constructor, fields] of described[1]) {
            if (constructor === chosen) {
                return _GENO_JSON_CTORS.get(shape[2] + "." + constructor)(
                    ..._genoExternFields(entries, fields, types, path, depth));
            }
        }
        throw new _GenoExternMismatch(_genoExternWhere(typePath) + "expected "
            + _genoJsonOneOf(described[1].map((variant) => variant[0]))
            + ", got " + _GENO_JSON.stringify(chosen));
    }
    return _genoExternJsonFromHost(value, path, depth);
}

function _genoExternJsonFromHost(value, path, depth) {
    if (depth >= _GENO_EXTERN_MAX_DEPTH) {
        throw new _GenoExternMismatch("the result is nested too deeply");
    }
    if (value === null) return JsonNull();
    if (typeof value === "boolean") return JsonBool(value);
    if (typeof value === "number") {
        // -0 is a Float: an Int has no negative zero.
        return _GENO_NUMBER.isSafeInteger(value) && !(value === 0 && 1 / value < 0)
            ? JsonInt(value)
            : JsonFloat(value);
    }
    if (typeof value === "string") {
        _genoExternSize("String", _stringLength(value));
        return JsonString(value);
    }
    if (Array.isArray(value)) {
        _genoExternSize("List", value.length);
        return JsonArray(Array.from(value, (item, index) =>
            _genoExternJsonFromHost(item, [path, "[" + index + "]"], depth + 1)));
    }
    if (value instanceof _GENO_MAP || (typeof value === "object" && value !== undefined)) {
        const entries = _genoExternEntries(value, path);
        _genoExternSize("Map", entries.length);
        return JsonObject(entries.map(([key, item]) =>
            [key, _genoExternJsonFromHost(item, [path, _genoJsonKey(key)], depth + 1)]));
    }
    return _genoExternMismatch(path, "a JSON value", value);
}

function _genoExternLoad(name, binding) {
    const [module, attributes] = binding;
    const spec = module === null ? attributes.join(".") : module + "#" + attributes.join(".");
    if (_GENO_EXTERN_HOSTS.has(spec)) return _GENO_EXTERN_HOSTS.get(spec);
    let owner = null;
    let target;
    try {
        if (module === null) {
            target = globalThis;
        } else {
            if (typeof require !== "function") {
                throw new Error("this host cannot load modules");
            }
            target = require(module);
        }
        for (const attribute of attributes) {
            if (target === null || target === undefined) {
                throw new Error("'" + attribute + "' is read from " + _genoExternKind(target));
            }
            owner = target;
            target = target[attribute];
        }
    } catch (e) {
        throw new _GenoExternFailure("Extern function '" + name
            + "' could not load its js binding '" + spec + "': " + _genoExternErrorText(e));
    }
    if (typeof target !== "function") {
        throw new _GenoExternFailure("Extern function '" + name + "' has a js binding '"
            + spec + "' that is not callable");
    }
    const host = { fn: target, owner };
    _GENO_EXTERN_HOSTS.set(spec, host);
    return host;
}

function _genoExternErrorText(e) {
    if (e instanceof Error) return e.name + ": " + e.message;
    return _GENO_STRING(e);
}

function _genoExternPrepare(name, binding, args, params, typeMap) {
    if (binding === null) {
        throw new _GenoExternFailure("Extern function '" + name
            + "' has no js binding, so it cannot run on this backend");
    }
    let hostArgs;
    try {
        hostArgs = args.map((value, index) => _genoExternToHost(value, params[index], typeMap, 0));
    } catch (e) {
        if (!(e instanceof _GenoExternMismatch)) throw e;
        throw new _GenoExternFailure("Extern function '" + name + "' got " + e.message);
    }
    const host = _genoExternLoad(name, binding);
    return [host, hostArgs];
}

function _genoExternCallError(name, fallible, e) {
    const detail = _genoExternErrorText(e);
    if (fallible) {
        _genoExternSize("String", _stringLength(detail));
        return Err(detail);
    }
    throw new _GenoExternFailure("Extern function '" + name + "' failed: " + detail);
}

function _genoExternConvertResult(name, value, okShape, fallible, typeMap) {
    let converted;
    try {
        converted = _genoExternFromHost(value, okShape, null, 0, typeMap);
    } catch (e) {
        if (e instanceof _GenoExternMismatch) {
            throw new _GenoExternFailure("Extern function '" + name
                + "' returned a value that is not " + _genoExternTypeText(okShape) + ": " + e.message);
        }
        if (e && typeof e === "object" && _GENO_EXTERN_LIMIT_ERRORS.has(e)) throw e;
        throw new _GenoExternFailure("Extern function '" + name + "' failed: "
            + _genoExternErrorText(e));
    }
    return fallible ? Ok(converted) : converted;
}

function _genoExternCall(name, binding, args, params, result, types = null) {
    _requireCap("ffi", name);
    try {
        const typeMap = _genoExternTypes(types);
        const fallible = result[0] === "extern_result";
        const okShape = fallible ? result[1] : result;
        const [host, hostArgs] = _genoExternPrepare(name, binding, args, params, typeMap);
        let value;
        try {
            value = host.fn.apply(host.owner, hostArgs);
        } catch (e) {
            return _genoExternCallError(name, fallible, e);
        }
        return _genoExternConvertResult(name, value, okShape, fallible, typeMap);
    } catch (e) {
        if (e instanceof _GenoExternFailure) panic(e.message);
        throw e;
    }
}

async function _genoExternCallAsync(name, binding, args, params, result, types = null) {
    _requireCap("ffi", name);
    try {
        const typeMap = _genoExternTypes(types);
        const fallible = result[0] === "extern_result";
        const okShape = fallible ? result[1] : result;
        const [host, hostArgs] = _genoExternPrepare(name, binding, args, params, typeMap);
        let value;
        try {
            value = await host.fn.apply(host.owner, hostArgs);
        } catch (e) {
            return _genoExternCallError(name, fallible, e);
        }
        return _genoExternConvertResult(name, value, okShape, fallible, typeMap);
    } catch (e) {
        if (e instanceof _GenoExternFailure) panic(e.message);
        throw e;
    }
}

function _displayShaped(value, shape) {
    const writer = new _GenoFString();
    writer.appendValue(value, shape, false);
    return writer.finish();
}

function _jsonObjectKey(key, shape) {
    if (typeof key === "string") return key;
    if (typeof key === "boolean") return key ? "True" : "False";
    return _displayShaped(key, shape);
}

const _JSON_VALUE_TAGS = new _GENO_SET([
    "JsonNull", "JsonBool", "JsonInt", "JsonFloat", "JsonString", "JsonArray", "JsonObject",
]);

// The JSON text of a value that holds no other, or null for a container.
function _genoLeafToJsonString(value, shape) {
    if (shape === "async" || value instanceof globalThis.Promise) {
        return _jsonStringLiteral("<async>");
    }
    if (value === null || value === undefined) return "null";
    if (typeof value === "number") {
        const nonFinite = "json_to_string: Float must be finite";
        if (shape === "float") return _jsonFloatToString(value, nonFinite);
        if (!_GENO_NUMBER.isFinite(value)) throw new Error(nonFinite);
        return _GENO_JSON.stringify(value);
    }
    if (typeof value === "boolean") return value ? "true" : "false";
    if (typeof value === "string") return _jsonStringLiteral(value);
    if (
        typeof value !== "object"
        || value instanceof GenoArray
        || value instanceof GenoMutableMap
        || value instanceof GenoVec
        || value instanceof GenoSet
        || value instanceof globalThis.Uint8Array
    ) {
        return _jsonStringLiteral(_displayShaped(value, shape));
    }
    return null;
}

function _genoValueToJsonString(value, shape = null) {
    let text = "";
    // What is still to be written, the next part last: text, or a value with
    // its shape. A linked value may nest deeper than the host's stack.
    const pending = [[value, shape]];
    while (pending.length > 0) {
        const next = pending.pop();
        if (typeof next === "string") {
            text += next;
            continue;
        }
        const [item, itemShape] = next;
        const leaf = _genoLeafToJsonString(item, itemShape);
        if (leaf !== null) {
            text += leaf;
            continue;
        }
        const kind = itemShape ? itemShape[0] : null;
        const parts = [];
        let closing = "}";
        if (Array.isArray(item)) {
            text += "[";
            closing = "]";
            for (let index = 0; index < item.length; index += 1) {
                parts.push(index === 0 ? "" : ",", [
                    item[index], kind === "tuple" ? itemShape[1][index] : kind === "sequence" ? itemShape[1] : null,
                ]);
            }
        } else if (item._tag !== undefined) {
            if (_JSON_VALUE_TAGS.has(item._tag)) {
                text += _jsonValueToString(item, "json_to_string");
                continue;
            }
            if (item._tag === "None") {
                text += "null";
                continue;
            }
            const fields = _recordFields(item, itemShape);
            if (item._tag === "Some" || item._tag === "Ok") {
                pending.push([item.value, fields[0][1]]);
                continue;
            }
            // Constructor and field names are ASCII identifiers: nothing to escape.
            const isErr = item._tag === "Err";
            text += isErr ? "{" : `{"_tag":"${item._tag}"`;
            for (const [name, fieldShape] of fields) {
                parts.push(isErr ? `"${name}":` : `,"${name}":`, [item[name], fieldShape]);
            }
        } else {
            text += "{";
            const [keyShape, valueShape] = kind === "map" ? itemShape.slice(1) : [null, null];
            for (const [key, entry] of item instanceof _GENO_MAP ? item : Object.entries(item)) {
                const name = _jsonStringLiteral(_jsonObjectKey(key, keyShape)) + ":";
                parts.push((parts.length === 0 ? "" : ",") + name, [entry, valueShape]);
            }
        }
        pending.push(closing);
        while (parts.length > 0) pending.push(parts.pop());
    }
    return text;
}

function json_to_string(value, shape = null) {
    _checkCollectionSize(value);
    const result = _genoValueToJsonString(value, shape);
    _checkStringResultSize("json_to_string", _stringLength(result));
    return result;
}

// =============================================================================
// CSV/TOML Builtins
// =============================================================================

function _csvPushField(funcName, row, field) {
    _checkStringResultSize(funcName, _stringLength(field));
    _checkCollectionKind("List", row.length + 1);
    row.push(field);
}

function _forEachCsvRow(text, funcName, onRow) {
    let row = [];
    let field = "";
    let fieldSize = 0;
    let inQuotes = false;
    let fieldStarted = false;
    const chars = _stringCodePoints(text);
    const append = (ch) => {
        fieldSize += 1;
        _checkStringResultSize(funcName, fieldSize);
        field += ch;
    };
    const endField = () => {
        _csvPushField(funcName, row, field);
        field = "";
        fieldSize = 0;
        fieldStarted = false;
    };
    for (let i = 0; i < chars.length; i++) {
        const ch = chars[i];
        if (inQuotes) {
            if (ch === '"' && i + 1 < chars.length && chars[i + 1] === '"') {
                append('"');
                i++;
            } else if (ch === '"') {
                inQuotes = false;
            } else {
                append(ch);
            }
        } else if (ch === '"' && !fieldStarted) {
            fieldStarted = true;
            inQuotes = true;
        } else if (ch === ',') {
            endField();
        } else if (ch === '\n' || (ch === '\r' && i + 1 < chars.length && chars[i + 1] === '\n')) {
            if (fieldStarted || row.length > 0) endField();
            _checkCollectionKind("List", row.length);
            onRow(row);
            row = [];
            if (ch === '\r') i++;
        } else if (ch === '\r') {
            if (fieldStarted || row.length > 0) endField();
            _checkCollectionKind("List", row.length);
            onRow(row);
            row = [];
        } else {
            fieldStarted = true;
            append(ch);
        }
    }
    if (fieldStarted || row.length > 0) {
        endField();
        _checkCollectionKind("List", row.length);
        onRow(row);
    }
}

function csv_parse(text) {
    const rows = [];
    _forEachCsvRow(text, "csv_parse", row => {
        _checkCollectionKind("List", rows.length + 1);
        rows.push(row);
    });
    return rows;
}

function csv_parse_with_headers(text) {
    let headers = null;
    const result = [];
    _forEachCsvRow(text, "csv_parse_with_headers", row => {
        if (headers === null) {
            headers = row;
            return;
        }
        const obj = new _GENO_MAP();
        for (let j = 0; j < headers.length; j++) {
            _checkStringResultSize("csv_parse_with_headers", _stringLength(headers[j]));
            const value = j < row.length ? row[j] : "";
            _checkStringResultSize("csv_parse_with_headers", _stringLength(value));
            _mapSet(obj, headers[j], value, "Map");
        }
        _checkCollectionKind("List", result.length + 1);
        result.push(obj);
    });
    return result;
}

function toml_parse(_text) {
    return _checkCollectionSize(Err("TOML parsing not available in JS target"));
}

// =============================================================================
// Process Execution Builtins
// =============================================================================

function _splitProcessCommand(command) {
    if (typeof command !== "string") {
        throw new Error("command must be a string");
    }

    const argv = [];
    let token = "";
    let tokenStarted = false;
    let quote = null;

    for (let i = 0; i < command.length; i++) {
        const ch = command[i];
        if (quote === null) {
            if (/\s/.test(ch)) {
                if (tokenStarted) {
                    argv.push(token);
                    token = "";
                    tokenStarted = false;
                }
                continue;
            }
            if (ch === "'" || ch === '"') {
                quote = ch;
                tokenStarted = true;
                continue;
            }
            if (ch === "\\") {
                if (i + 1 >= command.length) {
                    throw new Error("No escaped character");
                }
                token += command[++i];
                tokenStarted = true;
                continue;
            }
            token += ch;
            tokenStarted = true;
            continue;
        }

        if (quote === "'") {
            if (ch === "'") {
                quote = null;
            } else {
                token += ch;
            }
            continue;
        }

        if (ch === '"') {
            quote = null;
            continue;
        }
        if (ch === "\\") {
            if (i + 1 >= command.length) {
                throw new Error("No escaped character");
            }
            const next = command[i + 1];
            if (next === "\n") {
                i++;
            } else if (next === "$" || next === "`" || next === '"' || next === "\\") {
                token += next;
                i++;
            } else {
                token += ch;
            }
            continue;
        }
        token += ch;
    }

    if (quote !== null) {
        throw new Error("No closing quotation");
    }
    if (tokenStarted) {
        argv.push(token);
    }
    if (argv.length === 0) {
        throw new Error("empty command");
    }
    return argv;
}

function _processOutput(value) {
    return typeof value === "string" ? value : "";
}

function _processResultFromSpawn(result) {
    const exitCode = typeof result.status === "number" ? result.status : 1;
    return _checkCollectionSize(Ok(ProcessResult(
        exitCode,
        _processOutput(result.stdout),
        _processOutput(result.stderr)
    )));
}

function _runProcessArgv(cp, argv, stdin = null) {
    const options = {
        encoding: "utf-8",
        env: _processEnv(),
        shell: false,
        timeout: 30000,
    };
    if (stdin !== null) {
        options.input = stdin;
    }

    const result = _genoQuietly(() => cp.spawnSync(argv[0], argv.slice(1), options));
    if (result.error) {
        if (result.error.code === "ETIMEDOUT") {
            return { _tag: "Err", error: "Process timed out" };
        }
        return { _tag: "Err", error: result.error.message };
    }
    return _processResultFromSpawn(result);
}

function exec(command) {
    _requireCap("process", "exec");
    if (typeof require === "undefined") {
        return { _tag: "Err", error: "process execution not available in browser context" };
    }
    const cp = require("child_process");
    let argv;
    try {
        argv = _genoQuietly(() => _splitProcessCommand(command));
    } catch (e) {
        return { _tag: "Err", error: e.message };
    }
    return _runProcessArgv(cp, argv);
}

function exec_with_input(command, stdin) {
    _requireCap("process", "exec_with_input");
    if (typeof require === "undefined") {
        return { _tag: "Err", error: "process execution not available in browser context" };
    }
    const cp = require("child_process");
    let argv;
    try {
        argv = _genoQuietly(() => _splitProcessCommand(command));
    } catch (e) {
        return { _tag: "Err", error: e.message };
    }
    return _runProcessArgv(cp, argv, stdin);
}

// =============================================================================
// Environment Variable Builtins
// =============================================================================

function env_get(name) {
    _requireCap("env", "env_get");
    _requireEnvName("env_get", name);
    const value = (typeof process !== "undefined" && process.env) ? process.env[name] : undefined;
    if (value === undefined) {
        return { _tag: "None" };
    }
    return _checkCollectionSize(Some(value));
}

function env_get_or(name, defaultValue) {
    _requireCap("env", "env_get_or");
    _requireEnvName("env_get_or", name);
    const value = (typeof process !== "undefined" && process.env) ? process.env[name] : undefined;
    const result = value !== undefined ? value : defaultValue;
    _checkStringResultSize("env_get_or", _stringLength(result));
    return result;
}

function cli_args() {
    _requireCap("env", "cli_args");
    if (typeof process === "undefined") return [];
    const argv = process.argv;
    const idx = argv.indexOf("--");
    if (idx === -1) return [];
    return _checkCollectionSize(argv.slice(idx + 1));
}

// =============================================================================
// Extended Collection Builtins
// =============================================================================

function zip(list1, list2) {
    const len = _GENO_MATH.min(list1.length, list2.length);
    const result = [];
    for (let i = 0; i < len; i++) {
        result.push([list1[i], list2[i]]);
    }
    return _checkedPairs(result);
}

function enumerate(lst) {
    if (lst.length > 0) _checkIntegerBits(lst.length - 1);
    return _checkedPairs(lst.map((v, i) => [i, v]));
}

function flat_map(lst, fn) {
    const result = [];
    for (const item of lst) {
        const mapped = fn(item);
        if (!Array.isArray(mapped)) throw new Error("flat_map: function must return a list");
        _checkCollectionKind("List", result.length + mapped.length);
        for (const x of mapped) {
            result.push(x);
        }
    }
    return result;
}

function string_trim(text) { return _trimPythonWhitespace(text, true, true); }
function string_trim_start(text) { return _trimPythonWhitespace(text, true, false); }
function string_trim_end(text) { return _trimPythonWhitespace(text, false, true); }
function _validatePadFill(funcName, fill_char) {
    if (typeof fill_char !== "string") {
        throw new Error(funcName + ": fill_char must be a string");
    }
    if (_stringLength(fill_char) !== 1) {
        throw new Error(funcName + ": fill_char must be a single character");
    }
}
function string_pad_left(text, width, fill_char) {
    _validatePadFill("string_pad_left", fill_char);
    _checkStringResultSize("string_pad_left", _GENO_MATH.max(_stringLength(text), width));
    return _stringPad(text, width, fill_char, true);
}
function string_pad_right(text, width, fill_char) {
    _validatePadFill("string_pad_right", fill_char);
    _checkStringResultSize("string_pad_right", _GENO_MATH.max(_stringLength(text), width));
    return _stringPad(text, width, fill_char, false);
}
function string_char_at(text, index) { return _stringCharAt(text, index); }
const _ASCII_WHITESPACE = " \t\n\r\f\v";
const _ASCII_DIGITS = "0123456789";
const _ASCII_UPPER = "ABCDEFGHIJKLMNOPQRSTUVWXYZ";
const _ASCII_LOWER = "abcdefghijklmnopqrstuvwxyz";
function _asciiTest(text, allowed) {
    if (text.length === 0) return false;
    for (const ch of text) if (!allowed.includes(ch)) return false;
    return true;
}
function string_is_empty(text) { return text.length === 0; }
function string_reverse(text) { return Array.from(text).reverse().join(""); }
function string_lines(text) {
    const lines = text.split("\n");
    if (lines.length > 0 && lines[lines.length - 1] === "") lines.pop();
    return lines.map(line => line.endsWith("\r") ? line.slice(0, -1) : line);
}
function string_words(text) {
    let spaced = "";
    for (const ch of text) spaced += _ASCII_WHITESPACE.includes(ch) ? " " : ch;
    return spaced.split(" ").filter(word => word.length > 0);
}
function string_is_digit(text) { return _asciiTest(text, _ASCII_DIGITS); }
function string_is_alpha(text) { return _asciiTest(text, _ASCII_UPPER + _ASCII_LOWER); }
function string_is_alphanumeric(text) {
    return _asciiTest(text, _ASCII_UPPER + _ASCII_LOWER + _ASCII_DIGITS);
}
function string_is_whitespace(text) { return _asciiTest(text, _ASCII_WHITESPACE); }
function string_is_upper(text) { return _asciiTest(text, _ASCII_UPPER); }
function string_is_lower(text) { return _asciiTest(text, _ASCII_LOWER); }

function string_index_of(text, sub) {
    const index = _stringIndexOf(text, sub);
    return index < 0 ? None_ : Some(_requireSafeJsInt(index, "string_index_of result"));
}
function string_last_index_of(text, sub) {
    const index = _stringLastIndexOf(text, sub);
    return index < 0 ? None_ : Some(_requireSafeJsInt(index, "string_last_index_of result"));
}
function string_repeat(text, count) {
    if (count < 0) throw new Error("string_repeat: count must be non-negative");
    if (_stringLength(text) * count > _MAX_COLLECTION_SIZE) {
        throw new Error("string_repeat: result would exceed collection size limit");
    }
    return text.repeat(count);
}
function string_substring(text, start, stop) {
    return _stringSubstring(text, start, stop, "string_substring");
}

function string_split(text, delimiter) {
    _checkCollectionKind("List", _splitResultCount("string_split", text, delimiter));
    const result = text.split(delimiter);
    return result;
}
function string_join(parts, separator) {
    return _joinStringsUnderLimit("string_join", parts, separator);
}
function string_replace(text, oldStr, newStr) {
    _checkStringResultSize("string_replace", _replaceResultSize(text, oldStr, newStr));
    return _replacePython(text, oldStr, newStr);
}
function string_to_upper(text) { return _checkedPythonCase("string_to_upper", text, true); }
function string_to_lower(text) { return _checkedPythonCase("string_to_lower", text, false); }
function string_starts_with(text, prefix) { return text.startsWith(prefix); }
function string_ends_with(text, suffix) { return text.endsWith(suffix); }
function string_contains(text, substring) { return text.includes(substring); }
function string_split_once(text, delimiter) {
    if (delimiter === "") throw new Error("string_split_once: delimiter cannot be empty");
    const idx = text.indexOf(delimiter);
    if (idx === -1) return None_;
    _checkCollectionKind("Tuple", 2);
    return Some([text.slice(0, idx), text.slice(idx + delimiter.length)]);
}

function math_abs(x) { return _GENO_MATH.abs(x); }
// Python's min and max: the first operand unless the second is strictly
// smaller or larger. Math.min and Math.max differ on nan and on -0.0.
function math_min(a, b) { return b < a ? b : a; }
function math_max(a, b) { return b > a ? b : a; }
function math_clamp(v, lo, hi) { return math_max(lo, math_min(hi, v)); }
function math_floor(x) { return _intFromRoundedFloat(_GENO_MATH.floor(x), "math_floor result"); }
function math_ceil(x) { return _intFromRoundedFloat(_GENO_MATH.ceil(x), "math_ceil result"); }
function math_round(x) { return _roundNearest(x, "math_round result"); }
function math_sqrt(x) {
    if (typeof x !== 'number') {
        throw new Error("math_sqrt: expected number, got " + typeof x);
    }
    if (x < 0) {
        throw new Error("math_sqrt: argument must be non-negative");
    }
    return _GENO_MATH.sqrt(x);
}
function math_log(x) {
    if (typeof x !== 'number') {
        throw new Error("math_log: expected number, got " + typeof x);
    }
    if (x <= 0) {
        throw new Error("math_log: argument must be positive");
    }
    return _GENO_MATH.log(x);
}
function _requireNotInfinite(name, x) {
    if (_GENO_MATH.abs(x) === _GENO_NUMBER.POSITIVE_INFINITY) {
        throw new Error(name + ": argument must be finite");
    }
    return x;
}
function math_sin(x) { return _GENO_MATH.sin(_requireNotInfinite("math_sin", x)); }
function math_cos(x) { return _GENO_MATH.cos(_requireNotInfinite("math_cos", x)); }
function math_pi() { return _GENO_MATH.PI; }
function math_e() { return _GENO_MATH.E; }
function math_random_int(lo, hi) {
    _requireCap("random", "math_random_int");
    const min = _requireSafeJsInt(lo, "math_random_int lower bound");
    const max = _requireSafeJsInt(hi, "math_random_int upper bound");
    if (min > max) throw new Error("math_random_int: lower bound must be <= upper bound");
    const span = _fromSafeJsBigInt(
        _toSafeJsBigInt(max, "math_random_int upper bound")
        - _toSafeJsBigInt(min, "math_random_int lower bound")
        + 1n,
        "math_random_int span",
    );
    return _requireSafeJsInt(
        _GENO_MATH.floor(_GENO_MATH.random() * span) + min,
        "math_random_int result",
    );
}
function math_random_float() {
    _requireCap("random", "math_random_float");
    return _GENO_MATH.random();
}

// =============================================================================
// Result stdlib
// =============================================================================

function result_map(result, f) {
    if (result._tag === 'Ok') return Ok(f(result.value));
    return result;
}

function result_map_err(result, f) {
    if (result._tag === 'Err') return Err(f(result.error));
    return result;
}

function result_and_then(result, f) {
    if (result._tag === 'Ok') return f(result.value);
    return result;
}

function result_unwrap_or(result, defaultVal) {
    if (result._tag === 'Ok') return result.value;
    return defaultVal;
}

// `errorShape` is the static type of the payload.
function result_unwrap(result, errorShape = null) {
    if (result._tag === 'Ok') return result.value;
    throw new Error("unwrap called on Err: " + _formatValue(result.error, errorShape, true));
}

function result_expect(result, message, errorShape = null) {
    if (result._tag === 'Ok') return result.value;
    throw _genoPanicError(message + ": " + _formatValue(result.error, errorShape, true));
}

function result_is_ok(result) {
    return result._tag === 'Ok';
}

function result_is_err(result) {
    return result._tag === 'Err';
}

function result_to_option(result) {
    if (result._tag === 'Ok') return Some(result.value);
    return None_;
}

// =============================================================================
// Option stdlib
// =============================================================================

function option_map(option, f) {
    if (option._tag === 'Some') return Some(f(option.value));
    return None_;
}

function option_and_then(option, f) {
    if (option._tag === 'Some') return f(option.value);
    return None_;
}

function option_unwrap_or(option, defaultVal) {
    if (option._tag === 'Some') return option.value;
    return defaultVal;
}

function option_expect(option, message) {
    if (option._tag === 'Some') return option.value;
    throw _genoPanicError(message);
}

function option_is_some(option) {
    return option._tag === 'Some';
}

function option_is_none(option) {
    return option._tag === 'None';
}

function option_flatten(option) {
    if (option._tag === 'Some' && option.value && (option.value._tag === 'Some' || option.value._tag === 'None')) {
        return option.value;
    }
    return None_;
}

function option_to_result(option, err) {
    if (option._tag === 'Some') return Ok(option.value);
    return Err(err);
}

// =============================================================================
// Path stdlib
// =============================================================================

function path_join(base, child) {
    let result;
    if (child.startsWith('/')) result = child;
    else if (base === '') result = child;
    else if (base.endsWith('/')) result = base + child;
    else result = base + '/' + child;
    _checkStringResultSize("path_join", _stringLength(result));
    return result;
}

// path_parent and path_extension follow Python's posixpath.dirname and
// posixpath.splitext so every backend agrees.
function path_parent(path) {
    let head = path.substring(0, path.lastIndexOf('/') + 1);
    if (head && !/^\/+$/.test(head)) head = head.replace(/\/+$/, '');
    return head;
}

function path_filename(path) {
    const idx = path.lastIndexOf('/');
    return idx < 0 ? path : path.substring(idx + 1);
}

function path_extension(path) {
    const base = path_filename(path);
    const idx = base.lastIndexOf('.');
    for (let i = 0; i < idx; i++) {
        if (base[i] !== '.') return base.substring(idx);
    }
    return '';
}

function path_is_absolute(path) {
    return path.startsWith('/') || /^[A-Za-z]:\//.test(path);
}

// =============================================================================
// DateTime stdlib
// =============================================================================

function datetime_now() {
    _requireCap("clock", "datetime_now");
    return _requireSafeJsInt(_GENO_MATH.floor(_GENO_DATE.now() / 1000), "datetime_now result");
}

function datetime_format(timestamp, fmt) {
    _requireCap("clock", "datetime_format");
    // Delegate to clock_format so both backends and the interpreter honor the
    // same narrow directive contract (%Y %m %d %H %M %S %%).
    return clock_format(timestamp, fmt);
}

function datetime_parse(text, fmt) {
    _requireCap("clock", "datetime_parse");
    const result = clock_parse(text, fmt);
    if (result && result._tag === 'Some') {
        return Some(_requireSafeJsInt(_GENO_MATH.floor(result.value), "datetime_parse result"));
    }
    return None_;
}

function datetime_elapsed(start, end_time) {
    _requireCap("clock", "datetime_elapsed");
    return _requireSafeJsInt(end_time - start, "datetime_elapsed result");
}

// =============================================================================
// Serve stdlib (browser stub)
// =============================================================================

function http_route(method, path, handler) {
    _requireCap("serve", "http_route");
    return {_tag: "Err", error: "HTTP server not available in browser context"};
}

function http_listen(port) {
    _requireCap("serve", "http_listen");
    return {_tag: "Err", error: "HTTP server not available in browser context"};
}

function http_respond(status, headers, body) {
    _requireCap("serve", "http_respond");
    return Object.freeze({_tag: "HttpResponse", status: status, body: body, headers: headers});
}

function map_from_list(pairs) {
    const m = new _GENO_MAP();
    for (const pair of pairs) {
        if (!Array.isArray(pair) || pair.length !== 2) {
            throw new Error("map_from_list: each element must be a (key, value) pair");
        }
        _mapSet(m, pair[0], pair[1], "Map");
    }
    return m;
}
function _mapLiteral(pairs) {
    // A `{key: value, ...}` literal; separate from map_from_list, which a
    // program may redefine.
    const m = new _GENO_MAP();
    for (const pair of pairs) {
        _mapSet(m, pair[0], pair[1], "Map");
    }
    return m;
}
function map_merge(m1, m2) {
    let expected = m1.size;
    for (const key of m2.keys()) {
        if (_mapFindKey(m1, key) === _MAP_MISSING) expected += 1;
    }
    _checkCollectionKind("Map", expected);
    const result = _mapClone(m1);
    for (const [k, v] of m2) _mapSet(result, k, v);
    return result;
}
function map_filter_map(m, pred) {
    const result = new _GENO_MAP();
    for (const [k, v] of m) if (pred(k, v)) _mapSet(result, k, v);
    return result;
}
function map_map_values(m, f) {
    const result = new _GENO_MAP();
    for (const [k, v] of m) _mapSet(result, k, f(v));
    return result;
}
function map_entries(m) {
    _checkCollectionKind("List", m.size);
    return _checkedPairs(Array.from(m.entries()).map(([k, v]) => [k, v]));
}
function map_from_entries(entries) {
    const m = new _GENO_MAP();
    for (const entry of entries) {
        if (!Array.isArray(entry) || entry.length !== 2) {
            throw new Error("map_from_entries: each element must be a (key, value) pair");
        }
        _mapSet(m, entry[0], entry[1], "Map");
    }
    return m;
}

function list_zip(xs, ys) {
    const result = [];
    const len = _GENO_MATH.min(xs.length, ys.length);
    for (let i = 0; i < len; i++) result.push([xs[i], ys[i]]);
    return _checkedPairs(result);
}
function list_enumerate(xs) {
    return enumerate(xs);
}
function list_all(xs, pred) {
    for (const x of xs) if (!pred(x)) return false;
    return true;
}
function list_flatten(xss) {
    const result = [];
    for (const xs of xss) {
        _checkCollectionKind("List", result.length + xs.length);
        for (const x of xs) result.push(x);
    }
    return result;
}
function list_chunk(xs, n) {
    if (n <= 0) throw new Error("list_chunk: chunk size must be positive");
    const result = [];
    for (let i = 0; i < xs.length; i += n) result.push(xs.slice(i, i + n));
    return result;
}
function list_take(xs, n) { return xs.slice(0, _GENO_MATH.max(0, n)); }
function list_drop(xs, n) { return xs.slice(_GENO_MATH.max(0, n)); }
function list_get(xs, index) {
    if (index < 0) index += xs.length;
    return (index >= 0 && index < xs.length) ? Some(xs[index]) : None_;
}
function list_first(xs) {
    return xs.length > 0 ? Some(xs[0]) : None_;
}
function list_last(xs) {
    return xs.length > 0 ? Some(xs[xs.length - 1]) : None_;
}
function list_find(xs, pred) {
    for (const x of xs) if (pred(x)) return Some(x);
    return None_;
}
function list_find_index(xs, pred) {
    for (let i = 0; i < xs.length; i++) if (pred(xs[i])) return Some(_checkIntegerBits(i));
    return None_;
}
function list_any(xs, pred) {
    for (const x of xs) if (pred(x)) return true;
    return false;
}
function list_fold_right(xs, init, f) {
    let acc = init;
    for (let i = xs.length - 1; i >= 0; i--) acc = f(xs[i], acc);
    return acc;
}
function list_intersperse(xs, sep) {
    if (xs.length === 0) return [];
    _checkCollectionKind("List", xs.length * 2 - 1);
    const result = [xs[0]];
    for (let i = 1; i < xs.length; i++) { result.push(sep); result.push(xs[i]); }
    return result;
}
function list_group_by(xs, key_fn) {
    const groups = [];
    for (const x of xs) {
        const k = key_fn(x);
        let bucket = null;
        for (const group of groups) {
            if (_valuesEqual(group[0], k)) {
                bucket = group;
                break;
            }
        }
        if (bucket === null) {
            _checkCollectionKind("Tuple", 2);
            bucket = [k, []];
            groups.push(bucket);
        }
        bucket[1].push(x);
    }
    return groups;
}

function list_length(xs) { return _requireSafeJsInt(xs.length, "list_length result"); }
function list_map(xs, transform) {
    return map_(xs, transform);
}
function list_filter(xs, predicate) { return xs.filter((x) => predicate(x)); }

function clamp(value, min_val, max_val) {
    return math_clamp(value, min_val, max_val);
}
