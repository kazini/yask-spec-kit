"""Markdown spacing: `ws check --format`, and the scan the periodic watcher reuses ([t-0dbf]).

Only blank lines are ever proposed or changed. The text is read as the gaps between non-blank lines; each rule says how many blank
lines a gap needs, so a fix inserts or removes blank lines and nothing else, and a second run finds nothing. Front matter, fenced
code and generated blocks are opaque. The shipped rules implement `playbooks/document-format.md#Short-writing`; they live in the
`format:` block of `config.yaml` as data, and a project can switch one off, change its numbers, override its pattern or add its own.

    format.detections.<name>:
      enabled: true
      pattern: <regex>          # the line the rule is about; patterns are data and pass the same safety check as id patterns
      fix: {blank-before: 2, blank-after: 0}     # a fixed vocabulary: at least N blank lines before; exactly N after a paragraph
      fix: id-list                               # the built-in custom-ID item list rule (no pattern)
A definition that is not valid stops the run before anything is read for fixing; nothing in a definition is ever executed."""
import re
from pathlib import Path

from .idsyntax import WORKLOG, GrammarError, _check_pattern
from .repo import WsError, match
from .util import atomic_write, emit, parse_item

DEFAULT_IGNORE = ["_steering/.yask", "_workboard/meetings", "_workboard/reports"]
DEFAULTS = {
    "heading-spacing": {"enabled": True, "pattern": r"^\x23{1,6}\s\S", "fix": {"blank-before": 2, "blank-after": 0}},
    "id-list-spacing": {"enabled": True, "fix": "id-list"},
}
NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
FENCE = re.compile(r"^\s*(```|~~~)")
GEN_START = re.compile(r"^\s*<!--\s*ws:generated:\S+\s+start\s*-->\s*$")
GEN_END = re.compile(r"^\s*<!--\s*ws:generated:\S+\s+end\s*-->\s*$")
NOT_PARAGRAPH = re.compile(r"^\s*(?:[-*+]\s|\d+[.)]\s|\||>|#|<|```|~~~|---+\s*$|===+\s*$)")


class RuleError(WsError):
    pass


def load_rules(repo):
    """[(name, rule)] from `format.detections`, each rule validated; raises RuleError listing every problem."""
    cfg = (repo.config.get("format") or {}).get("detections")
    dets = cfg if isinstance(cfg, dict) else DEFAULTS
    out, bad = [], []
    for name, d in dets.items():
        name = str(name)
        if not NAME.match(name):
            bad.append(f"detection {name!r}: the name is 1-40 characters of a-z, 0-9 and '-'")
            continue
        if not isinstance(d, dict):
            bad.append(f"detection {name}: expected a map with enabled, pattern and fix")
            continue
        unknown = sorted(set(d) - {"enabled", "pattern", "fix"})
        if unknown:
            bad.append(f"detection {name}: unknown key(s) {', '.join(map(str, unknown))} (allowed: enabled, pattern, fix)")
            continue
        if d.get("enabled", True) is False:
            continue
        if d.get("enabled", True) is not True:
            bad.append(f"detection {name}: enabled is true or false")
            continue
        fix, rule = d.get("fix"), {"name": name}
        try:
            if fix == "id-list":
                if "pattern" in d:
                    raise GrammarError("the id-list rule takes no pattern")
                rule["kind"] = "id-list"
            elif isinstance(fix, dict) and fix:
                extra = sorted(set(fix) - {"blank-before", "blank-after"})
                if extra:
                    raise GrammarError(f"unknown fix rule(s) {', '.join(map(str, extra))} (allowed: blank-before, blank-after, or the word id-list)")
                for k, v in fix.items():
                    if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= 5:
                        raise GrammarError(f"fix {k} is a whole number from 0 to 5")
                rule.update(kind="lines", before=fix.get("blank-before"), after=fix.get("blank-after"),
                            rx=re.compile(_check_pattern(d.get("pattern"), f"detection {name} pattern")))
            else:
                raise GrammarError("fix is a map of blank-before / blank-after, or the word id-list")
        except GrammarError as e:
            bad.append(f"detection {name}: {e}")
            continue
        out.append(rule)
    if bad:
        raise RuleError("format detections are not valid, so nothing was checked or fixed:\n  " + "\n  ".join(bad), 2)
    return out


