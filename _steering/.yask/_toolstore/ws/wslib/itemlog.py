"""`ws log item`: append one stamped work-log line to the bottom of an Item Log section.

    ws log item <ids> "<text>" [--file PATH] [--section HEADING] [--at <stamp>] [--dry-run] [--json]

The line is `- [<ids>] <UTC minute>: <text>`, the work-log form in `conventions.md#Labels`. The tool owns the timestamp (the system
clock, UTC, to the minute; seconds only when the previous entry shares the minute), validates the id bracket like a cite, takes the
short write lock and re-reads the file inside it, and appends after the last entry so a newer action never sits above an older one.
It never rewrites an existing line, never backfills a time, and refuses a generated block. Per-person daily logs stay with `ws log add`.
"""
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from .checks import known_ids
from .idsyntax import STAMP_RE, GrammarError, WORKLOG, expand_cite, grammar, stamp_problem
from .repo import WsError
from .util import atomic_write, emit, locked, now, warn

DEFAULT_SECTION = "Item log"
GENERATED = re.compile(r"<!--\s*ws:generated:")


def _target(repo, a):
    """(relative path, section heading): the flags, else `item_log:` in config. Nothing is guessed."""
    cfg = repo.config.get("item_log") or {}
    rel = a.file or cfg.get("file")
    if not rel:
        raise WsError("no Item Log file: pass --file PATH or set item_log.file in _steering/.ws/config.yaml", 2)
    p = Path(str(rel))
    try:
        rel = (p.resolve().relative_to(repo.root.resolve()) if p.is_absolute() else Path(str(rel))).as_posix()
    except ValueError:
        raise WsError(f"{rel} is outside the workspace", 2)
    if ".." in Path(rel).parts or rel.startswith(("_steering/.yask", "_steering/.ws")):
        raise WsError(f"{rel}: not a place an Item Log can live", 2)
    if not rel.endswith(".md") or not repo.abs(rel).is_file():
        raise WsError(f"{rel} is not an existing Markdown file", 2)
    return rel, (a.section or cfg.get("section") or DEFAULT_SECTION)


def _stamp(a, last_label):
    """(label, notes). Only the system clock or an explicit, valid, non-future --at; never an inferred time."""
    cur = now()
    if a.at:
        label = a.at.strip().strip("<>")
        problem = stamp_problem(label)
        if problem:
            raise WsError(problem, 2)
        if "T" in label:
            fmt = "%Y-%m-%dT%H:%M:%S" if label.count(":") == 2 else "%Y-%m-%dT%H:%M"
            if datetime.strptime(label.rstrip("Z"), fmt).replace(tzinfo=timezone.utc) > cur.replace(second=59):
                raise WsError(f"<{label}> is in the future (UTC now is {cur.strftime('%Y-%m-%dT%H:%MZ')}); a time is never invented ahead", 2)
        elif datetime.strptime(label, "%Y-%m-%d").date() > cur.date():
            raise WsError(f"<{label}> is in the future (UTC today is {cur.date()})", 2)
        notes = []
        if last_label and label < last_label:
            notes.append(f"note: <{label}> is earlier than the last entry <{last_label}>; the list is append-down, so it stays at the bottom")
        return label, notes
    label = cur.strftime("%Y-%m-%dT%H:%MZ")
    if last_label and last_label[:16] == label[:16] and "T" in last_label and not os.environ.get("WS_NOW"):
        label = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")      # two events in one minute: the second keeps its seconds
    return label, []


