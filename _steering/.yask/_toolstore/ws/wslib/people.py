"""People registry: folders in _workboard/people/ are membership; config.yaml holds status.

A folder is the source of who belongs. The `people:` map only says whether each member is
active or disabled, so no name is rewritten and no person is moved or deleted here.
"""
import re

from .util import atomic_write, emit, locked, table

FOLDER = "_workboard/people"
PEOPLE_RE = re.compile(r"(?m)^people:[^\n]*(?:\n[ \t]+[^\n]*)*")


def _slug(value):
    return re.sub(r"[^a-z0-9]+", "-", str(value).lower()).strip("-")


def _names(value):
    if not isinstance(value, (list, tuple)):
        return []
    return sorted({n for n in (_slug(x) for x in value) if n})


def folder_names(repo):
    """Direct, real person folders; the starter template is not a person."""
    d = repo.root / FOLDER
    if not d.is_dir():
        return []
    return sorted(p.name for p in d.iterdir() if p.is_dir() and not p.name.startswith(("_", ".")))


def status(repo):
    """(active, disabled) from the config, tolerant of the older list form."""
    raw = repo.config.get("people")
    if isinstance(raw, dict):
        return _names(raw.get("active")), _names(raw.get("disabled"))
    if isinstance(raw, (list, tuple)):
        return _names(raw), []
    return [], []


def plan(repo):
    """What `ws people sync` would write: folder presence decides membership, config decides status."""
    active, disabled = status(repo)
    folders = folder_names(repo)
    disabled_here = sorted(set(disabled) & set(folders))
    return {
        "folders": folders,
        "active": sorted(set(folders) - set(disabled_here)),
        "disabled": disabled_here,
        "stale": sorted((set(active) | set(disabled)) - set(folders)),
        "both": sorted(set(active) & set(disabled)),
        "legacy": isinstance(repo.config.get("people"), (list, tuple)),
    }


def registry(repo):
    p = plan(repo)
    return {**p, "members": {n: ("disabled" if n in p["disabled"] else "active") for n in p["folders"]}}


def validate_config(repo):
    """Config findings for `ws check`; a legacy list is read but not rewritten."""
    raw = repo.config.get("people")
    out = []
    if raw is None:
        return out
    src = repo.config_source("people") or ("_steering/.ws/config.yaml", None)
    path, line = src
    def add(sev, msg, code="people-shape"):
        out.append((sev, code, path, line, msg))
    if isinstance(raw, (list, tuple)):
        if raw:
            add("warn", "people: is a list; use one map with active: and disabled: lists (the old list is read as active)")
        return out
    if not isinstance(raw, dict):
        add("warn", "people: must be a map with active: and disabled: lists")
        return out
    for key in raw:
        if key not in ("active", "disabled"):
            add("warn", f"people: key {key!r} is not used; write active: or disabled:")
    for key in ("active", "disabled"):
        if key in raw and not isinstance(raw[key], (list, tuple)):
            add("warn", f"people.{key} must be a list of names")
    p = plan(repo)
    if p["both"]:
        add("warn", f"people: {', '.join(p['both'])} is in both lists; disabled wins", "people-status")
    if p["stale"]:
        add("info", f"people: has no folder for {', '.join(p['stale'])}; create the folder or run ws people remove <name> --apply --yes-remove", "people-drift")
    listed = set(_names(raw.get("active"))) | set(_names(raw.get("disabled")))
    folder_only = sorted(set(p["folders"]) - listed)
    if folder_only:
        add("info", f"_workboard/people/ has no people: entry for {', '.join(folder_only)}; run ws people sync --apply", "people-drift")
    return out


def name_problem(repo, name, where):
    """(code, message) for an unknown or disabled name in for=, decider or approved_by."""
    who = _slug(str(name).lstrip("@"))
    if not who:
        return None
    p = plan(repo)
    if who in p["disabled"]:
        return ("person-disabled", f"{where} {name} is disabled in people:; enable it with ws people enable {who} --apply or use another name")
    if who in p["folders"]:
        return None
    return ("person-unknown", f"{where} {name} is not registered: create {FOLDER}/{who}/ and run ws people sync --apply, or correct the name")


def _line(active, disabled):
    return "people: {active: [%s], disabled: [%s]}   # folder names are the registry; status lives here" % (
        ", ".join(active), ", ".join(disabled))


def _write(repo, active, disabled):
    f = repo.ws / "config.yaml"
    text = f.read_text(encoding="utf-8") if f.exists() else ""
    new, n = PEOPLE_RE.subn(_line(active, disabled), text, count=1)
    if not n:
        new = (text.rstrip("\n") + "\n" if text else "") + _line(active, disabled) + "\n"
    with locked(repo):
        atomic_write(f, new)


def sync(repo, apply=False):
    p = plan(repo)
    if apply:
        _write(repo, p["active"], p["disabled"])
    return p


def cmd_people(repo, a):
    from .repo import WsError
    c = getattr(a, "pcmd", "list")
    p = plan(repo)
    if c == "list":
        rows = [(n, "disabled" if n in p["disabled"] else "active", "" if n in p["folders"] else "(no folder)")
                for n in sorted(set(p["folders"]) | set(p["stale"]))]
        emit(a, p, (table(rows, ["person", "status", "folder"]) if rows else "no people registered")
             + (f"\nconfig only: {', '.join(p['stale'])}" if p["stale"] else ""))
        return 0
    if c == "sync":
        if not a.apply:
            emit(a, p, f"would set people: active=[{', '.join(p['active'])}] disabled=[{', '.join(p['disabled'])}]"
                       + (f"; drop {', '.join(p['stale'])} (no folder)" if p["stale"] else "") + "\n(add --apply)")
            return 0
        sync(repo, apply=True)
        emit(a, plan(repo), f"people: active=[{', '.join(p['active'])}] disabled=[{', '.join(p['disabled'])}]")
        return 0
    if c in ("enable", "disable"):
        who = _slug(a.name)
        if not who:
            raise WsError("give a person name", 2)
        if who not in p["folders"]:
            raise WsError(f"no {FOLDER}/{who}/; create the folder first", 2)
        active, disabled = list(p["active"]), list(p["disabled"])
        if c == "disable":
            active = [n for n in active if n != who]
            disabled = sorted(set(disabled + [who]))
        else:
            disabled = [n for n in disabled if n != who]
            active = sorted(set(active + [who]))
        if not a.apply:
            emit(a, {"active": active, "disabled": disabled},
                 f"would {c} {who}: active=[{', '.join(active)}] disabled=[{', '.join(disabled)}]\n(add --apply)")
            return 0
        _write(repo, active, disabled)
        emit(a, {"active": active, "disabled": disabled}, f"{who} is now {c}d")
        return 0
    who = _slug(a.name)
    if not who:
        raise WsError("give a person name", 2)
    folder = repo.root / FOLDER / who
    if folder.is_dir():
        emit(a, {"name": who, "needs_archive": True},
             f"{FOLDER}/{who}/ still exists. Archive it first:\n"
             f"  ws archive {FOLDER}/{who} --apply --yes-rewrite-history\n"
             f"Then run: ws people remove {who} --apply --yes-remove")
        return 2
    if not (a.apply and a.yes_remove):
        emit(a, {"name": who},
             f"would remove {who} from people: and sync the config\n(add --apply --yes-remove after the folder is gone)")
        return 2
    _write(repo, [n for n in p["active"] if n != who], [n for n in p["disabled"] if n != who])
    emit(a, {"name": who}, f"removed {who} from people:; the folder was left alone")
    return 0