# -- reading a document as gaps ----------------------------------------------------------------
def _regions(lines):
    """Per line: True when it sits in front matter, fenced code or a generated block (the delimiting lines included)."""
    opaque, i, n = [False] * len(lines), 0, len(lines)
    if n and lines[0].strip() == "---":
        j = next((k for k in range(1, n) if lines[k].strip() == "---"), None)
        if j is not None:
            opaque[:j + 1] = [True] * (j + 1)
            i = j + 1
    fence = gen = False
    while i < n:
        ln = lines[i]
        if gen:
            opaque[i] = True
            gen = not GEN_END.match(ln)
        elif fence:
            opaque[i] = True
            fence = not FENCE.match(ln)
        elif FENCE.match(ln):
            opaque[i] = fence = True
        elif GEN_START.match(ln):
            opaque[i] = gen = True
        i += 1
    return opaque


def _is_item(ln):
    return ln[:2] == "- " and (bool(WORKLOG.match(ln)) or parse_item(ln) is not None)


def scan_lines(lines, rules):
    """Proposals as dicts {rule, line, have, want}: `line` is the 1-based line the gap sits above, `have` and `want` blank counts.
    Two rules that disagree about one gap make no proposal for it; a conflict is reported with want None."""
    opaque = _regions(lines)
    solid = [i for i, l in enumerate(lines) if l.strip()]
    want = {}                                                   # solid-index -> {"min": [(n, rule)], "max": [(n, rule)]}

    def need(k, lo=None, hi=None, rule=""):
        w = want.setdefault(k, {"min": [], "max": []})
        if lo is not None:
            w["min"].append((lo, rule))
        if hi is not None:
            w["max"].append((hi, rule))

    for k, i in enumerate(solid):                               # k: index of solid line i; gap k sits between solid[k-1] and solid[k]
        if opaque[i]:
            continue
        prev = solid[k - 1] if k else None
        nxt = solid[k + 1] if k + 1 < len(solid) else None
        for r in rules:
            if r["kind"] != "lines" or not r["rx"].search(lines[i]):
                continue
            if r["before"] is not None and prev is not None and not opaque[prev] and not (r["rx"].search(lines[prev])):
                need(k, lo=r["before"], rule=r["name"])
            elif r["before"] is not None and prev is not None and opaque[prev] and not _front_matter_end(lines, opaque, prev):
                need(k, lo=r["before"], rule=r["name"])
            if r["after"] is not None and nxt is not None and not opaque[nxt] and not NOT_PARAGRAPH.match(lines[nxt]):
                need(k + 1, lo=r["after"], hi=r["after"], rule=r["name"])
    if any(r["kind"] == "id-list" for r in rules):
        name = next(r["name"] for r in rules if r["kind"] == "id-list")
        blocks = []                                             # (first solid k, last solid k) of each top-level ID item and its indented lines
        k = 0
        while k < len(solid):
            i = solid[k]
            if not opaque[i] and lines[i][:1] not in (" ", "\t") and _is_item(lines[i]):
                e = k
                while e + 1 < len(solid) and not opaque[solid[e + 1]] and lines[solid[e + 1]][:1] in (" ", "\t"):
                    e += 1
                blocks.append((k, e))
                k = e + 1
            else:
                k += 1
        for b, (s, e) in enumerate(blocks):
            top = b == 0 or blocks[b - 1][1] + 1 != s
            if top:
                prevk = s - 1
                if prevk >= 0 and not _front_matter_end(lines, opaque, solid[prevk]):
                    need(s, lo=1, rule=name)                    # a blank line before the top of the list
            else:
                tight = blocks[b - 1][0] == blocks[b - 1][1] and s == e
                need(s, lo=None if tight else 1, hi=0 if tight else None, rule=name)
    out = []
    for k, w in sorted(want.items()):
        if k <= 0 or k >= len(solid):
            continue
        lo = max((n for n, _ in w["min"]), default=None)
        hi = min((n for n, _ in w["max"]), default=None)
        have = solid[k] - solid[k - 1] - 1
        rule = (w["min"] + w["max"])[0][1]
        if lo is not None and hi is not None and lo > hi:
            out.append({"rule": rule, "line": solid[k] + 1, "have": have, "want": None, "at": solid[k - 1] + 1, "conflict": True})
            continue
        target = have
        if lo is not None and have < lo:
            target = lo
        if hi is not None and have > hi:
            target = hi
        if target != have:
            out.append({"rule": rule, "line": solid[k] + 1, "have": have, "want": target, "at": solid[k - 1] + 1, "conflict": False})
    return out