def _place(raw, section):
    """(lines, newline, index to insert at, (last entry line, match) or None). Fenced code is skipped, a generated block is
    refused, and the new line goes after the last top-level list line and the indented lines that belong to it."""
    nl = "\r\n" if "\r\n" in raw else "\n"
    lines = raw.split(nl)
    fenced, head = False, None
    for i, ln in enumerate(lines):
        if ln.lstrip().startswith("```"):
            fenced = not fenced
        elif not fenced and re.fullmatch(r"##\s+" + re.escape(section) + r"\s*", ln, re.I):
            head = i
            break
    if head is None:
        raise WsError(f"no '## {section}' heading in the file", 2)
    end, fenced = len(lines), False
    for i in range(head + 1, len(lines)):
        if lines[i].lstrip().startswith("```"):
            fenced = not fenced
        elif not fenced and lines[i].startswith("## "):
            end = i
            break
    if any(GENERATED.search(l) for l in lines[head + 1:end]):
        raise WsError(f"'## {section}' holds a generated block: the tool rewrites it on refresh, so a line added here would be lost", 2)
    last, fenced = None, False
    for i in range(head + 1, end):
        if lines[i].lstrip().startswith("```"):
            fenced = not fenced
        elif not fenced and lines[i].startswith("- "):
            last = i
    if last is None:
        stop = end
        while stop > head + 1 and not lines[stop - 1].strip():
            stop -= 1
        return lines, nl, stop, None
    at = last + 1
    while at < end and lines[at][:1] in (" ", "\t") and lines[at].strip():
        at += 1
    m = WORKLOG.match(lines[last])
    return lines, nl, at, ((lines[last], m) if m else None)


def cmd_item(repo, a):
    raw_text = " ".join(a.text)
    if "\n" in raw_text or "\r" in raw_text:
        raise WsError("an Item Log entry is one line of text", 2)
    text = " ".join(raw_text.split())
    if not text:
        raise WsError("the entry text is empty", 2)
    try:
        toks = expand_cite(a.ids)
    except GrammarError as e:
        raise WsError(f"ids {a.ids!r}: {e}", 2)
    rel, section = _target(repo, a)
    g = grammar()
    known = known_ids(repo, {})
    cores = {g.split(i)[1] for i in known}
    unknown = [t for t in toks if not (t in known or (g.core_re.fullmatch(t) and t in cores))]
    notes = [f"note: {t} names no item in the workspace (a typo, or an item that left no trace); `ws check` will warn on this cite" for t in unknown]
    path = repo.abs(rel)

    def plan():
        raw = path.read_bytes().decode("utf-8")
        lines, nl, at, prev = _place(raw, section)
        prev_line, m = prev if prev else (None, None)
        last_label = m.group("label") if m else ""
        label, extra = _stamp(a, last_label)
        line = f"- [{a.ids}] <{label}>: {text}"
        # a retry: the last entry has these ids and this text and was written in this same minute
        same = bool(m) and m.group("ids") == a.ids and prev_line.split(">: ", 1)[-1] == text and last_label[:16] == label[:16] and not a.at
        blank = prev is None and at > 0 and bool(lines[at - 1].strip())     # first entry of an empty section: a blank line before the list
        return lines, nl, at, line, extra, same, blank

    if a.dry_run:
        lines, nl, at, line, extra, same, blank = plan()
        for n in notes + extra:
            warn(n)
        msg = "unchanged: the last entry already says this" if same else f"would add after line {at} of {rel}: {line}"
        emit(a, {"file": rel, "line": line, "applied": False, "unchanged": same, "notes": notes + extra}, msg)
        return 0
    with locked(repo):
        lines, nl, at, line, extra, same, blank = plan()      # read again under the lock, not before it
        if not same:
            lines[at:at] = ["", line] if blank else [line]
            atomic_write(path, nl.join(lines))
    for n in notes + extra:
        warn(n)
    m = WORKLOG.match(line)
    if not (m and STAMP_RE.fullmatch(m.group("label"))):      # the line we write must be one the checks read back
        raise WsError(f"internal: wrote a line that is not a work-log entry: {line}", 1)
    emit(a, {"file": rel, "line": line, "applied": not same, "unchanged": same, "notes": notes + extra},
         "unchanged: the last entry already says this" if same else f"logged: {line}")
    return 0
