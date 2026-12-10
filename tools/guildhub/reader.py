"""The App's reader for hub-owned guildhub-share v1. Vendored folder: hub f2bff67 copy; validator port: still cf07a4d.

The hub owns guildhub-* (KITGUIDE section 6). This module is a stdlib-only Python port of the hub's
`validateShare` (src/validate/{envelope,catalog,canary,size}.ts at cf07a4d). The vendored
`vendor/v1/fixtures/EXPECTED.json` is its oracle. The allowlist is the vendored `vendor/v1/catalog.json`, read at
load time; there is no second, hand-written catalog here.

    validate_share(data) -> {"ok": True, "doc": {...}}
                          | {"ok": False, "reasons": [{"code": str, "path": str}, ...]}

Order, as in the hub: size cap on the UTF-8 bytes (before decoding or parsing), then UTF-8 decode and JS
`JSON.parse` semantics, top-level object, family, format, schema version. Each of these stops at its first
failure. Then a walk of the catalog collects every reason, up to 64. Duplicate keys are checked last, on a
document the walk passed. Paths are JSON Pointers built only from catalog names and array indexes. A reason
never echoes a document value or an unknown key. Codes are the hub's stable set (REASON_CODES), plus two
App-local codes the hub never sends, both at path "": "reader_unavailable" (the shape probe failed) and
"reader_disabled" (READER_ID is on the local kill list).

Fail closed. On load, the reader checks that the vendored catalog's sha256 equals CATALOG_SHA256 and that the
catalog has the v1 shape. If any check fails, every call returns reader_unavailable; a broken catalog never
accepts. The kill list is local and empty by default. A signed kill config is hub H-08, later.

Nothing a share supplies is ever used as a path, URL, command or install (KITGUIDE sections 3.7 and 5): this
module only returns typed facts. A caller must persist only the narrow fact list (hub answer 7): per entry,
`family`; `version`, or null plus `version_unknown_reason`; `managed`; `forever_compatible`, or null plus
`unknown_reason`; and from the entry's section, `source`, `observed_at` and `confidence`. It must never persist
the re-serialized document. No caller exists yet. S5 (share preview) and S7 (hub read) wire this through the
Gate later.
"""
from __future__ import annotations

import hashlib
import math
from pathlib import Path
import re
import unicodedata

READER_ID = "guildhub-share/1"
# runeops/kitguide-hub commit the vendored folder was copied from, and the sha256 of its DIGESTS.txt.
HUB_SHA = "f2bff670368fcf4a9cf2e8d9561731eba092c17b"
DIGESTS_SHA256 = "ded72407d0dfa6b45ecaa45f6329f71986cac71de488a35e19fa9563303cfcf1"
# sha256 of vendor/v1/catalog.json: its line in DIGESTS.txt.
CATALOG_SHA256 = "d11d41d2bd791e2d16076d6e2635970786bd134f7ead5a530a46930ebfc73ff3"
# Local kill list. If READER_ID is in it, every call returns reader_disabled.
KILLED_READERS: frozenset = frozenset()

VENDOR_DIR = Path(__file__).resolve().parent / "vendor" / "v1"
CATALOG_PATH = VENDOR_DIR / "catalog.json"

MAX_REASONS = 64
REASON_CODES = (
    "too_large", "bad_json", "duplicate_key", "wrong_type", "wrong_family", "unknown_format", "unknown_schema_version",
    "unknown_section_kind", "unknown_section_version", "unknown_field", "missing_field", "unexpected_field", "free_text",
    "pattern_mismatch", "enum_mismatch", "id_not_in_catalog", "out_of_range", "duplicate_entry", "canary",
)
APP_REASON_CODES = ("reader_unavailable", "reader_disabled")

_MAX_SAFE_INTEGER = 2 ** 53 - 1
_NO_CONST = object()


# --- JSON text, as JS JSON.parse reads it ----------------------------------------------------------------------
#
# Python's json module differs from JSON.parse: it accepts NaN/Infinity, and it recurses, so deep nesting raises
# RecursionError. This parser is iterative and follows ECMA-404 exactly. Numbers become what a JS number is (an
# IEEE double): integral values within the safe range become int, so "1.0", "1e0" and "1" are all 1. Strings
# become what a JS string holds: a surrogate pair is one code point, a lone surrogate stays as it is.

