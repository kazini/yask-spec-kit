"""check, review, dupes, insight."""
import hashlib
import json
import re
from collections import defaultdict
from datetime import timedelta
from pathlib import Path

from . import gen, yamlsub
from .index import Index, norm, fold, ID_REF
from .orient import check_playbooks, decisions
from .repo import match, read_fm, slug
from . import people
from .idsyntax import GrammarError, STAMP_RE, declared_ids, WORKLOG, expand_cite, grammar, id_tokens, maybe_item, parse_relations, stamp_problem, valid_status
from .util import atomic_write, emit, now, parse_item, parse_stamp, stamp, table, ATTR

TASK_ST = {"OPEN", "STARTED", "BLOCKED", "INCOMPLETE"}
ITEM_FILES = ("tasks.md", "_workboard/open-items.md")      # the two files whose "- " lines the tools read as items
KINDS = {"raw", "working", "canon", "personal", "generated", "steering"}
ITEM_TYPES = {"question", "decision", "risk", "assumption", "waiting"}
LEVEL = ("xlo", "lo", "mid", "hi", "xhi", "0", "1", "2", "3", "4", "5")   # pri/ext/sev: one scale; numbers are the same scale
LEVEL_RANK = {"xhi": 0, "5": 0, "hi": 1, "4": 1, "mid": 2, "3": 2, "lo": 3, "2": 3, "xlo": 4, "1": 4, "0": 5}
DEC_ST = {"proposed", "accepted", "deferred", "rejected", "withdrawn", "replaced"}
DEC_NAME = re.compile(r"^\d{4}-\d{2}-\d{2}-\d{4}-[0-9a-f]{4}-[a-z0-9-]+$")
LOGLINE = re.compile(r"^- (\d{8}T\d{4}Z) @([\w-]+)(\+agent)? \((\w+)\): (.*?)(?: \{([0-9a-f]{4})\})?$")
ROOTS = ("docs/", "_workboard/", "_steering/", "code/", "_tools/", ".archive/")
NEVER_IGNORED = {"secret-pattern", "secret-tracked"}   # a secret is exempted one match at a time (ws secret allow), never by path


def finding(sev, code, path, msg, line=None):
    return {"severity": sev, "code": code, "path": path, "line": line, "message": msg}


def log_files(repo):
    return sorted(repo.walk((".md",), under="_workboard/people")) if repo.exists("_workboard/people") else []


def last_log_mentions(repo):
    """id -> datetime of the newest log line that mentions it."""
    out = {}
    for f in log_files(repo):
        if "/log/" not in f:
            continue
        for ln in repo.read(f).splitlines():
            m = LOGLINE.match(ln)
            if m:
                for i in ID_REF.findall(m.group(5)):
                    t = parse_stamp(m.group(1))
                    if i not in out or t > out[i]:
                        out[i] = t
    return out


def task_lines(repo, rel):
    out = []
    if repo.exists(rel):
        for n, ln in enumerate(repo.read(rel).split("\n"), 1):
            if ln.startswith("- ") and maybe_item(ln):
                out.append((n, ln))
    return out


def known_ids(repo, defs):
    """Ids the workspace can resolve a cite to: every declaration (archive included), plus any id a log line ever mentioned, since
    a finished item leaves only its log lines behind until the completion records of [t-639a] exist."""
    known = set(defs)
    for f in repo.md_files(include_archive=True):
        if not f.startswith("_steering/"):
            known.update(declared_ids(repo.read(f)))
    for f in log_files(repo):
        if "/log/" in f:
            known.update(ID_REF.findall(repo.read(f)))
    return known


def _full(g, tok, kind):
    """A bare core read in the file of kind `kind` is that kind's id; anything else is left as written."""
    return f"{kind}-{tok}" if kind and g.core_re.fullmatch(tok) and not g.id_re.fullmatch(tok) else tok


def _line_relations(g, attrs, kind):
    """The ids an item line itself lists under requires/required_by/intersects (any configured spelling), for the write-each-once check."""
    out = {"requires": set(), "required_by": set(), "intersects": set()}
    for k, v in attrs.items():
        canon = g.rel_keys.get(k)
        if canon in out and v:
            out[canon].update(id_tokens(v, kind))
    return out


def _touch_problem(p):
    """True for a touching entry that names a symbol or a line range; `path#section` is allowed."""
    path, _, sec = p.partition("#")
    return bool(re.search(r"[()]", path) or re.search(r":\d+(?:-\d+)?$", path) or (sec and re.fullmatch(r"L?\d+(?:-L?\d+)?", sec)))


_STRAY_LABEL = re.compile(r"^<([^<>\s]{1,12})>")


def _label_notes(g, f, it):
    """Notes for label-shaped text that opens an item's free text but is no configured label, so it reads as text: `<WIP>`,
    or the retired `<P>` / `<C>`. Lowercase words such as `<name>` are placeholders, not labels. An `st=` value no tool reads
    is noted too (`tasks.md` gets its own error). Nothing is rewritten."""
    out = []
    m = _STRAY_LABEL.match(it.body or "")
    if m and m.group(1) == m.group(1).upper() and not STAMP_RE.fullmatch(m.group(1)):
        t = m.group(1)
        if t in ("P", "C"):
            out.append(f"{it[1]}: <{t}> is a retired status label and reads as text; write <st=PENDING>, S or D instead")
        else:
            known = ", ".join(sorted(g.started | g.done))
            out.append(f"{it[1]}: <{t}> is not a configured status label, so it reads as text (configured: {known}; or st=..., n/m, n%)")
    st = it[2].get("st")
    if st and f != "tasks.md" and not valid_status(st):
        out.append(f"{it[1]}: st={st} is not a state the tools read (a word state, PENDING, DONE, n/m or n%)")
    return out


