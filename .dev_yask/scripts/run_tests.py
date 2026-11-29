"""Run tests: a grouped ledger, details only for a category that fails.

  python3 .dev_yask/scripts/run_tests.py                     every category, four subprocesses by default
  python3 .dev_yask/scripts/run_tests.py -j 2                cap concurrent subprocesses
  python3 .dev_yask/scripts/run_tests.py lifecycle           one category
  python3 .dev_yask/scripts/run_tests.py test_layers         one module
  python3 .dev_yask/scripts/run_tests.py TestGeneratedWs     one class
  python3 .dev_yask/scripts/run_tests.py test_ws_is_generated  one test by name (substring is fine)
  python3 .dev_yask/scripts/run_tests.py test_layers TestGeneratedWs -k generated
  python3 .dev_yask/scripts/run_tests.py --list              show categories, modules, classes and tests
  python3 .dev_yask/scripts/run_tests.py --out FILE          per-test ledger (default .dev_yask/test_results.log)

Positional targets may be a category, module, class or test name and can be combined; `-k`
filters the selected units further. Targets are resolved from the test files, not by importing
them. Categories/modules run as separate subprocesses so git, filesystem and global-state tests
stay isolated. The ledger groups by module, then check/class; each leaf is `UTC | STATUS | testname`:
`test_x:` / `  TestXCheck:` / `    2026-11-29T05:33:41Z | OK | specific_test`. Rerunning a test
replaces only that leaf with the new time and status. The eval cases are packed into at
most `-j` subprocesses; each case builds its own temporary workspace, so packs run concurrently.
"""
import ast
import concurrent.futures
from concurrent.futures import as_completed
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEV = HERE.parent
ROOT = DEV.parent
CATEGORIES = {                                   # a category is the part of the kit it protects
    "core": ["test_ws"],                         # the ws tool: parsing, state, capture, git
    "checks": ["test_hygiene"],                  # ws check, folders, naming, log editing, report fixes, squash, hooks
    "steering": ["test_layers"],                 # two layers, override, update and auto-update
    "lifecycle": ["test_auto"],                  # git created, snapshots, sweep, sync, approve, launchers
    "secrets": ["test_secrets"],
    "release": ["test_release"],                 # the release builder and its docs
    "evals": ["test_evals"],                     # the eval cases themselves, one pack per worker
}
DEFAULT_JOBS = 4                                 # subprocess and filesystem bound: more workers help less
TEST_LINE = re.compile(r"^(test\S+) \(([^)]+)\) \.\.\. (ok|FAIL|ERROR|skipped|expected failure|unexpected success)\b")
STAMPED = re.compile(r"^(\d{4}-\d{2}-\d{2}T\S+)\s+(OK|FAIL|ERROR|SKIP|XFAIL|XPASS|NOT RUN)\b")
LEAF_LINE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\S+) \| (?:OK|FAIL|ERROR|SKIP|XFAIL|XPASS|NOT RUN) \| (test\S+)$")


def status_of(word):
    word = word.lower()
    if word.startswith("skip"):
        return "SKIP"
    if word == "expected failure":
        return "XFAIL"
    if word == "unexpected success":
        return "XPASS"
    return word.upper()


def set_result(tree, parts, body):
    node = tree
    for seg in parts[:-1]:
        child = node.get(seg)
        if not isinstance(child, dict):
            child = {}
            node[seg] = child
        node = child
    node[parts[-1]] = body


def parse_results(text):
    """Read grouped, old section and old flat forms into a nested tree."""
    tree, path, pending = {}, [], None
    for raw in text.splitlines():
        s = raw.strip()
        if not s:
            continue
        if s.startswith("## "):
            pending = s[3:].strip()
            continue
        m = LEAF_LINE.match(s)
        if m:
            level = (len(raw) - len(raw.lstrip())) // 2
            name = m.group(2)
            set_result(tree, path[:level] + [name], s)
            continue
        if pending and STAMPED.match(s):
            m = STAMPED.match(s)
            key = pending.split(".")
            set_result(tree, key, f"{m.group(1)} | {m.group(2)} | {key[-1]}")
            pending = None
            continue
        if STAMPED.match(s):
            m = STAMPED.match(s)
            parts = s.split(maxsplit=2)
            if len(parts) == 3:
                key = parts[2].split(".")
                set_result(tree, key, f"{m.group(1)} | {m.group(2)} | {key[-1]}")
            continue
        level = (len(raw) - len(raw.lstrip())) // 2
        path = path[:level]
        if s.endswith(":"):
            name = s[:-1].strip()
            path.append(name)
            node = tree
            for seg in path:
                node = node.setdefault(seg, {})
            continue
        if ":" in s:
            name, body = s.split(":", 1)
            old = STAMPED.match(body.strip())
            if old:
                set_result(tree, path[:level] + [name.strip()],
                           f"{old.group(1)} | {old.group(2)} | {name.strip()}")
    return tree


