#!/usr/bin/env python3
"""Strict pre-push submission audit.

usage: python3 solution/scripts/audit_submission.py [--quick]

Checks, in order:
  1. No binary file is tracked in the working tree OR anywhere in git history.
  2. ./optimize and ./evaluate are executable and run cleanly from the repo root.
  3. Original starter documentation is untouched (docs/ and examples/ unmodified vs the
     baseline commit), and the repo root holds only the files we are allowed to add.
  4. Every new file lives under solution/ (plus the four allowed root files).
  5. Required documents and work logs exist and are non-trivial.
  6. The File Inventory in ARCHITECTURE.md lists every file we created.
  7. git remote / branch are as expected; prints git status and git log.

Exit 0 only if every check passes. --quick skips the two slow execution checks.
"""
import argparse
import os
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
BASELINE_MSG = "initial baseline of MiniVM take-home starter files"
EXPECTED_REMOTE = "https://github.com/sfc-gh-anrodriguez/FDE-Optimizer.git"
EXPECTED_BRANCH = "main"

ALLOWED_ROOT = {".gitignore", "AGENTS.md", "START_HERE.md", "optimize", "evaluate"}
BINARY_EXT = {".exe", ".dll", ".so", ".dylib", ".o", ".a", ".bin", ".zip", ".gz", ".tar",
              ".pdf", ".png", ".jpg", ".jpeg", ".gif", ".pyc", ".pyd", ".class", ".jar",
              ".whl", ".dmg", ".pkg", ".wasm"}
REQUIRED_DOCS = ["START_HERE.md", "AGENTS.md", "solution/docs/ARCHITECTURE.md",
                 "solution/docs/TESTING_GUIDE.md", "solution/docs/PLAN.md",
                 "solution/docs/AI_USAGE.md", "solution/docs/BENCHMARKS.md",
                 "solution/logs/session_raw.jsonl"]

results = []


def _is_json_object(line):
    import json
    try:
        return isinstance(json.loads(line), dict)
    except ValueError:
        return False


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print("%-4s %-52s %s" % ("PASS" if ok else "FAIL", name, detail))
    return bool(ok)


def git(*args):
    return subprocess.run(["git"] + list(args), cwd=ROOT, capture_output=True, text=True).stdout


def is_binary_blob(path_in_git, rev=None):
    """True if the blob's content looks binary (NUL byte in the first 8 KiB)."""
    spec = "%s:%s" % (rev, path_in_git) if rev else ":%s" % path_in_git
    p = subprocess.run(["git", "show", spec], cwd=ROOT, capture_output=True)
    return b"\x00" in p.stdout[:8192]


def audit_binaries():
    tracked = [x for x in git("ls-files").splitlines() if x]
    bad_ext = [f for f in tracked if os.path.splitext(f)[1].lower() in BINARY_EXT]
    bad_bin = [f for f in tracked if f.startswith("bin/")]
    ok1 = check("working tree: no binary-extension files tracked", not bad_ext, ", ".join(bad_ext[:5]))
    ok2 = check("working tree: nothing under bin/ tracked", not bad_bin, ", ".join(bad_bin[:5]))
    # content sniff on every tracked file
    sniffed = []
    for f in tracked:
        try:
            with open(os.path.join(ROOT, f), "rb") as fh:
                if b"\x00" in fh.read(8192):
                    sniffed.append(f)
        except OSError:
            pass
    ok3 = check("working tree: no tracked file has binary content", not sniffed, ", ".join(sniffed[:5]))
    # full history
    hist = set()
    for line in git("log", "--all", "--pretty=format:%H", "--name-only").splitlines():
        line = line.strip()
        if line and not (len(line) == 40 and all(c in "0123456789abcdef" for c in line)):
            hist.add(line)
    hist_bad = sorted(f for f in hist
                      if f.startswith("bin/") or os.path.splitext(f)[1].lower() in BINARY_EXT)
    ok4 = check("git history: no binary file ever committed", not hist_bad, ", ".join(hist_bad[:5]))
    # content sniff across history for anything that ever existed
    hist_sniff = []
    revs = [r for r in git("log", "--all", "--pretty=format:%H").split() if r]
    for f in sorted(hist):
        for rev in revs:
            if is_binary_blob(f, rev):
                hist_sniff.append("%s@%s" % (f, rev[:7]))
                break
    ok5 = check("git history: no blob with binary content", not hist_sniff, ", ".join(hist_sniff[:5]))
    return all([ok1, ok2, ok3, ok4, ok5])