class _BadJson(Exception):
    pass


_WS = re.compile(r"[ \t\n\r]*")
_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")
_STRING_RUN = re.compile(r'[^"\\\x00-\x1f]*')
_HEX4 = re.compile(r"[0-9a-fA-F]{4}")
_ESCAPES = {'"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}
_SURROGATE = re.compile("[\ud800-\udfff]")
_SURROGATE_PAIR = re.compile("[\ud800-\udbff][\udc00-\udfff]")


def _js_string(s):
    """The code points of the JS string with these UTF-16 units: adjacent high+low surrogates pair up."""
    if _SURROGATE.search(s) is None:
        return s
    return s.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "surrogatepass")


def _scan_string(s, i):
    """Reads a JSON string whose opening quote is at i - 1. Returns (value, index after the closing quote)."""
    parts = []
    n = len(s)
    while True:
        run = _STRING_RUN.match(s, i)
        parts.append(run.group())
        i = run.end()
        if i >= n:
            raise _BadJson
        c = s[i]
        if c == '"':
            return _js_string("".join(parts)), i + 1
        if c != "\\":  # an unescaped control character
            raise _BadJson
        e = s[i + 1:i + 2]
        if e == "u":
            hex4 = s[i + 2:i + 6]
            if not _HEX4.fullmatch(hex4):
                raise _BadJson
            parts.append(chr(int(hex4, 16)))
            i += 6
        elif e in _ESCAPES:
            parts.append(_ESCAPES[e])
            i += 2
        else:
            raise _BadJson


def _scan_key(s, i):
    if s[i:i + 1] != '"':
        raise _BadJson
    key, i = _scan_string(s, i + 1)
    i = _WS.match(s, i).end()
    if s[i:i + 1] != ":":
        raise _BadJson
    return key, _WS.match(s, i + 1).end()


def _number(text):
    value = float(text)  # correctly rounded, like JS; "1e400" is inf
    if value.is_integer() and abs(value) <= _MAX_SAFE_INTEGER:
        return int(value)  # -0 becomes 0; JS -0 === 0
    return value


def _parse_json(s):
    """Parses `s` the way JS JSON.parse does, iteratively. Returns (value, has_duplicate_key).

    A repeated key keeps its first position and its last value, as in JSON.parse.
    """
    n = len(s)
    duplicate = False
    stack = []  # [container, pending key]
    i = _WS.match(s, 0).end()
    while True:
        c = s[i:i + 1]
        if c == "{":
            i = _WS.match(s, i + 1).end()
            if s[i:i + 1] == "}":
                value, i = {}, i + 1
            else:
                key, i = _scan_key(s, i)
                stack.append([{}, key])
                continue
        elif c == "[":
            i = _WS.match(s, i + 1).end()
            if s[i:i + 1] == "]":
                value, i = [], i + 1
            else:
                stack.append([[], None])
                continue
        elif c == '"':
            value, i = _scan_string(s, i + 1)
        elif s.startswith("true", i):
            value, i = True, i + 4
        elif s.startswith("false", i):
            value, i = False, i + 5
        elif s.startswith("null", i):
            value, i = None, i + 4
        else:
            match = _NUMBER.match(s, i)
            if match is None:
                raise _BadJson
            value, i = _number(match.group()), match.end()

        while True:  # attach the finished value; close containers
            if not stack:
                if _WS.match(s, i).end() != n:
                    raise _BadJson
                return value, duplicate
            frame = stack[-1]
            container = frame[0]
            is_object = type(container) is dict
            if is_object:
                if frame[1] in container:
                    duplicate = True
                container[frame[1]] = value
            else:
                container.append(value)
            i = _WS.match(s, i).end()
            c = s[i:i + 1]
            if c == ",":
                i = _WS.match(s, i + 1).end()
                if is_object:
                    frame[1], i = _scan_key(s, i)
                break
            if c == ("}" if is_object else "]"):
                stack.pop()
                value, i = container, i + 1
                continue
            raise _BadJson


# --- size ------------------------------------------------------------------------------------------------------

def _utf8_length(s):
    """UTF-8 length of the JS string `s` (a lone surrogate counts 3 bytes, as TextEncoder writes U+FFFD)."""
    return len(s.encode("utf-8", "surrogatepass")) - 2 * len(_SURROGATE_PAIR.findall(s))


