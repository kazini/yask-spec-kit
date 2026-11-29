"""One grammar for ids and item lines: the leading form `- [t-1a2b] <st=STARTED> for=@ana text`, the older trailing form
`- text {#t-1a2b} <st=STARTED> for=@ana`, cites (`[t-a43a/3c9a/o-1234]`), work-log lines and relation lines.

Every pattern comes from the `conventions:` block of config (validated defaults below reproduce the shipped
behaviour). A pattern is data, not code: it is checked against a small allowlist of regex constructs before it is
compiled, so a project's steering files cannot smuggle in a lookaround, a backreference, a capture group or a
catastrophic-backtracking shape. The leading `[]` marker is fixed syntax; configuration changes the ids, not the brackets.

An id is opaque: a 4-hex core with an optional kind prefix (`t-`), where the prefix names the kind and is not part of
the id. A check that finds a bare core accepts it; a written prefix is validated against the configured kinds. Pure
stdlib, no imports from the rest of `wslib` so every module can use it."""
import re
import unicodedata
from collections import namedtuple

CORE = r"[0-9a-f]{4}"
DEFAULTS = {
    "ids": {
        "core": CORE,
        "minted": {"pattern": r"[a-z]-[0-9a-f]{4}",
                   "letters": {"task": "t", "open": "o", "lesson": "l", "rejected": "r", "milestone": "m",
                               "requirement": "q", "criterion": "c", "axiom": "a"}},
        "prefixed": {"pattern": r"[A-Z][A-Z0-9]*-\d+(?:\.\d+)?"},
        "alternatives": [{"pattern": r"[a-z]-[a-z0-9]{3,8}", "mint": False}],
    },
    "status": {"started": ["S", "<S>", "◐", "<◐>"], "done": ["D", "<D>", "✓", "☑", "<✓>", "<☑>"]},
    "relations": {"requires": "requires", "required_by": "required_by", "intersects": "intersects", "touching": "touching"},
}
STAMP = r"\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2})?Z)?"          # a `<...>` timestamp label: date, minute or second
STAMP_RE = re.compile(STAMP)
STARTED = {"S", "<S>", "◐", "<◐>"}                                  # status labels after `[id]`, never inside it
DONE = {"D", "<D>", "✓", "☑", "<✓>", "<☑>"}
PROGRESS = re.compile(r"(?:\d+/\d+|\d+(?:\.\d+)?%)$")
TOOL_ST = {"OPEN", "STARTED", "BLOCKED", "INCOMPLETE", "PENDING"}    # word states the tools read: command states plus agent-written PENDING
ID_KEYS = {"requires", "required_by", "intersects"}
_ALLOWED = re.compile(r"^[\w\-\[\]{}()+*?.|\\^$:,]*$")              # regex syntax and word characters only: no space, no `#`


def valid_status(v):
    """True for a status label value the tools can read: a word state (including PENDING), DONE, or n/m / n%."""
    return v in TOOL_ST or v == "DONE" or bool(PROGRESS.fullmatch(str(v)))
_NESTED = re.compile(r"\((?:\?:)?[^()]*[+*{][^()]*\)[+*{]")         # a repeated group that repeats inside: (a+)+
_BACKREF = re.compile(r"\\[1-9gk]")


class GrammarError(ValueError):
    pass


def _check_pattern(p, what):
    """Validate one pattern before it is compiled; return it. Raises GrammarError with the reason."""
    if not isinstance(p, str) or not p:
        raise GrammarError(f"{what} must be a non-empty string pattern")
    if len(p) > 120:
        raise GrammarError(f"{what} is longer than 120 characters")
    if not _ALLOWED.match(p):
        raise GrammarError(f"{what} {p!r} uses a character a pattern here may not (patterns are data: classes, groups, quantifiers and alternation only)")
    if _BACKREF.search(p):
        raise GrammarError(f"{what} {p!r} uses a backreference")
    if _NESTED.search(p):
        raise GrammarError(f"{what} {p!r} repeats a group that already repeats inside it")
    i, in_cls = 0, False
    while i < len(p):                                                 # no capture group, lookaround or flag group
        c = p[i]
        if c == "\\":
            i += 2
            continue
        if in_cls:
            in_cls = c != "]"
        elif c == "[":
            in_cls = True
        elif c == "(" and not p.startswith("(?:", i):
            raise GrammarError(f"{what} {p!r} has a capture group, lookaround or flag group; only (?:...) is allowed")
        i += 1
    try:
        rx = re.compile(p)
    except re.error as e:
        raise GrammarError(f"{what} {p!r} is not a valid pattern ({e})")
    if rx.fullmatch(""):
        raise GrammarError(f"{what} {p!r} matches the empty string")
    return p