def audit_wrappers(quick):
    ok = True
    for w in ("optimize", "evaluate"):
        p = os.path.join(ROOT, w)
        ok &= check("./%s is executable (+x)" % w, os.access(p, os.X_OK))
        with open(p) as f:
            head = f.read(200)
        ok &= check("./%s delegates into solution/" % w, "solution/" in head)
    if quick:
        print("     (skipping execution checks: --quick)")
        return ok
    prog = os.path.join(ROOT, "examples", "programs", "q0001.mini")
    schema = os.path.join(ROOT, "examples", "schema.json")
    r = subprocess.run([os.path.join(ROOT, "optimize"), prog, schema], cwd=ROOT,
                       capture_output=True, text=True)
    ok &= check("./optimize runs from the repo root", r.returncode == 0 and r.stdout.strip() != "",
                "exit %d, %d bytes out" % (r.returncode, len(r.stdout)))
    r2 = subprocess.run([os.path.join(ROOT, "evaluate"), "./optimize", "--fuzz", "20"], cwd=ROOT,
                        capture_output=True, text=True, timeout=180)
    ok &= check("./evaluate runs from the repo root and exits 0", r2.returncode == 0,
                r2.stderr.strip().splitlines()[-1] if r2.stderr.strip() else "")
    return ok


def audit_starter_untouched():
    base = None
    for line in git("log", "--pretty=format:%H %s").splitlines():
        h, _, msg = line.partition(" ")
        if BASELINE_MSG in msg:
            base = h
    if not base:
        return check("baseline commit found", False, "no commit matching %r" % BASELINE_MSG)
    changed = [x for x in git("diff", "--name-only", base, "HEAD", "--", "docs", "examples").splitlines() if x]
    ok1 = check("starter docs/ and examples/ untouched since baseline", not changed, ", ".join(changed[:5]))
    root_files = [f for f in git("ls-files").splitlines() if "/" not in f]
    extra = sorted(set(root_files) - ALLOWED_ROOT)
    ok2 = check("repo root holds only the allowed files", not extra, ", ".join(extra))
    tracked = [f for f in git("ls-files").splitlines() if f]
    base_files = set(git("ls-tree", "-r", "--name-only", base).splitlines())
    new_files = [f for f in tracked if f not in base_files]
    stray = [f for f in new_files if "/" in f and not f.startswith("solution/")]
    ok3 = check("every new file lives under solution/", not stray, ", ".join(stray[:5]))
    return all([ok1, ok2, ok3]), new_files, base_files


def audit_docs(new_files):
    ok = True
    for d in REQUIRED_DOCS:
        p = os.path.join(ROOT, d)
        size = os.path.getsize(p) if os.path.exists(p) else 0
        ok &= check("%s exists and is non-trivial" % d, size > 400, "%d bytes" % size)
    # the File Inventory must mention every file we created
    arch = open(os.path.join(ROOT, "solution", "docs", "ARCHITECTURE.md")).read()
    missing = [f for f in new_files if f not in arch and os.path.basename(f) not in arch]
    ok &= check("ARCHITECTURE.md File Inventory covers every new file", not missing,
                ", ".join(missing[:6]))
    # the raw session log must be actual JSONL (one JSON object per line), not prose
    raw_path = os.path.join(ROOT, "solution", "logs", "session_raw.jsonl")
    with open(raw_path, encoding="utf-8") as f:
        raw_lines = [l for l in f if l.strip()]
    import json
    try:
        bad_json = sum(1 for l in raw_lines if not _is_json_object(l))
    except Exception:
        bad_json = len(raw_lines)
    ok &= check("session_raw.jsonl is valid JSONL (one JSON object per line)",
                raw_lines and bad_json == 0, "%d lines, %d invalid" % (len(raw_lines), bad_json))
    raw_text = "".join(raw_lines)
    phases = ["Phase %d" % i for i in range(5)]
    ok &= check("session_raw.jsonl covers phases 0-4",
                all(p in raw_text for p in phases), ", ".join(p for p in phases if p not in raw_text))
    return ok


def audit_git_state():
    remotes = git("remote", "-v")
    ok1 = check("git remote origin is the expected repository", EXPECTED_REMOTE in remotes,
                remotes.strip().splitlines()[0] if remotes.strip() else "no remote")
    branch = git("rev-parse", "--abbrev-ref", "HEAD").strip()
    ok2 = check("current branch is %s" % EXPECTED_BRANCH, branch == EXPECTED_BRANCH, branch)
    dirty = [x for x in git("status", "--porcelain").splitlines() if x]
    ok3 = check("working tree is clean", not dirty, "%d uncommitted change(s)" % len(dirty))
    return all([ok1, ok2, ok3])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    args = ap.parse_args()
    print("Submission audit: %s\n" % ROOT)
    print("-- binaries")
    audit_binaries()
    print("\n-- wrappers")
    audit_wrappers(args.quick)
    print("\n-- starter files vs our files")
    _, new_files, _ = audit_starter_untouched()
    print("\n-- required documents and logs")
    audit_docs(new_files)
    print("\n-- git state")
    audit_git_state()

    failed = [n for n, ok, _ in results if not ok]
    print("\n%d checks, %d passed, %d failed" % (len(results), len(results) - len(failed), len(failed)))
    print("\n-- git status\n%s" % (git("status", "--short", "--branch").rstrip() or "(clean)"))
    print("\n-- git log --oneline\n%s" % git("log", "--oneline").rstrip())
    print("\n-- new files tracked (%d)" % len(new_files))
    for f in sorted(new_files):
        print("   " + f)
    if failed:
        print("\nAUDIT FAILED: %s" % ", ".join(failed))
        return 1
    print("\nAUDIT PASSED: safe to push (`git push -u origin main`)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