def item_syntax_findings(repo, defs):
    """Work-log cites and the `requires=[...]` / `required_by=[...]` / `intersects=[...]` / `touching=<...>` relations under an
    item, with the older `:` spellings still readable. Findings are warnings: a cite that resolves to nothing, a bracket that is
    not a valid id list, a timestamp label that is not UTC date or minute, an id written in both dependency lists or on the item
    line and a sub-line, an item that requires itself, and a touching path with a symbol or a line range. Nothing is rewritten."""
    g = grammar()
    known = known_ids(repo, defs)
    cores = {g.split(i)[1] for i in known}
    F = []

    def resolved(tok):
        return tok in known or (g.core_re.fullmatch(tok) is not None and tok in cores)

    for f in repo.md_files(include_archive=False):
        if f.startswith("_steering/"):
            continue
        cur, fenced = None, False
        for n, ln in enumerate(repo.read(f).split("\n"), 1):
            if ln.lstrip().startswith("```"):
                fenced, cur = not fenced, None
                continue
            if fenced:
                continue
            w = WORKLOG.match(ln)
            if w:
                cur = None
                ids = w.group("ids")
                try:
                    toks = expand_cite(ids)
                except GrammarError as e:
                    F.append(finding("warn", "cite", f, f"work-log bracket [{ids}]: {e}", n))
                    toks = []
                p = stamp_problem(w.group("label"))
                if p:
                    F.append(finding("warn", "cite", f, f"work-log line: {p}", n))
                F += [finding("warn", "cite", f, f"[{ids}] cites {t}, which names no item in the workspace (a typo, or an item that left no trace)", n) for t in toks if not resolved(t)]
                continue
            if ln.startswith("- "):
                it = parse_item(ln)
                if it:
                    kind = it[1][0] if g.id_re.fullmatch(it[1]) else None
                    F += [finding("info", "label-token", f, m_, n) for m_ in _label_notes(g, f, it)]
                    line = _line_relations(g, it[2], kind)
                    cur = {"id": it[1], "attrs": it[2], "kind": kind, "line": line, "requires": set(line["requires"]),
                           "required_by": set(line["required_by"]), "intersects": set(line["intersects"]),
                           "touching": False, "reported": set()}
                else:
                    cur = None
                continue
            if not ln.strip():
                cur = None
                continue
            if cur is None or ln[:1] not in " \t":
                continue
            try:
                parsed = parse_relations(ln)
            except GrammarError as e:
                F.append(finding("warn", "cite", f, f"{cur['id']}: {e}", n))
                continue
            if not parsed:
                continue
            for r in parsed[0]:
                if r.key == "touching" and r.kind == "labels":
                    if cur["touching"] or any(g.rel_keys.get(k) == "touching" for k in cur["attrs"]):
                        F.append(finding("warn", "cite", f, f"{cur['id']}: touching is written twice (item line and relation line, or two relation lines): keep one", n))
                    cur["touching"] = True
                    F += [finding("warn", "cite", f, f"{cur['id']}: touching names paths, folders or path#section only, so `{p}` (a symbol or line range) is not allowed", n)
                          for p in r.values if _touch_problem(p)]
                    continue
                if r.kind != "ids":
                    continue                       # content labels under requires=/intersects= are not ids, so nothing to resolve
                vals = [_full(g, t, cur["kind"]) for t in r.values]
                F += [finding("warn", "cite", f, f"{cur['id']}: {r.spelled}= cites {t}, which names no item in the workspace", n) for t in vals if not resolved(t)]
                if cur["id"] in vals:
                    F.append(finding("warn", "cite", f, f"{cur['id']} lists itself in {r.spelled}=", n))
                if r.key not in ("requires", "required_by", "intersects"):
                    continue
                again = set(vals) & cur["line"][r.key]
                if again:
                    F.append(finding("warn", "cite", f, f"{cur['id']}: {', '.join(sorted(again))} is in the {r.key}= attribute on the item line and in a relation line: write each dependency once", n))
                cur[r.key].update(vals)
                both = (cur["requires"] & cur["intersects"]) - cur["reported"]
                if both:
                    cur["reported"] |= both
                    F.append(finding("warn", "cite", f, f"{cur['id']}: {', '.join(sorted(both))} is in both requires= and intersects=; intersects= already implies requires=", n))
    return F


def resolves(repo, ref, wherepaths):
    ref = re.split(r"[#:]", ref)[0].rstrip("/.,)")
    if not ref or repo.exists(ref):
        return True
    if ref.startswith("_steering/.ws/"):  # optional or generated: cache, reports, backups, update notes
        return True
    return any(ref == w or ref.startswith(w + "/") or w.startswith(ref + "/") for w in wherepaths if w)


def check_ignores(repo):
    """{finding code: [path patterns]} from `.ws/check.yaml`. The code `*` stands for every code; a pattern is a file,
    a folder or a glob (the same forms `override:` takes). Anything that is not a map of codes to paths is left out."""
    try:
        cfg = yamlsub.loads((repo.ws / "check.yaml").read_text(encoding="utf-8"))
    except Exception:
        cfg = {}                           # a broken exceptions file ignores nothing; it never crashes the check
    ign = cfg.get("ignore") if isinstance(cfg, dict) else None
    out = {}
    for code, pats in (ign.items() if isinstance(ign, dict) else []):
        out[str(code)] = [str(x) for x in ([pats] if isinstance(pats, str) else pats if isinstance(pats, list) else [])]
    return out


def split_ignored(repo, F):
    """(kept, ignored): a finding is set aside when its code, or `*`, lists a pattern matching its path. Secret findings never are."""
    rules = check_ignores(repo)
    if not rules:
        return F, []
    kept, ignored = [], []
    for x in F:
        pats = rules.get(x["code"], []) + rules.get("*", [])
        (ignored if x["code"] not in NEVER_IGNORED and any(match(x["path"], p) for p in pats) else kept).append(x)
    return kept, ignored


def run_checks(repo, ix=None):
    """Every finding that counts: all of them, minus the exceptions the project keeps in check.yaml."""
    return split_ignored(repo, all_findings(repo, ix))[0]


def all_findings(repo, ix=None):
    """One read cache per scan; nothing is cached across writes."""
    repo._read_cache = {}
    try:
        return _findings(repo, ix or Index(repo).ensure())
    finally:
        repo._read_cache = None