def _merge(base, over):
    out = dict(base)
    for k, v in (over or {}).items():
        out[k] = _merge(base[k], v) if isinstance(v, dict) and isinstance(base.get(k), dict) else v
    return out


class Grammar:
    """Compiled id and item patterns for one configuration."""

    def __init__(self, conventions=None):
        conv = _merge(DEFAULTS, conventions if isinstance(conventions, dict) else {})
        ids = conv["ids"]
        self.core_src = _check_pattern(ids.get("core") or CORE, "conventions.ids.core")
        if not re.fullmatch(self.core_src, "1a2b"):
            raise GrammarError("conventions.ids.core must accept 1a2b")
        minted = ids["minted"]
        self.minted_src = _check_pattern(minted.get("pattern"), "conventions.ids.minted.pattern")
        letters = minted.get("letters") or {}
        if not isinstance(letters, dict) or any(not (isinstance(v, str) and re.fullmatch(r"[a-z]", v)) for v in letters.values()):
            raise GrammarError("conventions.ids.minted.letters must map each kind to one lowercase letter")
        self.letters = {str(k): v for k, v in letters.items()}
        if len(set(self.letters.values())) != len(self.letters):
            raise GrammarError("conventions.ids.minted.letters gives two kinds the same letter")
        for kind, letter in self.letters.items():
            if not re.fullmatch(self.minted_src, f"{letter}-1a2b"):
                raise GrammarError(f"conventions.ids.minted.pattern does not accept the {kind} id {letter}-1a2b")
        self.prefixed_src = _check_pattern((ids.get("prefixed") or {}).get("pattern"), "conventions.ids.prefixed.pattern")
        self.alt_srcs = []
        for n, alt in enumerate(ids.get("alternatives") or []):
            if not isinstance(alt, dict):
                raise GrammarError(f"conventions.ids.alternatives[{n}] must be a map with a pattern")
            self.alt_srcs.append(_check_pattern(alt.get("pattern"), f"conventions.ids.alternatives[{n}].pattern"))
        rel = conv.get("relations")
        if not isinstance(rel, dict):
            raise GrammarError("conventions.relations must map each key spelling to requires, required_by, intersects or touching")
        self.rel_keys = {}                                             # spelling -> canonical relation; a null removes a shipped spelling
        for k, v in rel.items():
            if v is None:
                continue
            if not re.fullmatch(r"[a-z][a-z_-]*", str(k)) or v not in ("requires", "required_by", "intersects", "touching"):
                raise GrammarError(f"conventions.relations.{k} must be a lowercase key mapped to requires, required_by, intersects or touching")
            self.rel_keys[str(k)] = v
        for canon in ("requires", "required_by", "intersects", "touching"):
            if canon not in self.rel_keys.values():
                raise GrammarError(f"conventions.relations leaves no spelling for {canon}")
        st = conv.get("status")
        if not isinstance(st, dict):
            raise GrammarError("conventions.status must map started and done to lists of tokens")
        groups = {}
        for key in ("started", "done"):
            toks = st.get(key)
            if not isinstance(toks, list) or not toks:
                raise GrammarError(f"conventions.status.{key} must be a non-empty list of tokens")
            for t in toks:
                if not isinstance(t, str) or not t or len(t) > 12 or re.search(r"[\s:=\[\]]", t):
                    raise GrammarError(f"conventions.status.{key} token {t!r} must be 1-12 characters with no space, `:`, `=` or square bracket")
                if PROGRESS.fullmatch(t.strip("<>")):
                    raise GrammarError(f"conventions.status.{key} token {t!r} is progress syntax (n/m, n%), which is fixed")
            groups[key] = frozenset(unicodedata.normalize("NFC", t) for t in toks)    # exact match, Unicode-normalised
        if groups["started"] & groups["done"]:
            raise GrammarError("conventions.status gives a token to both started and done")
        self.started, self.done = groups["started"], groups["done"]
        self.id_src = "(?:" + "|".join([self.minted_src] + self.alt_srcs) + ")"     # an id that identifies one item
        self.core_re = re.compile(self.core_src)
        self.id_re = re.compile(self.id_src)
        self.prefixed_re = re.compile(self.prefixed_src)
        # a trailing attribute block `{#t-1a2b key=value}` at the end of a line: group 1 the id, group 2 the key=value run
        self.trail = re.compile(r"\{#(" + self.id_src + r")((?:\s+[\w-]+=[^\s}]+)*)\}\s*$")
        # `{#id` anywhere in a line: a declaration the index and the merge healer must see
        self.label = re.compile(r"\{#(" + self.id_src + r")\b")
        # an id in a leading bracket after nothing, a list marker or a heading marker: `- [c-1a2b] ...`, `### [q-1a2b] ...`, `  [a-1a2b] invariant:`
        self.lead_id = re.compile(r"^[ \t]*(?:[-*+]\s+|#{1,6}\s+)?\[(" + self.id_src + r")(?:\s+[\w-]+=[^\s\]]+)*\]")
        # an id mentioned anywhere: every configured kind letter, the 4-hex core
        letters = "".join(sorted(set(self.letters.values()))) or "a-z"
        self.ref = re.compile(r"\b([" + letters + "]-" + self.core_src + r")\b")
        # the default leading item `- [t-1a2b] <st=STARTED> for=@ana text`; nothing but the id sits in the bracket
        self.lead_plain = re.compile(r"^(?P<indent>[ \t]*)- \[(?P<id>" + self.id_src + "|" + self.core_src + r")\](?P<rest>.*)$")
        # the older leading form `- [t-1a2b for=@ana st=OPEN] text`, still readable but no longer written
        self.lead = re.compile(r"^(?P<indent>[ \t]*)- \[(?P<id>" + self.id_src + "|" + self.core_src + r")(?P<attrs>(?:\s+[\w-]+=[^\s\]]+)*)\](?P<rest>.*)$")

    def kind_of(self, iid):
        """The kind name of an id by its letter, or None (a bare core, a prefixed component id, an unmapped letter)."""
        m = re.match(r"^([a-z])-", iid)
        return next((k for k, v in self.letters.items() if m and v == m.group(1)), None)

    def letter(self, kind, default=None):
        return self.letters.get(kind, default)

    def split(self, iid):
        """(kind letter or None, core) of an id token: `t-1a2b` -> ('t', '1a2b'); `1a2b` -> (None, '1a2b'); `SY-1.2` -> (None, 'SY-1.2')."""
        m = re.match(r"^([a-z])-(.+)$", iid)
        return (m.group(1), m.group(2)) if m else (None, iid)