def render_results(tree, indent=0):
    blocks = []
    for name, child in tree.items():
        pad = "  " * indent
        block = []
        if isinstance(child, dict):
            block.append(f"{pad}{name}:")
            block.extend(render_results(child, indent + 1).splitlines())
        else:
            block.append(f"{pad}{child}")
        blocks.append("\n".join(block))
    sep = "\n\n" if indent == 0 else "\n"
    return sep.join(blocks) + ("\n" if blocks else "")


def eval_case_ids():
    sys.path.insert(0, str(DEV / "evals"))
    import run_eval                              # noqa: E402  (development-only eval definitions)
    return list(run_eval.CASES)


def option(argv, names, default=None):
    for flag in names:
        if flag in argv:
            i = argv.index(flag)
            return argv[i + 1] if i + 1 < len(argv) else default
    return default


def catalog():
    """Map module, class and test names to (category, module[, class]) without importing tests."""
    modules = {mod: cat for cat, mods in CATEGORIES.items() for mod in mods}
    classes, tests = {}, {}
    for mod, cat in modules.items():
        path = DEV / "tests" / f"{mod}.py"
        if not path.exists():
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in tree.body:
            if not isinstance(node, ast.ClassDef) or not node.name.startswith("Test"):
                continue
            classes.setdefault(node.name, []).append((cat, mod))
            names = [sub.name for sub in node.body
                     if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)) and sub.name.startswith("test_")]
            if mod == "test_evals" and node.name == "TestEvalCases":
                names += [f"test_case_{cid.replace('-', '_')}" for cid in eval_case_ids()]
            for name in names:
                tests.setdefault(name, []).append((cat, mod, node.name))
    return modules, classes, tests


def resolve_targets(targets, pattern, jobs):
    """Return (categories, selections); selections are (category, module, filter, label)."""
    modules, classes, tests = catalog()
    cats, selections, unknown = [], [], []
    for target in targets:
        if target in CATEGORIES:
            cats.append(target)
        elif target in modules:
            selections.append((modules[target], target, None, target))
        elif target in classes:
            selections += [(cat, mod, target, f"{mod}:{target}") for cat, mod in classes[target]]
        elif target in tests:
            selections += [(cat, mod, target, f"{mod}:{target}") for cat, mod, _ in tests[target]]
        else:
            # A partial class or test name is a sub-group, not an error: `-k` matches substrings.
            partial_classes = [cls for cls in classes if target in cls]
            partial_tests = [name for name in tests if target in name]
            for cls in partial_classes:
                selections += [(cat, mod, target, f"{mod}:{target}") for cat, mod in classes[cls]]
            for name in partial_tests:
                selections += [(cat, mod, target, f"{mod}:{target}") for cat, mod, _ in tests[name]]
            if not partial_classes and not partial_tests:
                unknown.append(target)
    if unknown:
        print(f"run_tests: unknown target(s): {', '.join(unknown)}; try --list", file=sys.stderr)
        return None, None
    for cat in cats:
        for mod in CATEGORIES[cat]:
            selections.append((cat, mod, None, mod))
    seen, unique = set(), []
    for item in selections:
        if item[:3] not in seen:
            seen.add(item[:3])
            unique.append(item)
    return cats, unique


def list_targets():
    modules, classes, tests = catalog()
    print("categories:")
    for cat, mods in CATEGORIES.items():
        print(f"  {cat:10} {', '.join(mods)}")
    print("modules:")
    for mod, cat in modules.items():
        print(f"  {mod:14} {cat}")
    print("classes:")
    for cls in sorted(classes):
        print(f"  {cls:28} {', '.join(sorted({mod for _, mod in classes[cls]}))}")
    print("tests:")
    for cls in sorted(classes):
        for cat, mod in classes[cls]:
            names = sorted({name for name, rows in tests.items() if any(row == (cat, mod, cls) for row in rows)})
            if names:
                print(f"  {mod}:{cls}")
                for name in names:
                    print(f"    {name}")


def units(selections, pattern, jobs):
    """One unit is an isolated unittest subprocess: (category, label, command)."""
    out = []
    jobs = max(1, jobs or 1)
    for cat, mod, target, label in selections:
        filters = ([target] if target else []) + ([pattern] if pattern else [])
        if mod == "test_evals" and not filters:
            # discovery by file, not package name: a site-packages `tests` module can shadow ours
            names = [f"test_case_{cid.replace('-', '_')}" for cid in eval_case_ids()]
            packs = [names[i::jobs] for i in range(jobs) if names[i::jobs]]
            for pack in packs:
                cmd = [sys.executable, "-m", "unittest", "discover", "-s", str(DEV / "tests"),
                       "-p", "test_evals.py", "-v"]
                for name in pack:
                    cmd += ["-k", name]
                out.append((cat, "test_evals:" + "+".join(pack), cmd))
            continue
        cmd = [sys.executable, "-m", "unittest", "discover", "-s", str(DEV / "tests"),
               "-p", f"{mod}.py", "-v"]
        for flt in filters:
            cmd += ["-k", flt]
        out.append((cat, label, cmd))
    return out