def _too_large(s, limit):
    if len(s) > limit:  # every code point is at least one byte
        return True
    return _utf8_length(s) > limit


# --- canaries (hub src/validate/canary.ts, same order; long_number last) ----------------------------------------
#
# The hub's player_guid, game_guid and wtf_account use /i without the u flag, which folds ASCII letters only.
# re.ASCII keeps Python from also folding dotless i, long s or the Kelvin sign. battletag and email use \p{L},
# \p{M}, \p{N} and \s, which Python's re lacks, so they are scans with the same meaning (linear time).

_PLAYER_GUID = re.compile(r"player-[0-9]+-[0-9a-f]", re.IGNORECASE | re.ASCII)
_GAME_GUID = re.compile(
    r"(?:creature|pet|gameobject|vehicle|item|vignette|cast|battlepet|corpse|areatrigger|scenario|instance|follower"
    r"|transport|uniq)-[0-9]+-[0-9a-f]", re.IGNORECASE | re.ASCII)
_WINDOWS_PATH = re.compile(r"[A-Za-z]:\\|(?<![A-Za-z0-9])[A-Za-z]:/|(?<!:)[\\/]{2}|\\\?\?\\")
_WTF_ACCOUNT = re.compile(r"wtf[\\/]+account", re.IGNORECASE | re.ASCII)
_LONG_NUMBER = re.compile(r"[0-9]{11}")
_FOUR_DIGITS = re.compile(r"[0-9]{4}")
# JS \s: WhiteSpace (TAB, VT, FF, ZWNBSP, Zs) and LineTerminator (LF, CR, LS, PS).
_JS_SPACE = "\t\n\x0b\x0c\r                  　﻿"
_DOTS = ".。．｡"  # full stops for IDNA (UTS 46)
_EMAIL_LABEL = re.compile("[^" + re.escape(_JS_SPACE + "@" + _DOTS) + "]+")


def _battletag(s):
    """[\\p{L}\\p{M}\\p{N}]#[0-9]{4}"""
    i = s.find("#", 1)
    while i != -1:
        if _FOUR_DIGITS.match(s, i + 1) and unicodedata.category(s[i - 1])[0] in "LMN":
            return True
        i = s.find("#", i + 1)
    return False


def _email(s):
    """[^\\s@]@[^\\s@.。．｡]+[.。．｡]\\p{L}"""
    i = s.find("@", 1)
    while i != -1:
        before = s[i - 1]
        if before not in _JS_SPACE and before != "@":
            label = _EMAIL_LABEL.match(s, i + 1)
            if label is not None:
                j = label.end()
                if s[j:j + 1] in tuple(_DOTS) and j + 1 < len(s) and unicodedata.category(s[j + 1]).startswith("L"):
                    return True
        i = s.find("@", i + 1)
    return False


CANARIES = (
    ("player_guid", lambda s: _PLAYER_GUID.search(s) is not None),
    ("game_guid", lambda s: _GAME_GUID.search(s) is not None),
    ("windows_path", lambda s: _WINDOWS_PATH.search(s) is not None),
    ("wtf_account", lambda s: _WTF_ACCOUNT.search(s) is not None),
    ("battletag", _battletag),
    ("email", _email),
    ("long_number", lambda s: _LONG_NUMBER.search(s) is not None),
)


def _canary_hit(s):
    """The name of the first canary `s` matches, or None. Never log or return `s` itself."""
    for name, hit in CANARIES:
        if hit(s):
            return name
    return None


# --- leaves ----------------------------------------------------------------------------------------------------

_NOT_TOKEN = re.compile(r"[^\x21-\x7e]")  # anything but printable, non-space ASCII is free text
_DATE_TIME = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})")


def _days_in_month(year, month):
    if month == 2:
        return 29 if year % 4 == 0 and (year % 100 != 0 or year % 400 == 0) else 28
    return 30 if month in (4, 6, 9, 11) else 31