_G = Grammar()


def grammar():
    return _G


def configure(conventions):
    """Install the grammar for one workspace. A bad `conventions:` block keeps the shipped grammar and returns the reason."""
    global _G
    try:
        _G = Grammar(conventions)
        return None
    except GrammarError as e:
        _G = Grammar()
        return str(e)


class Live:
    """A compiled pattern that follows the installed grammar, so `from .idsyntax import ATTR` keeps working after configure()."""

    def __init__(self, pick):
        self._pick = pick

    def __getattr__(self, name):
        return getattr(self._pick(_G), name)


ID_REF = Live(lambda g: g.ref)           # an id mentioned in prose, any configured kind
ATTR = Live(lambda g: g.trail)           # trailing attribute block: group 1 the id, group 2 the key=value run
LABEL_ID = Live(lambda g: g.label)       # `{#id` anywhere on a line
ID_ITEM = LABEL_ID


def maybe_item(line):
    """A cheap test before parse_item: could this line declare an item in either form?"""
    return "{#" in line or line.lstrip().startswith("- [")


def declared_ids(text):
    """Every full id a block of text declares: trailing `{#id` labels anywhere on a line, and a leading `[id ...]` after a list or
    heading marker. A cite is not a declaration: `[c-1a2b]` in the middle of a sentence does not count."""
    out = []
    for ln in text.split("\n"):
        out += [m.group(1) for m in _G.label.finditer(ln)]
        m = _G.lead_id.match(ln)
        if m and not WORKLOG.match(ln):
            out.append(m.group(1))
    return out