def _findings(repo, ix):
    F = []
    md = repo.md_files()
    cfg = repo.config
    budget = (cfg.get("budgets") or {})
    hint = "ignore.front-matter in check.yaml"
    # front matter
    for f in md:
        text = repo.read(f)
        fm, body, off = read_fm(text)
        if not text.startswith("---\n"):
            F.append(finding("error", "front-matter", f, f"no front matter (add it, or list the file under {hint})"))
            continue
        if fm.get("_error"):
            F.append(finding("error", "front-matter", f, "front matter does not parse (quote values containing ': ')"))
            continue
        for k in ("kind", "description"):
            if not fm.get(k):
                F.append(finding("error", "front-matter", f, f"missing {k}"))
        if fm.get("kind") and fm["kind"] not in KINDS:
            F.append(finding("error", "front-matter", f, f"unknown kind {fm['kind']!r}: use one of {', '.join(sorted(KINDS))}"))
        for k in ("owner", "author"):
            if k in fm:
                F.append(finding("warn", "front-matter", f, f"{k} field: authorship comes from git and the folder"))
        if f.startswith("_steering/") and "/scaffold/" not in f and "/templates/" not in f and fm.get("kind") != "steering":
            F.append(finding("warn", "front-matter", f, "steering file should be kind: steering"))
    n = len(repo.read("AGENTS.md").splitlines())
    if n > int(budget.get("agents_md_lines", 150)):
        F.append(finding("warn", "size", "AGENTS.md", f"{n} lines over the {budget.get('agents_md_lines', 150)} line budget"))
    if gen.apply(repo)[0]:
        F.append(finding("error", "generated-block", "AGENTS.md", "router or where block is stale: run ws check --fix-generated"))
    # links, anchors
    heads = defaultdict(set)
    for r in ix.db.execute("select path, heading from sections"):
        heads[r["path"]].add(slug(r["heading"]))
    for e in ix.db.execute("select src, dst from edges where type='link'"):
        p, _, anc = e["dst"].partition("#")
        if p and not repo.exists(p):
            F.append(finding("error", "broken-link", norm(e["src"]), f"link target not found: {e['dst']}"))
        elif anc and p in heads and slug(anc) not in heads[p]:
            F.append(finding("error", "broken-anchor", norm(e["src"]), f"no heading for anchor: {e['dst']}"))
    wherepaths = [w["path"].split("<")[0].rstrip("/") for w in repo.where_entries(all_modules=True)]
    code = repo.code_files()
    for f in md:
        if f.startswith("_steering/"):
            continue
        text = repo.read(f)
        fm = repo.fm(f)
        for m in re.finditer(r"(?:src=|derived_from:\s*)([\w./-]+?)(?:#L(\d+))?(?=[\s}\]]|$)", text):
            p, ln = m.group(1), m.group(2)
            if not repo.exists(p):
                F.append(finding("error", "citation", f, f"cited file not found: {p}"))
            elif ln and p.endswith(".md") and int(ln) > len(repo.read(p).splitlines()):
                F.append(finding("error", "citation", f, f"cited line beyond end of file: {p}#L{ln}"))
        cov = fm.get("covers")
        for g in ([cov] if isinstance(cov, str) else cov or []):
            if not repo.globs([g], code):
                F.append(finding("error", "covers", f, f"covers matches no file: {g}"))
        for tok in re.findall(r"`([^`\n]+)`", text):
            if tok.startswith(ROOTS) and not re.search(r"[\s<>*|={}$()\[\]]", tok) and not resolves(repo, tok, wherepaths):
                F.append(finding("warn", "unresolved-path", f, f"path does not resolve: {tok}"))
        if f.startswith("docs/") and len(text.encode()) > int(budget.get("whole_read_kb", 25)) * 1024:
            F.append(finding("info", "size", f, f"{len(text.encode()) // 1024} KB: read by section; split if it mixes topics"))
    # decisions
    ds = decisions(repo)
    names = {d["id"] for d in ds}
    for d in ds:
        if not DEC_NAME.match(d["id"]):
            F.append(finding("warn", "decision", d["path"], "file name should be <YYYY-MM-DD-HHMM>-<4 hex>-<slug>"))
        if d["status"] not in DEC_ST:
            F.append(finding("error", "decision", d["path"], f"status must be one of {sorted(DEC_ST)}"))
        if d["status"] == "accepted" and not d["decider"]:
            F.append(finding("error", "decision", d["path"], "accepted decision needs a decider"))
        if d["status"] == "accepted" and d["decider"]:
            problem = people.name_problem(repo, d["decider"], "decider")
            if problem:
                F.append(finding("warn", problem[0], d["path"], problem[1]))
        if d["supersedes"] and str(d["supersedes"]) not in names:
            F.append(finding("error", "decision", d["path"], f"supersedes unknown decision: {d['supersedes']}"))
        if d["governing"] and d["status"] != "accepted":
            F.append(finding("warn", "decision", d["path"], "governing decision is not accepted"))
    # ids and labels
    g = grammar()
    defs = defaultdict(list)
    for f in repo.md_files(include_archive=False):
        if f.startswith("_steering/"):
            continue
        want = "t" if f == "tasks.md" else "o"
        fenced = False
        for n_, ln in enumerate(repo.read(f).split("\n"), 1):
            if ln.lstrip().startswith("```"):
                fenced = not fenced
            code = ln.startswith("    ")
            here = set()
            if not code and not fenced and not WORKLOG.match(ln):      # a leading id declares; a work-log line only cites
                lm = g.lead_id.match(ln)
                if lm:
                    here.add(lm.group(1))
            if "{#" in ln:
                m = g.label.search(ln)
                if m and not code:
                    here.add(m.group(1))
            for iid in here:
                defs[iid].append((f, n_))
            if ln.startswith("- ") and "{#" in ln and not ATTR.search(ln):
                mt = re.search(r"\{#([^\s}]*)", ln)
                tok = mt.group(1) if mt else ""
                if g.id_re.fullmatch(tok):
                    msg = "attribute block is malformed (trailing {#id key=value}, no spaces in values)"
                else:      # a hand-picked id the grammar does not accept: the tools cannot see the item
                    msg = f"id {tok} is not one lowercase letter, a dash and 4 hex, so the tools cannot see this item: mint one with ws id (ws task add writes the whole line)"
                F.append(finding("warn", "label-syntax", f, msg, n_))
                continue
            if ln.startswith("- [") and not code and not fenced and not parse_item(ln, want if f in ITEM_FILES else None) and not WORKLOG.match(ln):
                inner = ln[3:].split("]", 1)[0]
                first = inner.split()[0] if inner.split() else ""
                head = first.split("/")[0]
                if re.fullmatch(g.minted_src, head):
                    if "/" in first:
                        F.append(finding("warn", "label-syntax", f, "an item declaration keeps one id: a bracket with several ids is a work-log cite and needs <timestamp>: right after it", n_))
                    else:
                        F.append(finding("warn", "label-syntax", f, "nothing but the id goes in [id]; write labels and attributes after the bracket (older [id key=value] lines stay readable)", n_))
                continue
            it = parse_item(ln, want) if f in ITEM_FILES and ln.startswith("- ") and maybe_item(ln) else None
            if it and it[1][0] != want:
                F.append(finding("warn", "label-syntax", f, f"id {it[1]} starts with '{it[1][0]}', but items in this file use {want}- ids: the tools skip it", n_))
            elif f in ITEM_FILES and re.match(r"^\s{0,3}(?:[*+>]|\d+[.)])\s", ln) and (ATTR.search(ln) or re.match(r"^\s{0,3}(?:[*+>]|\d+[.)])\s+\[" + g.id_src + r"(?:\s+[\w-]+=[^\s\]]+)*\]", ln)):
                F.append(finding("warn", "label-syntax", f, f"item starts with '{ln.lstrip().split(' ', 1)[0]}', not '- ': the tools only read '- ' lines, so this item is invisible to ws start and ws task", n_))
    for rel, head, kind, how in (("tasks.md", "## Tasks", "t", "ws task add, or start the line with [t-xxxx]; add <st=...> or for=@name only when needed"),
                                 ("_workboard/open-items.md", "## Open", "o", "ws id o, or start the line with [o-xxxx] type=question; add for=@name only for a specific addressee")):
        under = False
        for n_, ln in enumerate(repo.read(rel).split("\n"), 1) if repo.exists(rel) else []:
            if ln.startswith("## "):
                under = ln.strip() == head
            elif under and ln.startswith("- ") and "{#" not in ln and ln[2:].strip() and not parse_item(ln, kind) and not WORKLOG.match(ln):
                F.append(finding("info", "unlabelled-item", rel, f"line has no id label, so the tools do not track it (it is left as written; to track it: {how})", n_))
    for i, where in defs.items():
        if len(where) > 1 and not (i.endswith("-0000")):
            F.append(finding("error", "duplicate-id", where[0][0], f"id {i} defined {len(where)} times"))
    F += item_syntax_findings(repo, defs)
    lids = defaultdict(list)
    for f in log_files(repo):
        if "/log/" in f:
            for n_, ln in enumerate(repo.read(f).split("\n"), 1):
                m = LOGLINE.match(ln)
                if m and m.group(6):
                    lids[m.group(6)].append((f, n_))
    for i, w in lids.items():
        if len(w) > 1:
            F.append(finding("warn", "duplicate-log-id", w[0][0], f"log id {i} appears {len(w)} times (one line edited on two sides of a merge): keep the one you want, delete the other", w[0][1]))
    stale_h = float((cfg.get("tasks") or {}).get("stale_started_hours", 24))
    mentions = last_log_mentions(repo)
    for n_, ln in task_lines(repo, "tasks.md"):
        it = parse_item(ln, "t")
        if not it:
            continue
        text, iid, at = it
        if not iid.startswith("t-"):
            continue
        st = at.get("st", "OPEN")
        if at.get("for"):
            problem = people.name_problem(repo, at["for"], f"{iid} for=")
            if problem:
                F.append(finding("warn", problem[0], "tasks.md", problem[1], n_))
        if not valid_status(st):
            F.append(finding("error", "task", "tasks.md", f"{iid}: st must be a command state, PENDING, DONE or n/m / n%", n_))
        if st == "BLOCKED" and not at.get("reason"):
            F.append(finding("error", "task", "tasks.md", f"{iid}: BLOCKED needs reason=", n_))
        r = at.get("reason", "")
        if r.startswith("o-") and r not in defs:
            F.append(finding("warn", "task", "tasks.md", f"{iid}: reason {r} is not an open item", n_))
        if st == "STARTED" and iid != "t-0000":
            t = mentions.get(iid)
            if t is None or now() - t > timedelta(hours=stale_h):
                F.append(finding("warn", "stale-started", "tasks.md", f"{iid} is STARTED with no log line for {int(stale_h)}h: continue it or mark it INCOMPLETE", n_))
    for n_, ln in task_lines(repo, "_workboard/open-items.md"):
        it = parse_item(ln, "o")
        if it and it[1].startswith("o-") and it[2].get("type") not in ITEM_TYPES:
            F.append(finding("error", "open-item", "_workboard/open-items.md", f"{it[1]}: type must be one of {sorted(ITEM_TYPES)}", n_))
        if it and it[2].get("for"):
            problem = people.name_problem(repo, it[2]["for"], f"{it[1]} for=")
            if problem:
                F.append(finding("warn", problem[0], "_workboard/open-items.md", problem[1], n_))
    # logs
    for f in log_files(repo):
        if "/log/" in f:
            if not re.search(r"/log/\d{4}-\d{2}-\d{2}\.md$", f) and not f.endswith("YYYY-MM-DD.md"):
                F.append(finding("warn", "log", f, "log files are named YYYY-MM-DD.md"))
            for n_, ln in enumerate(repo.read(f).split("\n"), 1):
                if ln.startswith("- ") and not LOGLINE.match(ln):
                    F.append(finding("warn", "log", f, "line does not match the log format", n_))
    # playbooks
    for p, s, m in check_playbooks(repo)[1]:
        F.append(finding(s, "playbook", p, m))
    F += module_checks(repo)
    F += [finding(sev, code, path, msg, line) for sev, code, path, line, msg in repo.config_findings]
    from . import folders, hygiene, secrets, steering
    F += hygiene.findings(repo, md) + folders.folder_findings(repo) + steering.steering_findings(repo) + secrets.tracked_findings(repo)
    # secrets
    F += scan_secrets(repo, [f for f in md if not f.startswith("_steering/")])
    return F