def _is_real_date_time(s):
    """A real calendar instant with hour <= 23, minute <= 59, second <= 59 (hub isRealDateTime)."""
    m = _DATE_TIME.match(s)
    if m is None:
        return False
    year, month, day, hour, minute, second = (int(g) for g in m.groups())
    if month < 1 or month > 12 or day < 1 or hour > 23 or minute > 59 or second > 59:
        return False
    if year <= 99:  # JS Date.UTC reads years 0-99 as 1900-1999
        year += 1900
    return day <= _days_in_month(year, month)


def _is_number(v):
    return type(v) is int or type(v) is float  # bool is not a number, as in JS


def _is_safe_integer(v):
    if type(v) is int:
        return abs(v) <= _MAX_SAFE_INTEGER
    return type(v) is float and math.isfinite(v) and v.is_integer() and abs(v) <= _MAX_SAFE_INTEGER


# --- catalog compile (hub src/validate/catalog.ts) and the v1 shape probe ---------------------------------------

class _Leaf:
    __slots__ = ("type", "nullable", "const", "enum", "ids", "pattern", "date_time", "max_length", "minimum", "maximum")


class _Object:
    __slots__ = ("props", "required", "iff_null")

    def __init__(self):
        self.props = {}  # name -> node, in catalog order
        self.required = []
        self.iff_null = []  # (field, sibling): field is present if and only if sibling is null


class _Array:
    __slots__ = ("min", "max", "item", "unique_by")


class _Catalog:
    __slots__ = ("format", "family_prefix", "schema_version", "max_bytes", "envelope", "sections")


class _ProbeError(Exception):
    pass


def _require(condition, why):
    if not condition:
        raise _ProbeError(why)


_FIELD_KEYS = frozenset({
    "path", "type", "nullable", "const", "enum", "ids", "pattern", "format", "max_length", "minimum", "maximum", "min_items",
    "max_items", "items", "unique_by", "present_iff_null", "label", "example", "group", "audience", "retention",
})
_LEAF_TYPES = frozenset({"string", "integer", "boolean"})
# The v1 shape this reader was written for (catalog_version 1 at cf07a4d).
_V1_SHAPE = {"catalog": "guildhub-share", "format": "guildhub-share", "catalog_version": 1, "schema_version": 1,
             "family_prefix": "guildhub-", "max_bytes": 262144}
_V1_ENVELOPE = ["format", "schema_version", "generated_by", "generated_at", "sections"]
_V1_SECTIONS = {"addons.inventory": 1, "core.confirmation": 1}
# Who a field is shown to: the hub, the uploader's guild, or only the member it belongs to ("self").
_V1_AUDIENCES = frozenset({"hub", "guild", "self"})


def _int(v):
    return type(v) is int


def _str_list(v):
    return type(v) is list and bool(v) and all(type(x) is str for x in v)


def _compile_pattern(pattern):
    # Every catalog pattern is anchored ^...$. JS "$" (no m flag) is end of input only; Python's "$" also matches
    # before a final newline, so use \Z.
    _require(type(pattern) is str and pattern.startswith("^") and pattern.endswith("$") and not pattern.endswith("\\$"),
             "pattern not anchored")
    return re.compile(pattern[:-1] + r"\Z")


def _leaf(f):
    t = f["type"]
    _require(t in _LEAF_TYPES, "leaf type")
    n = _Leaf()
    n.type = t
    _require(f.get("nullable", False) in (True, False) and type(f.get("nullable", False)) is bool, "nullable")
    n.nullable = f.get("nullable") is True
    n.const = _NO_CONST
    if "const" in f:
        const = f["const"]
        _require((t == "string" and type(const) is str) or (t == "integer" and _int(const)), "const type")
        n.const = const
    n.enum = None
    if "enum" in f:
        _require(t == "string" and _str_list(f["enum"]), "enum")
        n.enum = frozenset(f["enum"])
    n.ids = None
    if "ids" in f:
        _require(t == "string" and _str_list(f["ids"]), "ids")
        n.ids = frozenset(f["ids"])
    n.pattern = None
    if "pattern" in f:
        _require(t == "string", "pattern on a non-string")
        n.pattern = _compile_pattern(f["pattern"])
        if type(f.get("example")) is str:
            _require(n.pattern.search(f["example"]) is not None, "example fails its own pattern")
    _require(f.get("format", "date-time") == "date-time", "format")
    n.date_time = f.get("format") == "date-time"
    for key in ("max_length", "minimum", "maximum"):
        _require(key not in f or _int(f[key]), key)
    n.max_length = f.get("max_length")
    n.minimum = f.get("minimum")
    n.maximum = f.get("maximum")
    _require(t != "string" or n.const is not _NO_CONST or n.enum is not None or (n.pattern is not None and n.max_length is not None),
             "open string without pattern and max_length")
    for key in ("min_items", "max_items", "items", "unique_by"):
        _require(key not in f, f"{key} on a leaf")
    return n