def item_key(line):
    """The id a line declares in either form, for the merge healer: a trailing label anywhere, or a leading bracket; None otherwise."""
    m = _G.label.search(line)
    if m:
        return m.group(1)
    m = _G.lead.match(line)
    return m.group("id") if m and _G.id_re.fullmatch(m.group("id")) and not WORKLOG.match(line) else None


# -- item lines ----------------------------------------------------------------------------------
class Item(tuple):
    """(text, id, attrs) as parse_item has always returned, plus where it came from. `text` keeps its indent and `- `;
    `form` is "lead" or "trail"; `body` is the free text with neither marker nor id."""

    def __new__(cls, text, iid, attrs, form, indent, body):
        self = super().__new__(cls, (text, iid, attrs))
        self.form, self.indent, self.body = form, indent, body
        return self


def _skip_colon(s, i):
    """`:` outside a container separates labels like a space; consume one when it sits immediately after a label."""
    return i + 1 if i < len(s) and s[i] == ":" else i


def _nfc(s):
    return unicodedata.normalize("NFC", s)


def _skip_sep(s, i):
    """After a container or quote, one `:`, `,` or `;` separates the next label: `requires=[a],intersects=[b]; touching=<c>` is three."""
    return i + 1 if i < len(s) and s[i] in ":,;" else i


def _value_end(raw):
    """(value without its container, characters consumed, container) from the start of `raw`, or (None, 0, "") if there is no value
    here. The container is `<`, `[`, a quote character, or "" for a bare value."""
    if not raw or raw[0].isspace():
        return None, 0, ""
    if raw[0] in "<[":
        close = ">" if raw[0] == "<" else "]"
        j = raw.find(close, 1)
        return (raw[1:j], _skip_sep(raw, j + 1), raw[0]) if j > 0 else (None, 0, "")
    if raw[0] in "\"'":
        j = raw.find(raw[0], 1)
        return (raw[1:j], _skip_sep(raw, j + 1), raw[0]) if j > 0 else (None, 0, "")
    j = 0
    while j < len(raw) and not raw[j].isspace() and raw[j] != ":":
        j += 1
    val = raw[:j]
    return val, _skip_colon(raw, j), ""


def _head_labels(rest, seen=None):
    """(attrs, free text) from the labels and attributes at the start of `rest`. Status, timestamp and `key=value` tokens may
    appear in any order; outside `<...>`/`[...]` a `:` separates labels like a space (`for=@ana:<st=DONE>: Example`), so a
    label may be closed by one before the text. The first token that is not a label begins the text. Containers are stripped
    from values so the tools see bare ids, paths and dates; `render_item` puts the right container back. When `seen` is a list,
    each `key=value` is appended to it as (key, value, container) in written order, so a caller can tell `[ids]` from `<labels>`."""
    attrs, i, n = {}, 0, len(rest)
    while i < n:
        if rest[i].isspace() or rest[i] == ":":
            i += 1
            continue
        if rest[i] == "<":
            j = rest.find(">", i + 1)
            if j < 0:
                break
            inner = rest[i + 1:j]
            if STAMP_RE.fullmatch(inner):
                attrs["stamp"] = inner
            elif inner.startswith("st=") and inner[3:]:
                attrs["st"] = inner[3:]
            elif _nfc(inner) in _G.started:
                attrs["st"] = "STARTED"
            elif _nfc(inner) in _G.done or inner == "100%":
                attrs["st"] = "DONE"
            elif PROGRESS.fullmatch(inner):
                attrs["st"] = inner
            else:
                break
            i = _skip_colon(rest, j + 1)
            continue
        j = i
        while j < n and not rest[j].isspace() and rest[j] != ":":
            j += 1
        tok = rest[i:j]
        if _nfc(tok) in _G.started:
            attrs["st"] = "STARTED"
        elif _nfc(tok) in _G.done or tok == "100%":
            attrs["st"] = "DONE"
        elif PROGRESS.fullmatch(tok):
            attrs["st"] = tok
        else:
            m = re.match(r"^([A-Za-z][\w-]*)=", rest[i:])
            if not m:
                break
            val, used, form = _value_end(rest[i + m.end():])
            if val is None:
                break
            attrs[m.group(1)] = val
            if seen is not None:
                seen.append((m.group(1), val, form))
            i += m.end() + used
            continue
        i = _skip_colon(rest, j)
    return attrs, rest[i:].strip()