def run(unit, on_test=None):
    cat, label, cmd = unit
    t0 = time.time()
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, bufsize=1, cwd=ROOT)
    chunks, seen = [], []
    for line in p.stdout:
        chunks.append(line)
        m = TEST_LINE.match(line.strip())
        if m:
            key, st = m.group(2), status_of(m.group(3))
            seen.append(key)
            if on_test:
                on_test(key, st)      # stamp and rewrite this test's line as it finishes
    p.wait()
    out = "".join(chunks)
    m = re.search(r"Ran (\d+) tests?", out)
    total = int(m.group(1)) if m else 0
    bad = re.findall(r"^(?:FAIL|ERROR): (\S+) \((\S+)\)", out, re.M)
    if p.returncode and not bad and not m:
        bad.append(("(did not run)", out.strip().splitlines()[-1] if out.strip() else ""))
    if not seen:
        st = "NOT RUN" if total == 0 else ("FAIL" if bad or p.returncode else "OK")
        if total == 0:
            bad.append(("(no tests matched)", label))
        seen.append(label)
        if on_test:
            on_test(label, st)
    return cat, label, total, bad, time.time() - t0, out, seen


def main(argv):
    if "--list" in argv:
        list_targets()
        return 0
    pattern = option(argv, ("-k",))
    jobs_arg = option(argv, ("-j", "--jobs"))
    try:
        requested = int(jobs_arg) if jobs_arg else None
    except ValueError:
        requested = None
    reserved = set()
    for flag in ("-k", "-j", "--jobs", "--out", "-o"):
        if flag in argv:
            i = argv.index(flag)
            reserved.update(argv[i:i + 2])
    targets = [a for a in argv if a not in reserved and a != "--list" and not a.startswith("-")]
    cats, selections = resolve_targets(targets, pattern, requested or DEFAULT_JOBS)
    if cats is None:
        return 2

    out_arg = option(argv, ("--out", "-o"), str(DEV / "test_results.log"))
    out = None if out_arg in (None, "none", "-") else Path(out_arg)
    file_lock = threading.Lock()
    if out:
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
            if not out.exists():
                out.write_text("", encoding="utf-8")
        except OSError as e:
            print(f"run_tests: cannot write {out}: {e}", file=sys.stderr)
            out = None

    def record(key, st):
        """Grouped ledger; rerunning a test replaces only its leaf."""
        if not out:
            return
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        name = key.split(".")[-1]
        body = f"{stamp} | {st} | {name}"
        with file_lock:
            tree = parse_results(out.read_text(encoding="utf-8")) if out.exists() else {}
            set_result(tree, key.split("."), body)
            tmp = out.with_name(f".{out.name}.{time.time_ns()}.tmp")
            tmp.write_text(render_results(tree), encoding="utf-8")
            tmp.replace(out)
            print(f"{'  ' * (len(key.split('.')) - 1)}{body}", flush=True)

    work = units(selections, pattern, requested or DEFAULT_JOBS)
    # The pool never runs more than the cap, and starts the next queued unit as soon as a worker frees.
    workers = max(1, min(requested or DEFAULT_JOBS, len(work)))
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        pending = {pool.submit(run, unit, record): unit for unit in work}
        for future in as_completed(pending):
            cat, label, total, bad, secs, raw, seen = future.result()
            results.append((cat, label, total, bad, secs, raw, seen))
            live = f"{'FAIL' if bad else 'ok  '} {cat:10} {label} {total:3} tests {secs:4.1f}s"
            detail = [f"       {name}  ({where})" for name, where in bad]
            print(live, *detail, sep="\n", flush=True)
            if bad:
                print(raw.rstrip(), flush=True)

    summary = []
    failed = 0
    used = [cat for cat in CATEGORIES if any(r[0] == cat for r in results)]
    for cat in used:
        rows = [r for r in results if r[0] == cat]
        total = sum(r[2] for r in rows)
        bad = [b for r in rows for b in r[3]]
        secs = max(r[4] for r in rows)
        summary.append(f"{'ok  ' if not bad else 'FAIL'} {cat:10} {total:3} tests  {secs:4.1f}s")
        for name, where in bad:
            summary.append(f"       {name}  ({where})")
        if bad:
            summary.append("       drill down: python3 .dev_yask/scripts/run_tests.py <name>")
        failed += bool(bad)
    print("\n".join(summary), flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