def _build(fields, prefix, root):
    """Inserts each field under `root`, following "name[]" segments into array items. Parents come first."""
    _require(type(fields) is list and fields, "fields")
    for f in fields:
        _require(type(f) is dict and set(f) <= _FIELD_KEYS, "field keys")
        _require(f.get("audience") in _V1_AUDIENCES, "field audience")
        path = f.get("path")
        _require(type(path) is str and path.startswith(prefix), "field path")
        segments = path[len(prefix):].split(".")
        name = segments.pop()
        _require(re.fullmatch(r"[a-z_]{1,40}", name) is not None, "field name")
        obj = root
        for segment in segments:
            parent = obj.props.get(segment[:-2]) if segment.endswith("[]") else None
            _require(type(parent) is _Array and type(parent.item) is _Object, "parent is not an array of objects")
            obj = parent.item
        _require(name not in obj.props and name != "__proto__", "duplicate or reserved name")
        if f.get("type") == "array":
            node = _Array()
            items = f.get("items")
            _require(items in ("object", "section"), "items")
            node.item = "section" if items == "section" else _Object()
            _require(_int(f.get("min_items")) and _int(f.get("max_items")) and 0 <= f["min_items"] <= f["max_items"], "item bounds")
            node.min, node.max = f["min_items"], f["max_items"]
            _require("unique_by" not in f or type(f["unique_by"]) is str, "unique_by")
            node.unique_by = f.get("unique_by")
            for key in ("const", "enum", "ids", "pattern", "format", "max_length", "minimum", "maximum", "nullable"):
                _require(key not in f, f"{key} on an array")
        else:
            node = _leaf(f)
        obj.props[name] = node
        if "present_iff_null" in f:
            _require(type(f["present_iff_null"]) is str, "present_iff_null")
            obj.iff_null.append((name, f["present_iff_null"]))
        else:
            obj.required.append(name)
    return root


def _probe_shape(raw):
    """Compiles the catalog bytes, or raises when they are not the v1 shape this reader was written for."""
    value, duplicate = _parse_json(raw.decode("utf-8"))
    _require(type(value) is dict and not duplicate, "catalog object")
    for key, want in _V1_SHAPE.items():
        _require(type(value.get(key)) is type(want) and value.get(key) == want, key)
    _require(value["format"].startswith(value["family_prefix"]), "format/family_prefix")
    vocab = value.get("vocab")
    _require(type(vocab) is dict and type(vocab.get("audience")) is dict and set(vocab["audience"]) == _V1_AUDIENCES,
             "audience vocabulary")
    envelope_fields = value.get("envelope")
    _require(type(envelope_fields) is list and [f.get("path") if type(f) is dict else None for f in envelope_fields] == _V1_ENVELOPE,
             "envelope fields")
    envelope = _build(envelope_fields, "", _Object())
    _require(envelope.props["format"].const == value["format"], "envelope format const")
    _require(envelope.props["schema_version"].const == value["schema_version"], "envelope schema_version const")
    _require(envelope.required == _V1_ENVELOPE and not envelope.iff_null, "envelope required")
    sections_node = envelope.props["sections"]
    _require(type(sections_node) is _Array and sections_node.item == "section", "envelope has no sections array")

    sections_list = value.get("sections")
    _require(type(sections_list) is list and sections_list, "sections")
    sections = {}
    for s in sections_list:
        _require(type(s) is dict and type(s.get("kind")) is str and _int(s.get("section_version")), "section")
        _require(s["kind"] not in sections, "duplicate section kind")
        node = _build(s.get("fields"), "sections[].", _Object())
        for key in ("kind", "section_version"):
            _require(key in node.required, f"section {key}")
        _require(node.props["kind"].const == s["kind"], "section kind const")
        _require(node.props["section_version"].const == s["section_version"], "section version const")
        sections[s["kind"]] = (s["section_version"], node)
    _require({kind: version for kind, (version, _) in sections.items()} == _V1_SECTIONS, "v1 section kinds")

    catalog = _Catalog()
    catalog.format = value["format"]
    catalog.family_prefix = value["family_prefix"]
    catalog.schema_version = value["schema_version"]
    catalog.max_bytes = value["max_bytes"]
    catalog.envelope = envelope
    catalog.sections = sections
    return catalog