def parse_item(line, kind=None):
    """Item for a line that declares one id, in either form, else None. `kind` (a letter) is for a file whose items carry no
    prefix: a bare 4-hex core is accepted there and read as `<kind>-<core>`. A multi-id bracket is a work-log cite, not an item."""
    m = _G.lead_plain.match(line)
    if m and WORKLOG.match(line):
        return None
    if m:
        iid = m.group("id")
        if _G.core_re.fullmatch(iid) and not _G.id_re.fullmatch(iid):
            if not kind:
                return None
            iid = f"{kind}-{iid}"
        attrs, body = _head_labels(m.group("rest"))
        return Item(f"{m.group('indent')}- {body}" if body else f"{m.group('indent')}-", iid, attrs, "lead", m.group("indent"), body)
    m = _G.lead.match(line)
    if m and WORKLOG.match(line):
        return None
    if m:
        iid = m.group("id")
        if _G.core_re.fullmatch(iid) and not _G.id_re.fullmatch(iid):
            if not kind:
                return None
            iid = f"{kind}-{iid}"
        attrs = dict(a.split("=", 1) for a in m.group("attrs").split())
        body = m.group("rest").strip()
        return Item(f"{m.group('indent')}- {body}" if body else f"{m.group('indent')}-", iid, attrs, "lead", m.group("indent"), body)
    m = _G.trail.search(line)
    if not m:
        return None
    text = line[:m.start()].rstrip()
    attrs = dict(a.split("=", 1) for a in m.group(2).split())
    indent = text[:len(text) - len(text.lstrip())]
    return Item(text, m.group(1), attrs, "trail", indent, re.sub(r"^-\s+", "", text.lstrip()))


def _render_attr(key, value):
    """Write one attribute after `[id]`: `[...]` for an id list, `<...>` for a content label, bare otherwise."""
    v = str(value)
    if v.startswith(("[", "<")):
        return f"{key}={v}"
    toks = [t for t in re.split(r"\s*[;,]\s*|\s+", v) if t]
    if _G.rel_keys.get(key, "touching") != "touching" and toks and all(_G.id_re.fullmatch(t) or _G.core_re.fullmatch(t) for t in toks):
        return f"{key}=[{compress_ids(toks)}]"
    if any(c.isspace() for c in v) or (key == "touching" and any(c in v for c in "/#.:")):
        return f"{key}=<{v}>"
    return f"{key}={v}"


def render_item(text, iid, attrs, form="trail"):
    """The line body for an item, without the `- ` marker the caller adds. The leading form keeps only the id in `[id]` and
    writes status, timestamp and attributes after it; the older trailing `{#id k=v}` form stays readable."""
    if form == "lead":
        parts = []
        if attrs.get("st") not in (None, ""):
            parts.append(f"<st={attrs['st']}>")
        if attrs.get("stamp") not in (None, ""):
            parts.append(f"<{attrs['stamp']}>")
        parts += [_render_attr(k, v) for k, v in attrs.items()
                  if k not in ("st", "stamp") and v not in (None, "")]
        head = " ".join(parts)
        return f"[{iid}] {head} {text}".rstrip() if text else f"[{iid}] {head}".rstrip()
    block = " ".join(f"{k}={v}" for k, v in attrs.items() if v not in (None, ""))
    return f"{text} {{#{iid}{' ' + block if block else ''}}}"


# -- cites ---------------------------------------------------------------------------------------
def expand_cite(inner):
    """Expand the inside of a cite bracket into full tokens. `t-a43a/3c9a/o-1234` -> [t-a43a, t-3c9a, o-1234]: the first token is a
    4-hex core with an optional kind prefix, each later slash part a bare core inheriting the first token's prefix, or a full
    id that switches kind for that part. Raises GrammarError with the reason when the bracket is not a valid cite."""
    if not inner or re.search(r"\s", inner):
        raise GrammarError("no spaces inside an id bracket")
    parts = inner.split("/")
    first = parts[0]
    if _G.id_re.fullmatch(first):
        prefix = first[0] if re.match(r"[a-z]-", first) else ""
    elif _G.core_re.fullmatch(first):
        prefix = ""
    else:
        raise GrammarError(f"{first} is not an id")
    out = [first]
    for p in parts[1:]:
        if _G.core_re.fullmatch(p):
            out.append(f"{prefix}-{p}" if prefix else p)
        elif _G.id_re.fullmatch(p):
            out.append(p)
        else:
            raise GrammarError(f"{p} is not a 4-hex core or a full id")
    if len(set(out)) != len(out):
        raise GrammarError("an id appears twice in one bracket")
    return out