def _front_matter_end(lines, opaque, i):
    """True when solid line i is the closing `---` of the front matter: a first heading right under it needs no blank lines."""
    if not opaque[i] or not lines or lines[0].strip() != "---":
        return False
    j = next((k for k in range(1, len(lines)) if lines[k].strip() == "---"), None)
    return j == i


def apply_lines(lines, props):
    """The lines with every non-conflict proposal applied: blank lines inserted or removed, no other line touched."""
    out, cut = list(lines), sorted((p for p in props if not p["conflict"]), key=lambda p: -p["at"])
    for p in cut:
        a, b = p["at"], p["line"] - 1                            # blank lines occupy out[a:b]
        out[a:b] = [""] * p["want"]
    return out


def message(p):
    if p["conflict"]:
        return f"{p['rule']}: two rules ask for different blank-line counts here; left as written"
    word = "blank line" if p["want"] == 1 else "blank lines"
    return f"{p['rule']}: {'needs' if p['want'] > p['have'] else 'has too many'}: want {p['want']} {word} above this line, found {p['have']}"


def scan_text(text, rules):
    nl = "\r\n" if "\r\n" in text else "\n"
    lines = text.split(nl)
    return scan_lines(lines, rules), lines, nl


# -- the command -------------------------------------------------------------------------------
def scope(repo, paths=(), ignore=()):
    """Markdown files in scope: `format.paths` and --path (empty = the whole project), minus `format.ignore` and --ignore."""
    fmt = repo.config.get("format") or {}
    keep = list(paths) or [str(x) for x in (fmt.get("paths") or [])]
    skip = [str(x) for x in (fmt.get("ignore") if "ignore" in fmt else DEFAULT_IGNORE) or []] + list(ignore)
    out = []
    for f in repo.md_files(include_archive=False):
        if keep and not any(match(f, p.rstrip("/")) for p in keep):
            continue
        if any(match(f, s.rstrip("/")) for s in skip):
            continue
        out.append(f)
    return out


def read_text(path):
    try:
        return Path(path).read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        return None


def cmd_format(repo, a):
    rules = load_rules(repo)                                    # stops here, before any file is read, if a definition is invalid
    paths = [p for x in (getattr(a, "path", None) or []) for p in x.split(",") if p]
    ign = [p for x in (getattr(a, "ignore", None) or []) for p in x.split(",") if p]
    files = scope(repo, paths, ign)
    rows, changed, skipped = [], [], []
    for f in files:
        text = read_text(repo.abs(f))
        if text is None:
            skipped.append(f)
            continue
        props, lines, nl = scan_text(text, rules)
        for p in props:
            rows.append({"path": f, **p, "message": message(p)})
        fixable = [p for p in props if not p["conflict"]]
        if a.apply and fixable:
            atomic_write(repo.abs(f), nl.join(apply_lines(lines, props)))
            changed.append(f)
    fixable_n = sum(1 for r in rows if not r["conflict"])
    out = {"files_checked": len(files), "proposals": rows, "applied": bool(a.apply), "changed": changed, "skipped": skipped}
    if getattr(a, "json", False):
        emit(a, out, "")
    else:
        for r in rows:
            print(f"fmt   {r['rule']:16} {r['path']}:{r['line']}  {r['message']}")
        if a.apply:
            print(f"\nfixed {fixable_n} gap(s) in {len(changed)} file(s); only blank lines changed" + (f"; {len(rows) - fixable_n} conflict(s) left as written" if len(rows) != fixable_n else ""))
        else:
            print(f"\n{len(rows)} proposal(s) in {len({r['path'] for r in rows})} of {len(files)} file(s) (dry run; add --apply to change blank lines only)" if rows
                  else f"\nno spacing issues in {len(files)} file(s)")
    return 0 if (a.apply or not rows) else 1