def redaction_patterns(repo):
    p = repo.ws / "redaction.yaml"
    pats = (yamlsub.loads(p.read_text(encoding="utf-8")).get("patterns") or []) if p.exists() else []
    out = []
    for x in pats:
        try:
            out.append((x["name"], re.compile(x["regex"]), x.get("action", "flag")))
        except re.error:
            pass
    return out


def secret_allow(repo):
    from . import secrets
    return secrets.allow_set(repo)


def secret_hits(repo, text):
    """(line, pattern, fingerprint) for every secret still in the text. Placeholders are not secrets; a match is exempt only by
    `ws:allow` on its line or its fingerprint under `allow:` in redaction.yaml (ws secret allow). The same routine moves them."""
    from . import secrets
    return [(f["line"], f["name"], secrets.fingerprint(f["value"])) for f in secrets.find(repo, text, include_unsure=True)]


def scan_secrets(repo, files):
    return [finding("error", "secret-pattern", f, f"{name}: is it a secret? ws secret move {f}:{n_} (yes) or ws secret allow {f}:{n_} (no)", n_)
            for f in files for n_, name, fp in secret_hits(repo, repo.read(f))]


def cmd_check(repo, a):
    if a.fix_generated:
        gen.apply(repo, write=True)
    F, ignored = split_ignored(repo, all_findings(repo))
    order = {"error": 0, "warn": 1, "info": 2}
    F.sort(key=lambda x: (order[x["severity"]], x["path"], x["line"] or 0))
    counts = {s: sum(1 for x in F if x["severity"] == s) for s in order}
    if a.json:
        emit(a, {"counts": counts, "findings": F, "ignored": ignored}, "")
    else:
        for x in F:
            if x["severity"] == "info" and not a.all:
                continue
            loc = f"{x['path']}:{x['line']}" if x["line"] else x["path"]
            print(f"{x['severity']:5} {x['code']:14} {loc}  {x['message']}")
        print(f"\n{counts['error']} error(s), {counts['warn']} warning(s), {counts['info']} note(s)")
        if ignored and a.all:   # an exception must never hide silently: --all names every finding it set aside
            print(f"\n{len(ignored)} set aside by `ignore:` in check.yaml:")
            for x in sorted(ignored, key=lambda x: (x["path"], x["code"])):
                print(f"  {x['code']:14} {x['path']}:{x['line']}  {x['message']}" if x["line"] else f"  {x['code']:14} {x['path']}  {x['message']}")
    return 2 if counts["error"] else (1 if counts["warn"] else 0)