def stamp_problem(label):
    """None for a valid `<...>` timestamp label, else why not. Only the shape and UTC are validated; a time is never inferred."""
    if not STAMP_RE.fullmatch(label):
        return f"<{label}> is not <YYYY-MM-DD>, <YYYY-MM-DDTHH:MMZ> or <YYYY-MM-DDTHH:MM:SSZ> (UTC)"
    from datetime import datetime
    fmt = "%Y-%m-%d" if "T" not in label else ("%Y-%m-%dT%H:%M:%S" if label.count(":") == 2 else "%Y-%m-%dT%H:%M")
    try:
        datetime.strptime(label.rstrip("Z"), fmt)
    except ValueError:
        return f"<{label}> is not a real date or time"
    return None


# -- worklog lines and dependency sub-lines ------------------------------------------------------
WORKLOG = re.compile(r"^(?P<indent>[ \t]*)- \[(?P<ids>[^\]\s]+)\]\s+<(?P<label>" + STAMP + r")>:(?:\s|$)")
SUBLINE = re.compile(r"^(?P<indent>[ \t]+)(?P<key>requires|required_by|touching):[ \t]*(?P<rest>.*)$")
BRACKET = re.compile(r"^\[([^\]]*)\](?P<text>.*)$")


def parse_subline(line):
    """(key, ids or paths, text) for an indented `requires:`/`required_by:`/`touching:` line, else None. The id lines hold one
    square-bracket cite and what follows the bracket is explanation; touching is a comma-separated path list with no spaces.
    Raises GrammarError for a bracket that is not a valid cite."""
    m = SUBLINE.match(line)
    if not m:
        return None
    key = m.group("key")
    rest = m.group("rest").strip()
    if key == "touching":
        return key, [p for p in rest.split(",") if p], ""
    b = BRACKET.match(rest)
    if not b:
        raise GrammarError(f"{m.group('key')}: needs a square-bracket id list such as [t-1a2b/3c4d]")
    return key, expand_cite(b.group(1)), b.group("text").strip()


# -- relation lines ------------------------------------------------------------------------------
Rel = namedtuple("Rel", "key spelled kind values")    # key: canonical name; spelled: as written; kind: "ids" or "labels"
REL_LINE = re.compile(r"^[ \t]+(?:[-*+][ \t]+)?(?P<rest>\S.*)$")


def split_labels(value):
    """Entries of a `<...>` content-label value: they separate on `;`, `,` or spaces, and a quoted entry keeps its spaces."""
    out = []
    for m in re.finditer(r'"([^"]*)"|\'([^\']*)\'|([^\s;,]+)', value or ""):
        tok = next(g for g in m.groups() if g is not None)
        if tok:
            out.append(tok)
    return out


def compress_ids(tokens):
    """Write an id list the way a cite does: the first id in full, each later id as a bare core when it shares that prefix."""
    out, first = [], None
    for n, t in enumerate(tokens):
        pre, core = _G.split(t)
        if n == 0:
            first = pre
            out.append(t)
        else:
            out.append(core if pre == first and _G.core_re.fullmatch(core) else t)
    return "/".join(out)


def id_tokens(value, kind=None):
    """Full ids in a relation value, never raising: groups separate on `,` or `;` and expand like a cite (`t-a43a/cb18`), and a bare
    core takes `kind` (a kind letter) when one is given. A group that is not a valid cite is kept as written so a check can name it."""
    out = []
    for part in re.split(r"\s*[;,]\s*", str(value or "").strip()):
        if not part:
            continue
        try:
            toks = expand_cite(part)
        except GrammarError:
            toks = [part]
        for t in toks:
            if kind and _G.core_re.fullmatch(t) and not _G.id_re.fullmatch(t):
                t = f"{kind}-{t}"
            if t not in out:
                out.append(t)
    return out


