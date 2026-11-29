"""One configuration from every YAML file in the two `.ws/` layers.

The shipped `_steering/.yask/.ws/*.yaml` is the lower layer and the project's `_steering/.ws/*.yaml` the upper one;
project values win whatever file they sit in. Inside one layer the files are read eagerly into one dict:
`config.yaml` has authority (a key it shares with another file keeps its value, with a warning); the same key
defined differently in two other files is an error when a wrong value would break parsing, indexing, redaction or the
feature set, and a warning otherwise. Maps deep-merge. A list of maps with a declared identity key fuses entry by
entry; any other list is one value and the winning layer or file replaces it whole, so a project can drop a default.
Unknown keys are kept and ignored. Every leaf keeps the file and line it came from."""
import copy
from pathlib import Path

from . import yamlsub

AUTHORITY = "config.yaml"
CRITICAL_ROOTS = {"conventions", "folders", "secrets"}      # a wrong value breaks parsing, indexing or redaction
CRITICAL_PATHS = {("modules", "enabled")}                   # ... or the feature set; everything else (naming, cosmetics) warns
LIST_IDENTITY = {("conventions", "ids", "alternatives"): "pattern"}   # lists of maps that fuse by this key; part of the key's definition


class Config:
    def __init__(self, data, sources, findings, shipped=None):
        self.shipped = shipped or {}  # the lower layer alone, for code that needs what the release ships
        self.data = data
        self.sources = sources        # {key path: (file relative to the workspace, line)}
        self.findings = findings      # [(severity, code, file, line, message)]


def is_critical(path):
    return bool(path) and (path[0] in CRITICAL_ROOTS or tuple(path) in CRITICAL_PATHS)


def _name(path):
    return ".".join(str(x) for x in path)


def _short(v):
    t = repr(v)
    return t if len(t) <= 60 else t[:57] + "..."


def _line_of(lines, path):
    for n in range(len(path), 0, -1):
        if tuple(path[:n]) in lines:
            return lines[tuple(path[:n])]
    return None


def _mark(prov, value, path, lines, rel):
    if isinstance(value, dict) and value:
        for k, v in value.items():
            _mark(prov, v, path + (k,), lines, rel)
    else:
        prov[path] = (rel, _line_of(lines, path))


def _origin(prov, path):
    if path in prov:
        return prov[path]
    return next((v for q, v in prov.items() if q[:len(path)] == path), ("?", None))


def _where(o):
    return f"{o[0]}:{o[1]}" if o[1] else o[0]


def _conflict(path, prov, found, rel, lines, kept_v, dropped_v, origin=None):
    """Same key, two values inside one layer: the first stays, the later is ignored; say where each came from."""
    a, b = origin or _origin(prov, path), (rel, _line_of(lines, path))
    if a[0].rsplit("/", 1)[-1] == AUTHORITY:
        sev, why = "warn", f"{AUTHORITY} has authority and keeps {_short(kept_v)}"
    else:
        sev = "error" if is_critical(path) else "warn"
        why = f"{a[0]} is read first and keeps {_short(kept_v)}"
    found.append((sev, "config-conflict", b[0], b[1],
                  f"{_name(path)} is {_short(dropped_v)} at {_where(b)} but {_short(kept_v)} at {_where(a)}; {why}: remove one of them"))


def _fuse(cur, new, path, prov, found, rel, lines):
    idk = LIST_IDENTITY[path]
    index = {e.get(idk): i for i, e in enumerate(cur) if isinstance(e, dict) and idk in e}
    for e in new:
        if isinstance(e, dict) and idk in e and e[idk] in index:
            old = cur[index[e[idk]]]
            if old != e:
                _conflict(path + (f"{idk}={e[idk]}",), prov, found, rel, lines, old, e, origin=_origin(prov, path))
        elif e not in cur:
            if isinstance(e, dict) and idk in e:
                index[e[idk]] = len(cur)
            cur.append(copy.deepcopy(e))


def _put(dst, prov, src, lines, rel, path, found):
    for k, v in src.items():
        p = path + (k,)
        if k not in dst:
            dst[k] = copy.deepcopy(v)
            _mark(prov, v, p, lines, rel)
        elif isinstance(dst[k], dict) and isinstance(v, dict):
            _put(dst[k], prov, v, lines, rel, p, found)
        elif isinstance(dst[k], list) and isinstance(v, list) and p in LIST_IDENTITY:
            _fuse(dst[k], v, p, prov, found, rel, lines)
        elif dst[k] != v:
            _conflict(p, prov, found, rel, lines, dst[k], v)


def load_layer(root, folder, strict=()):
    """(data, provenance, findings) of every `*.yaml` in `folder`: config.yaml first, then the others by name.
    A file that does not parse is skipped with an error finding, except config.yaml (and any name in `strict`), which raises."""
    data, prov, found = {}, {}, []
    folder = Path(folder)
    files = sorted(folder.glob("*.yaml"), key=lambda f: (f.name != AUTHORITY, f.name)) if folder.is_dir() else []
    for f in files:
        rel = f.relative_to(root).as_posix()
        lines = {}
        try:
            doc = yamlsub.loads(f.read_text(encoding="utf-8"), lines)
        except (ValueError, OSError, UnicodeDecodeError) as e:
            if f.name == AUTHORITY or f.name in strict:
                raise ValueError(f"{rel} does not parse: {e}")
            found.append(("error", "config-parse", rel, None, f"does not parse ({e}); its keys are ignored"))
            continue
        if not isinstance(doc, dict):
            found.append(("error", "config-parse", rel, None, "the top level is not a map; its keys are ignored"))
            continue
        _put(data, prov, doc, lines, rel, (), found)
    return data, prov, found


def _carry(src, dst, path):
    for q, v in src.items():
        if q[:len(path)] == path:
            dst[q] = v


def _overlay(low, high, plow, phigh, path, out_prov):
    """The upper layer over the lower one: maps merge, identity lists fuse (the upper entry wins), anything else is replaced."""
    out = {}
    for k in list(low) + [k for k in high if k not in low]:
        p = path + (k,)
        if k not in high:
            out[k] = copy.deepcopy(low[k])
            _carry(plow, out_prov, p)
        elif k not in low:
            out[k] = copy.deepcopy(high[k])
            _carry(phigh, out_prov, p)
        elif isinstance(low[k], dict) and isinstance(high[k], dict):
            out[k] = _overlay(low[k], high[k], plow, phigh, p, out_prov)
        elif isinstance(low[k], list) and isinstance(high[k], list) and p in LIST_IDENTITY:
            idk = LIST_IDENTITY[p]
            merged = copy.deepcopy(low[k])
            index = {e.get(idk): i for i, e in enumerate(merged) if isinstance(e, dict) and idk in e}
            for e in high[k]:
                if isinstance(e, dict) and idk in e and e[idk] in index:
                    merged[index[e[idk]]] = copy.deepcopy(e)
                elif e not in merged:
                    merged.append(copy.deepcopy(e))
            out[k] = merged
            _carry(phigh, out_prov, p)
        else:
            out[k] = copy.deepcopy(high[k])
            _carry(phigh, out_prov, p)
    return out


def load(root, shipped_dir, project_dir):
    sd, sp, sf = load_layer(root, shipped_dir)
    pd, pp, pf = load_layer(root, project_dir)
    prov = {}
    data = _overlay(sd, pd, sp, pp, (), prov)
    return Config(data, prov, sf + pf, shipped=sd)