# --- the walk (hub src/validate/envelope.ts) --------------------------------------------------------------------

class _Reasons:
    __slots__ = ("list", "_seen")

    def __init__(self):
        self.list = []
        self._seen = set()

    @property
    def full(self):
        return len(self.list) >= MAX_REASONS

    def add(self, code, path):
        key = (code, path)
        if self.full or key in self._seen:
            return
        self._seen.add(key)
        self.list.append({"code": code, "path": path})


def _check_leaf(n, v, path, r):
    if type(v) is str and _canary_hit(v):
        return r.add("canary", path)
    if v is None:
        if not n.nullable:
            r.add("wrong_type", path)
        return
    if n.type == "boolean":
        if type(v) is not bool:
            r.add("wrong_type", path)
        return
    if n.type == "integer":
        if not _is_safe_integer(v):
            return r.add("wrong_type", path)
        if n.const is not _NO_CONST and v != n.const:
            return r.add("enum_mismatch", path)
        if (n.minimum is not None and v < n.minimum) or (n.maximum is not None and v > n.maximum):
            r.add("out_of_range", path)
        return
    if type(v) is not str:
        return r.add("wrong_type", path)
    if _NOT_TOKEN.search(v):
        return r.add("free_text", path)
    # From here `v` is printable ASCII, so len() equals the JS (UTF-16) length.
    if n.max_length is not None and len(v) > n.max_length:
        return r.add("out_of_range", path)
    if n.const is not _NO_CONST and v != n.const:
        return r.add("enum_mismatch", path)
    if n.enum is not None and v not in n.enum:
        return r.add("enum_mismatch", path)
    if n.pattern is not None and n.pattern.search(v) is None:
        return r.add("pattern_mismatch", path)
    if n.date_time and not _is_real_date_time(v):
        return r.add("pattern_mismatch", path)
    if n.ids is not None and v not in n.ids:
        r.add("id_not_in_catalog", path)


def _check_object(n, v, path, r, catalog, skip=frozenset()):
    if type(v) is not dict:
        return r.add("wrong_type", path)
    for key in v:
        if key in n.props:
            continue
        r.add("unknown_field", path)
        if _canary_hit(key):
            r.add("canary", path)
    for name in n.required:
        if name not in v:
            r.add("missing_field", f"{path}/{name}")
    for field, sibling in n.iff_null:
        if sibling not in v:
            continue
        want = v[sibling] is None
        if want and field not in v:
            r.add("missing_field", f"{path}/{field}")
        if not want and field in v:
            r.add("unexpected_field", f"{path}/{field}")
    for name, child in n.props.items():
        if r.full:
            return
        if name in skip or name not in v:
            continue
        _check(child, v[name], f"{path}/{name}", r, catalog)


_SECTION_KEYS_CHECKED = frozenset({"kind", "section_version"})
_ENVELOPE_KEYS_CHECKED = frozenset({"format", "schema_version"})


def _check_section(v, path, seen_kinds, r, catalog):
    if type(v) is not dict:
        return r.add("wrong_type", path)
    if "kind" not in v:
        return r.add("missing_field", f"{path}/kind")
    kind = v["kind"]
    if type(kind) is str and _canary_hit(kind):
        return r.add("canary", f"{path}/kind")
    if type(kind) is not str:
        return r.add("wrong_type", f"{path}/kind")
    definition = catalog.sections.get(kind)
    if definition is None:
        return r.add("unknown_section_kind", f"{path}/kind")
    if kind in seen_kinds:
        return r.add("duplicate_entry", path)
    seen_kinds.add(kind)
    if "section_version" not in v:
        return r.add("missing_field", f"{path}/section_version")
    version, node = definition
    if not (_is_number(v["section_version"]) and v["section_version"] == version):
        return r.add("unknown_section_version", f"{path}/section_version")
    _check_object(node, v, path, r, catalog, _SECTION_KEYS_CHECKED)