def parse_relations(line):
    """(relations, text) for a relation line, else None. A relation line is indented, with or without a `- ` marker and any state or
    timestamp labels, and carries `requires=`, `required_by=`, `intersects=` or `touching=` (spellings from `conventions.relations`) as
    its leading keys. Several keys may share the line, separated by `,`, `;` or a space, and the container follows the value: `[...]` an
    id list (expanded like a cite), `<...>` content labels. Text after the last key is explanation. The older indented `requires:`,
    `required_by:` and `touching:` spelling is read too. Raises GrammarError for a list that is not a valid cite."""
    m = SUBLINE.match(line)
    if m:
        key, vals, text = parse_subline(line)
        canon = _G.rel_keys.get(m.group("key"), key)
        return [Rel(canon, m.group("key"), "labels" if canon == "touching" else "ids", vals)], text
    m = REL_LINE.match(line)
    if not m:
        return None
    seen = []
    _, text = _head_labels(m.group("rest"), seen)
    rels = []
    for spelled, value, form in seen:
        canon = _G.rel_keys.get(spelled)
        if not canon:
            continue
        if form == "[" or (form == "" and canon != "touching"):
            if form == "[":
                if not value:
                    raise GrammarError(f"{spelled}=[] is empty: drop the line instead (there is no {spelled}=none)")
                try:
                    vals = expand_cite(value)
                except GrammarError as e:
                    raise GrammarError(f"{spelled}=[{value}]: {e}")
            else:
                vals = id_tokens(value)
            rels.append(Rel(canon, spelled, "ids", vals))
        else:
            rels.append(Rel(canon, spelled, "labels", ([value] if value else []) if form in ('"', "'") else split_labels(value)))
    return (rels, text) if rels else None


def relation_fields(attrs, rels=(), kind=None):
    """What one item says about its relations, from its line attributes and the relation lines under it, as the strings the tools
    read: `requires`, `required_by` and `intersects` as comma-joined full ids and `touching` as comma-joined entries. `requires` holds
    only what was written under requires; `required_by` is the reverse edge (who depends on this item) and never blocks it.
    `intersects` marks items developed together, so two that intersect must not wait on each other; its implied-requires effect
    belongs to cleanup (t-639a), not to readiness. A bare core takes `kind`. A key nothing wrote is absent."""
    def full(t):
        return f"{kind}-{t}" if kind and _G.core_re.fullmatch(t) and not _G.id_re.fullmatch(t) else t
    ids, touch = {"requires": [], "required_by": [], "intersects": []}, []
    for k, v in attrs.items():
        canon = _G.rel_keys.get(k)
        if canon == "touching" and v:
            touch += [x for x in split_labels(v) if x not in touch]
        elif canon and v:
            ids[canon] += [x for x in id_tokens(v, kind) if x not in ids[canon]]
    for r in rels:
        if r.key == "touching":
            touch += [x for x in r.values if r.kind == "labels" and x not in touch]
        elif r.kind == "ids":
            ids[r.key] += [x for x in map(full, r.values) if x not in ids[r.key]]
    out = {}
    if ids["requires"]:
        out["requires"] = ",".join(ids["requires"])
    if ids["required_by"]:
        out["required_by"] = ",".join(ids["required_by"])
    if ids["intersects"]:
        out["intersects"] = ",".join(ids["intersects"])
    if touch:
        out["touching"] = ", ".join(touch)
    return out


def scan_items(text, kind=None):
    """[(line number, Item, relation fields)] for each top-level `- ` item line in `text`, with the relation facts from the item line
    and from the relation lines indented below it, up to a blank line or the next top-level line. Never raises: a bad list in a
    relation line is left for `ws check` to report."""
    found, cur = [], None
    for n, ln in enumerate(text.split("\n"), 1):
        if ln.startswith("- "):
            it = parse_item(ln, kind) if maybe_item(ln) else None
            cur = [n, it, []] if it else None
            if cur:
                found.append(cur)
        elif not ln.strip():
            cur = None
        elif cur and ln[:1] in " \t":
            try:
                parsed = parse_relations(ln)
            except GrammarError:
                parsed = None
            if parsed:
                cur[2] += parsed[0]
    return [(n, it, relation_fields(it[2], rels, kind)) for n, it, rels in found]