# ---- review ---------------------------------------------------------------------
def metrics(repo, ix):
    md = repo.md_files()
    by = defaultdict(int)
    depth = 0
    sizes = []
    for f in md:
        by[f.split("/")[0] if "/" in f else "."] += 1
        depth = max(depth, f.count("/"))
        sizes.append(repo.abs(f).stat().st_size)
    sizes.sort()
    startup = sum(repo.abs(p).stat().st_size for p in ("AGENTS.md", "status_log.md", "tasks.md", "_workboard/open-items.md") if repo.exists(p))
    inbound = defaultdict(int)
    for e in ix.db.execute("select src, dst from edges"):
        if norm(e["src"]) != norm(e["dst"]):
            inbound[norm(e["dst"])] += 1
    docs = [f for f in md if f.startswith("docs/") and not f.endswith("README.md")]
    raw = [f for f in md if f.startswith("_workboard/meetings/") or f.startswith("_workboard/reports/")]
    churn = {}
    if repo.is_git():
        rc, out, _ = repo.git("log", "--since=90 days ago", "--name-only", "--format=")
        cnt = defaultdict(int)
        for ln in out.splitlines():
            if ln.strip():
                cnt[ln.split("/")[0]] += 1
        churn = dict(sorted(cnt.items(), key=lambda x: -x[1])[:5])
    return {"stamp": stamp(), "md_files": len(md), "sections": ix.db.execute("select count(*) from sections").fetchone()[0], "files_by_top_folder": dict(by),
            "max_depth": depth, "median_file_bytes": sizes[len(sizes) // 2] if sizes else 0, "largest_file_bytes": sizes[-1] if sizes else 0,
            "startup_read_bytes": startup, "startup_read_tokens": startup // 4, "orphans": sum(1 for f in docs if not inbound.get(f)),
            "raw_files": len(raw), "docs_files": len(docs), "churn_90d": churn}


def cmd_review(repo, a):
    ix = Index(repo).ensure()
    m = metrics(repo, ix)
    snap = repo.ws / "snapshots" / "review.json"
    old = json.loads(snap.read_text()) if snap.exists() else None
    ratio = float((repo.config.get("thresholds") or {}).get("growth_warn_ratio", 0.25))
    reasons = []
    if old:
        for k in ("md_files", "sections", "startup_read_bytes"):
            if old.get(k) and (m[k] - old[k]) / old[k] > ratio:
                reasons.append(f"{k} grew {(m[k] - old[k]) / old[k]:.0%} since {old['stamp']}")
        if m["orphans"] - old.get("orphans", 0) >= 5:
            reasons.append(f"{m['orphans'] - old['orphans']} more orphan documents")
    if m["largest_file_bytes"] > int((repo.config.get("budgets") or {}).get("whole_read_kb", 25)) * 1024:
        reasons.append("a document passes the whole-read threshold")
    due = bool(reasons)
    if a.apply:
        atomic_write(snap, json.dumps(m, indent=2))
    emit(a, {"metrics": m, "previous": old and old["stamp"], "review_due": due, "reasons": reasons},
         "\n".join(f"{k}: {v}" for k, v in m.items()) + f"\n\nreview due: {'yes' if due else 'no'}" + ("".join(f"\n  - {r}" for r in reasons)) + ("" if old else "\n(no previous snapshot; run with --apply to record one)"))
    return 1 if due else 0


# ---- dupes ----------------------------------------------------------------------
def cmd_dupes(repo, a):
    ix = Index(repo).ensure()
    paras = []
    for r in ix.db.execute("select s.sid, s.path, f.body from sections s join sfts f on f.rowid = s.id"):
        if r["path"].startswith("_steering/") and not a.steering:
            continue
        for p in re.split(r"\n\s*\n", r["body"]):
            w = re.findall(r"\w+", fold(p))
            if len(w) >= 20 and not p.lstrip().startswith(("|", "```")):
                paras.append((r["sid"], r["path"], p.strip()[:80].replace("\n", " "), w))
    inv = defaultdict(set)
    sh = []
    for i, (_, _, _, w) in enumerate(paras):
        s = {" ".join(w[j:j + 5]) for j in range(len(w) - 4)}
        sh.append(s)
        for x in s:
            inv[x].add(i)
    pairs = defaultdict(int)
    for ids in inv.values():
        if 1 < len(ids) < 8:
            l = sorted(ids)
            for x in range(len(l)):
                for y in range(x + 1, len(l)):
                    pairs[(l[x], l[y])] += 1
    out = []
    for (i, j), c in pairs.items():
        if c < 3 or paras[i][0] == paras[j][0]:
            continue
        jac = len(sh[i] & sh[j]) / len(sh[i] | sh[j])
        if jac >= a.threshold:
            out.append({"a": paras[i][0], "b": paras[j][0], "similarity": round(jac, 2), "text": paras[i][2]})
    out.sort(key=lambda x: -x["similarity"])
    heads = defaultdict(set)
    generic = {"open", "rules", "steps", "findings", "limits", "notes", "tasks", "context", "design", "requirements", "setup", "prompt", "ids", "contract"}
    for r in ix.db.execute("select path, heading, level from sections where level >= 2"):
        if fold(r["heading"]) not in generic:
            heads[fold(r["heading"])].add(r["path"])
    rep = [{"heading": h, "files": sorted(p)} for h, p in heads.items() if len(p) >= 3]
    emit(a, {"paragraphs": out[:30], "repeated_headings": rep[:20]},
         "\n".join(f"{x['similarity']:.2f}  {x['a']}\n      ~ {x['b']}" for x in out[:30]) + ("\n\nrepeated headings:\n" + "\n".join(f"  {r['heading']}: {len(r['files'])} files" for r in rep[:20]) if rep else "") or "no near-duplicates")
    return 1 if out else 0


# ---- insight --------------------------------------------------------------------
def cmd_insight(repo, a):
    ix = Index(repo).ensure()
    F = []
    stale_days = int((repo.config.get("thresholds") or {}).get("open_item_stale_days", 30))
    t0 = now()
    for n_, ln in task_lines(repo, "_workboard/open-items.md"):
        it = parse_item(ln, "o")
        if not it or it[1] == "o-0000":
            continue
        rc, out, _ = repo.git("log", "--format=%cI", "--reverse", f"-S{it[1]}", "--", "_workboard/open-items.md")
        first = out.strip().splitlines()[0] if rc == 0 and out.strip() else ""
        if first:
            from datetime import datetime
            age = (t0 - datetime.fromisoformat(first)).days
            if age > stale_days:
                F.append(("stale open item", f"{it[1]} ({it[2].get('type', '?')}, {age} days): {it[0][:80]}"))
    for d in decisions(repo):
        if d["status"] == "accepted":
            ins = [e for e in ix.edges_of(d["path"])[1] if not norm(e["src"]).endswith("README.md")]
            if not ins:
                F.append(("decision with no follow-up", f"{d['id']}: nothing links to it (no task, document or lesson)"))
    for f in repo.md_files():
        rb = repo.fm(f).get("review_by")
        if rb and str(rb)[:10] < t0.strftime("%Y-%m-%d"):
            F.append(("past review_by", f"{f} (review_by {str(rb)[:10]})"))
    for x in run_checks(repo, ix):
        if x["code"] == "stale-started":
            F.append(("stale STARTED task", x["message"]))
    body = "\n".join(f"- **{k}:** {v}" for k, v in F) or "- nothing found"
    report = f"---\nkind: generated\ndescription: \"Insight report {stamp()}: deterministic findings with sources.\"\n---\n# Insight {stamp()}\n\n{body}\n"
    atomic_write(repo.ws / "reports" / f"insight-{stamp()}.md", report)
    emit(a, [{"finding": k, "detail": v} for k, v in F], "\n".join(f"{k}: {v}" for k, v in F) or "nothing found")
    return 1 if F else 0


# ---- module checks --------------------------------------------------------------
REQ_H = re.compile(r"^###\s+([A-Z][A-Z0-9]*)-(\d+)\b")
PREF = r"[A-Z][A-Z0-9]*-\d+(?:\.\d+)?"
PREF_RE = re.compile(PREF)
LEAD_ATTRS = r"(?:\s+[\w-]+=[^\s\]]+)*"


def minted():
    """The configured minted id shape (`[a-z]-[0-9a-f]{4}` by default): what a requirement, criterion or axiom carries in these checks."""
    return grammar().minted_src


def id_re():
    return re.compile(rf"(?:{minted()})|(?:{PREF})")


# An id is explicit and never a list position. Two spellings, both named in conventions.md: minted (`ws id c`, written leading as
# [c-1a2b], or as the older trailing {#c-1a2b} label; never sequential so two branches cannot collide) and component-prefixed (SY-1,
# SY-1.2). The checker treats an id as an opaque token and resolves it by exact match against every component's ids; a bare 4-hex
# core resolves when a declared id has that core, and a written kind prefix must match the declared id.
def axiom_re():
    """An axiom line: `[a-1a2b] invariant: ...`, `A1 invariant: ...`, or `invariant: ... {#a-1a2b}`; an axiom needs one of the three ids."""
    return re.compile(r"^\s*(?:[-*]\s+)?(?:(?:\[(?P<lid>" + minted() + r")" + LEAD_ATTRS + r"\]|(?P<aid>A\d+))\s+)?(?P<kind>invariant|principle)\b(?P<rest>.*)$")


def minted_head(ln):
    """The minted id a `###` requirement heading carries, leading (`### [q-1a2b] Title`) or trailing (`### Title {#q-1a2b}`), else None."""
    m = re.match(r"^###\s+\[(" + minted() + r")" + LEAD_ATTRS + r"\]", ln) or re.match(r"^###\s+.*\{#(" + minted() + r")(?:\s+[\w-]+=[^\s}]+)*\}\s*$", ln)
    return m.group(1) if m else None


def cite_tokens(tok):
    """A cite bracket entry as full tokens: `c-1a2b/3d4e` expands (first token's prefix inherited), anything else stays one token."""
    if "/" in tok:
        try:
            return expand_cite(tok)
        except GrammarError:
            pass
    return [tok]


LIST_ITEM = re.compile(r"^(\s*)([-*]|\d+\.)\s+(.*)$")
CRIT_PID = re.compile(r"`?([A-Z][A-Z0-9]*-\d+\.\d+)`?(?=[\s:,;\u2014\u2013]|$)")                  # a prefixed criterion id opening the item text
ID_LIKE = re.compile(r"[A-Za-z][A-Za-z0-9]*-[\w.]*\d[\w.]*|\d+(?:\.\w*)+")                         # looks like an id but may be malformed


def table_id():
    """Ids inside a decision-table cell: minted, prefixed, an axiom A1, or a bare number (which is reported, never accepted)."""
    return re.compile(rf"(?<![\w.-])(?:{minted()}|{PREF}|A\d+|\d+(?:\.\d+)?)(?![\w-]|\.\d)")


def component_docs(repo):
    return [f for f in (repo.walk((".md",), under="docs/architecture") if repo.exists("docs/architecture") else []) if not f.endswith("README.md")]


TERM = re.compile(r"^\s*([a-z_]\w*)(?:\([^)]*\))?\s*:=\s*(.+?)\s*$")
CHECK_REF = re.compile(r"→\s*([A-Za-z_]\w*)")
OBSERVABLE = re.compile(r"[<>=!]=?|\(|\w\.\w|\b(?:and|or|not|for all|exists)\b|\d")


def req_key(ln, in_req):
    """The id of the requirement a ### heading introduces (SY-1, or a minted [q-1a2b] / {#q-1a2b} id inside ## Requirements), else None."""
    m = REQ_H.match(ln)
    if m:
        return f"{m.group(1)}-{m.group(2)}"
    return minted_head(ln) if in_req else None


def criteria_blocks(body, off):
    """[(requirement key, id or None, line, text)] for the list items under each requirement heading that are criteria: an item with an
    explicit id (a prefixed `SY-1.1` opening its text, a leading minted `[c-1a2b]`, or a trailing {#c-1a2b} label on any of its lines), or a numbered item, which has
    none (id None: a list position is not an id). An item runs over the more indented lines that follow it. Bullets without an id are
    notes, not criteria."""
    items, in_req, key, cur = [], False, None, None
    for n, ln in enumerate(body.split("\n"), 1 + off):
        if ln.startswith("## "):
            in_req, key, cur = ln.strip() == "## Requirements", None, None
            continue
        k = req_key(ln, in_req)
        if k:
            key, cur = k, None
            continue
        if ln.startswith("###"):
            key, cur = None, None
            continue
        m = LIST_ITEM.match(ln)
        if m and key and in_req and not (cur and len(m.group(1)) > cur["indent"]):
            cur = {"key": key, "line": n, "indent": len(m.group(1)), "numbered": m.group(2)[0].isdigit(), "text": ln}
            items.append(cur)
        elif cur and ln.strip() and ln[:1] in " \t":
            cur["text"] += "\n" + ln
        else:
            cur = None
    out = []
    for it in items:
        lines = it["text"].split("\n")
        first = LIST_ITEM.match(lines[0]).group(3)
        e = CRIT_PID.match(first)
        lead = re.match(r"\[(" + minted() + r")" + LEAD_ATTRS + r"\]", first)
        a = next((x for x in map(ATTR.search, lines) if x), None)
        cid = e.group(1) if e else (lead.group(1) if lead else (a.group(1) if a else None))
        if cid or it["numbered"]:
            out.append((it["key"], cid, it["line"], it["text"]))
    return out


def term_findings(repo, terms, texts):
    """terms: {name: (file, line, rhs)}; texts: every component document, to see where a term is used."""
    F = []
    for name, (f, n, rhs) in terms.items():
        if not OBSERVABLE.search(rhs) and not all(t in terms for t in re.findall(r"[a-z_]\w*", rhs)):
            F.append(finding("warn", "software", f, f"term {name} := {rhs} is not observable: define it by a field, count or duration a test can check (or by other defined terms), not a judgment", n))
        used = any(re.search(rf"\b{re.escape(name)}\b", ln) for t, tn in texts for k, ln in enumerate(t.split("\n"), 1) if not (TERM.match(ln) and TERM.match(ln).group(1) == name))
        if not used:
            F.append(finding("warn", "software", f, f"term {name} is defined and no requirement, axiom or design uses it", n))
    return F


def trace_problem(tok, axioms, glob):
    """None when tok names an id that exists. Otherwise ("unresolved", why), or ("malformed", None) for a token that looks like an id and
    fits no spelling. axioms is this component's own A1.. ids; glob["ids"] holds every component's requirement, criterion and minted
    axiom ids, so a cite can name another component whatever the file order. A number is never an id."""
    if tok in glob["ids"] or (grammar().core_re.fullmatch(tok) and tok in glob.get("cores", ())):
        return None
    if re.fullmatch(r"A\d+", tok):
        return None if tok in axioms else ("unresolved", "names no axiom")
    if id_re().fullmatch(tok):
        return ("unresolved", "names no requirement, criterion or axiom")
    if re.fullmatch(r"\d+(?:\.\d+)?", tok):
        return ("unresolved", "is a number, and a list position is not an id: cite the id of the requirement, criterion or axiom")
    return ("malformed", None) if ID_LIKE.fullmatch(tok) else None


def table_cells(ln):
    return [c.strip() for c in ln.strip().strip("|").split("|")]


def decision_table_findings(f, body, off, binding, axioms, glob):
    """A table with a req column is a decision table: each row cites a requirement or criterion that exists, or says impossible."""
    F, lines, fenced, sev = [], body.split("\n"), False, "error" if binding else "warn"
    i = 0
    while i < len(lines):
        ln = lines[i]
        if ln.lstrip().startswith("```"):
            fenced = not fenced
        head = table_cells(ln) if not fenced and ln.lstrip().startswith("|") else None
        sep = lines[i + 1] if i + 1 < len(lines) else ""
        if head and re.fullmatch(r"\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*", sep) and "req" in [h.lower() for h in head]:
            col = [h.lower() for h in head].index("req")
            i += 2
            while i < len(lines) and lines[i].lstrip().startswith("|"):
                cells = table_cells(lines[i])
                cell, n = (cells[col] if col < len(cells) else ""), i + 1 + off
                if not cell.lower().startswith("impossible"):
                    toks = [t for c in table_id().findall(cell) for t in cite_tokens(c)]
                    if not toks:
                        F.append(finding(sev, "software", f, "decision table row has no requirement and is not marked impossible: cite a criterion id or say impossible", n))
                    for tok in toks:
                        p = trace_problem(tok, axioms, glob)
                        if p:
                            F.append(finding(sev, "software", f, f"decision table row cites {tok}, which {p[1]}", n))
                i += 1
            continue
        i += 1
    return F


def software_checks(repo):
    F = []
    unapproved, terms, texts, named, docs = {}, {}, [], [], []
    glob = {"ids": set()}
    for f in component_docs(repo):
        text = repo.read(f)
        fm, body, off = read_fm(text)
        texts.append((body, off))
        binding = fm.get("status") == "approved" and bool(fm.get("approved_by"))
        if fm.get("approved_by"):
            problem = people.name_problem(repo, fm["approved_by"], f"{f} approved_by")
            if problem:
                where = next((n for n, ln in enumerate(text.splitlines(), 1) if "approved_by" in ln), 1)
                F.append(finding("warn", problem[0], f, problem[1], where))
        reqs, axioms, crits, in_req = {}, {}, [], False
        for n, ln in enumerate(body.split("\n"), 1 + off):
            if ln.startswith("## "):
                in_req = ln.strip() == "## Requirements"
            key = req_key(ln, in_req)
            if key:
                if key in reqs:
                    F.append(finding("error", "software", f, f"requirement id {key} appears twice", n))
                reqs[key] = n
                glob["ids"].add(key)
                continue
            t = TERM.match(ln) if in_req and not reqs else None
            if t:
                if t.group(1) in terms:
                    F.append(finding("error", "software", f, f"term {t.group(1)} is defined twice (also {terms[t.group(1)][0]}:{terms[t.group(1)][1]}): define it once, in the owning component, and cite it elsewhere", n))
                else:
                    terms[t.group(1)] = (f, n, t.group(2))
            a = axiom_re().match(ln)
            lab = ATTR.search(ln) if a else None
            aid = a and (a.group("aid") or a.group("lid") or (lab.group(1) if lab else None))
            if aid:
                if aid in axioms:
                    F.append(finding("error", "software", f, f"axiom {aid} appears twice", n))
                axioms[aid] = n
                if not a.group("aid"):
                    glob["ids"].add(aid)
                if a.group("kind") == "invariant" and not re.search(r"→\s*\w+", a.group("rest")):
                    F.append(finding("error", "software", f, f"invariant {aid} names no check (→ name)", n))
                named += [(f, n, x, aid) for x in CHECK_REF.findall(a.group("rest"))]
        sev = "error" if binding else "warn"
        for key, cid, n, block in criteria_blocks(body, off):
            if cid is None:
                F.append(finding(sev, "software", f, "numbered criterion has no id: a list position is not an id; give it one (ws id c, or a prefixed id such as SY-1.1) and cite that", n))
                continue
            if PREF_RE.fullmatch(cid) and cid in crits:      # minted ids are checked workspace-wide by duplicate-id
                F.append(finding("error", "software", f, f"criterion id {cid} appears twice", n))
            elif PREF_RE.fullmatch(cid) and PREF_RE.fullmatch(key) and cid.rsplit(".", 1)[0] != key:
                F.append(finding("error", "software", f, f"criterion {cid} sits under requirement {key}: a prefixed criterion id starts with its requirement's id", n))
            crits.append(cid)
            glob["ids"].add(cid)
            refs = CHECK_REF.findall(block)
            if not refs:
                F.append(finding(sev, "software", f, f"criterion {cid} names no check (→ name on its line): say how it is verified", n))
            named += [(f, n, x, cid) for x in refs]
        design, in_design = [], False
        for n, ln in enumerate(body.split("\n"), 1 + off):
            if ln.startswith("## "):
                in_design = ln.startswith("## Design")
            elif in_design:
                design.append((n, ln))
        docs.append((f, axioms, binding, design, body, off))
        if fm.get("status") != "approved" or not fm.get("approved_by"):
            for k in [*reqs, *crits]:
                unapproved[k] = f
    glob["cores"] = {grammar().split(i)[1] for i in glob["ids"]}
    for f, axioms, binding, design, body, off in docs:      # second pass: every component's ids are known, so file order does not matter
        for n, ln in design:
            for br in re.findall(r"\[([^\]\n]+)\]", ln):
                for entry in [x.strip() for x in br.split(",")]:
                    for tok in cite_tokens(entry):
                        p = trace_problem(tok, axioms, glob)
                        if p and p[0] == "unresolved":
                            F.append(finding("error", "software", f, f"trace reference [{tok}] {p[1]}", n))
                        elif p:
                            F.append(finding("warn", "software", f, f"[{tok}] looks like a trace reference but is not a valid id (a minted c-1a2b, a prefixed SY-1.2, or A1): fix it or drop the brackets", n))
        F += decision_table_findings(f, body, off, binding, axioms, glob)
    if unapproved and repo.exists("tasks.md"):
        for n, ln in enumerate(repo.read("tasks.md").split("\n"), 1):
            hit = {}
            for k, f in unapproved.items():      # one finding per component and line: the longest id cited (SY-1.1 also contains SY-1)
                if re.search(rf"(?<![\w.-]){re.escape(k)}(?![\w-]|\.\d)", ln) and len(k) > len(hit.get(f, "")):
                    hit[f] = k
            for f, k in hit.items():
                F.append(finding("error", "software", "tasks.md", f"task cites {k} but {f} is not approved (status: approved and approved_by)", n))
    if repo.exists("_workboard/stages"):
        for f in repo.walk((".md",), under="_workboard/stages"):
            for n, ln in enumerate(repo.read(f).split("\n"), 1):
                for m in re.finditer(rf"validates\s+\[?({minted()}|{PREF})(?![\w-]|\.\d)", ln):
                    if m.group(1) not in glob["ids"]:
                        F.append(finding("error", "software", f, f"validates {m.group(1)}, which no component defines", n))
    F += term_findings(repo, terms, texts)
    code = repo.code_files()
    if code and named:     # with no code yet there is nothing to resolve a name against
        corpus = "\n".join(repo.read(c) for c in code if (repo.abs(c).stat().st_size < 1_000_000))
        for f, n, name, owner in dict.fromkeys(named):
            if not re.search(rf"\b{re.escape(name)}\b", corpus):
                F.append(finding("warn", "software", f, f"{owner} names the check {name}, which no file in {repo.code_root()} mentions: write the test or correct the name", n))
    return F


def module_checks(repo):
    F, en = [], set(repo.enabled)
    if "software" in en:
        F += software_checks(repo)
    if "lessons" in en and repo.exists("docs/lessons"):
        for f in repo.walk((".md",), under="docs/lessons"):
            if f.endswith("README.md"):
                continue
            for n, ln in enumerate(repo.read(f).split("\n"), 1):
                if ln.startswith("- ") and "{#" in ln and "trigger=" not in ln:
                    F.append(finding("warn", "lesson", f, "lesson has no trigger=", n))
    if "evals" in en and repo.exists("docs/evals"):
        for f in repo.walk((".md",), under="docs/evals"):
            if not f.endswith("README.md") and not all(h in repo.read(f) for h in ("## Prompt", "## Pass criteria")):
                F.append(finding("warn", "eval", f, "case needs ## Prompt and ## Pass criteria"))
    if "code" in en and repo.code_files():
        from .codemap import purpose
        for f in repo.code_files():
            if not purpose(repo.read(f), Path(f).suffix):
                F.append(finding("info", "code-purpose", f, "no purpose line (module docstring or leading comment)"))
    return F