def _check_array(n, v, path, r, catalog):
    if type(v) is not list:
        return r.add("wrong_type", path)
    if len(v) < n.min or len(v) > n.max:
        r.add("out_of_range", path)
        if len(v) > n.max:
            return
    seen_kinds = set()
    seen_keys = set()
    for i, item in enumerate(v):
        if r.full:
            return
        at = f"{path}/{i}"
        if n.item == "section":
            _check_section(item, at, seen_kinds, r, catalog)
            continue
        _check_object(n.item, item, at, r, catalog)
        if n.unique_by is not None and type(item) is dict:
            key = item.get(n.unique_by)
            if type(key) is str:
                if key in seen_keys:
                    r.add("duplicate_entry", at)
                seen_keys.add(key)


def _check(n, v, path, r, catalog):
    if type(n) is _Leaf:
        _check_leaf(n, v, path, r)
    elif type(n) is _Object:
        _check_object(n, v, path, r, catalog)
    else:
        _check_array(n, v, path, r, catalog)


def _refuse(code, path=""):
    return {"ok": False, "reasons": [{"code": code, "path": path}]}


def _validate(catalog, data):
    limit = catalog.max_bytes
    if isinstance(data, str):
        if _too_large(data, limit):
            return _refuse("too_large")
        text = data
    elif isinstance(data, (bytes, bytearray, memoryview)):
        raw = bytes(data)
        if len(raw) > limit:
            return _refuse("too_large")
        try:
            text = raw.decode("utf-8")  # strict; a byte-order mark is kept, so the parse refuses it
        except UnicodeDecodeError:
            return _refuse("bad_json")
    else:
        return _refuse("bad_json")  # not text and not bytes: never a document
    try:
        parsed, duplicate = _parse_json(text)
    except _BadJson:
        return _refuse("bad_json")
    if type(parsed) is not dict:
        return _refuse("wrong_type")

    fmt = parsed.get("format")
    if type(fmt) is not str or not fmt.startswith(catalog.family_prefix):
        return _refuse("wrong_family", "/format")
    if fmt != catalog.format:
        return _refuse("unknown_format", "/format")
    version = parsed.get("schema_version")
    if not (_is_number(version) and version == catalog.schema_version):
        return _refuse("unknown_schema_version", "/schema_version")

    r = _Reasons()
    _check_object(catalog.envelope, parsed, "", r, catalog, _ENVELOPE_KEYS_CHECKED)
    if r.list:
        return {"ok": False, "reasons": r.list}
    if duplicate:
        return _refuse("duplicate_key")
    return {"ok": True, "doc": parsed}


# --- loading -----------------------------------------------------------------------------------------------------

class _Reader:
    def __init__(self, catalog):
        self._catalog = catalog  # None when the shape probe failed
        self.max_bytes = None if catalog is None else catalog.max_bytes

    def validate(self, data):
        if READER_ID in KILLED_READERS:
            return _refuse("reader_disabled")
        if self._catalog is None:
            return _refuse("reader_unavailable")
        return _validate(self._catalog, data)


def _load_reader(catalog_path, catalog_sha256=CATALOG_SHA256):
    """Loads a reader from a catalog file. Fails closed: any problem gives a reader that refuses every call.

    The module's own reader uses the vendored catalog and the pinned hash. Tests pass a temp path (and, to reach
    the shape checks behind the hash, a matching hash).
    """
    try:
        raw = Path(catalog_path).read_bytes()
        _require(hashlib.sha256(raw).hexdigest() == catalog_sha256, "catalog sha256 differs from the pin")
        return _Reader(_probe_shape(raw))
    except Exception:  # noqa: BLE001 - fail closed on anything: missing file, bad bytes, bad JSON, wrong shape
        return _Reader(None)


_DEFAULT = _load_reader(CATALOG_PATH)
MAX_BYTES = _DEFAULT.max_bytes


def validate_share(data):
    """Validates one guildhub-share v1 document given as str, bytes, bytearray or memoryview.

    Returns {"ok": True, "doc": dict} only when every check passes; otherwise {"ok": False, "reasons": [...]}.
    Never raises on document content.
    """
    return _DEFAULT.validate(data)
