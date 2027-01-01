#!/bin/bash
set -u
if ! command -v python3 >/dev/null 2>&1; then
  echo "check-anti-weakening: python3 not found in PATH" >&2
  exit 1
fi
exec python3 - "$@" <<'PYEOF'
import os
import re
import subprocess
import sys
from pathlib import Path

SKIP_MARKERS = [
    r"\.skip\(", r"\.only\(", r"(?<![A-Za-z])xit\(", r"(?<![A-Za-z])xdescribe\(",
    r"@pytest\.mark\.skip", r"unittest\.skip", r"t\.Skip\(", r"#\[ignore\]",
]
SKIP_MARKER_RES = [re.compile(m) for m in SKIP_MARKERS]
SELF_EXEMPT = {"scripts/check-anti-weakening.sh", "tests/test_factory_gates.py"}
SYNC_COMMIT_SUBJECT = "chore(config): sync from theprawnsource"
SYNC_MANAGED_PATHS = {
    ".gitattributes", ".gitignore", "lefthook.yml",
    "AGENTS.md", "agents.md", "CONTRIBUTING.md", "SECURITY.md", "STANDARDS.md",
    ".github/dependabot.yml", ".github/labels.yml",
    ".github/pull_request_template.md",
    ".github/workflows/ci.yml", ".github/workflows/ci.yaml",
    ".github/workflows/factory-ci.yml", ".github/workflows/factory-ci.yaml",
    ".github/workflows/approve-green.yml", ".github/workflows/approve-green.yaml",
    ".github/workflows/summary.yml", ".github/workflows/summary.yaml",
    ".github/workflows/greetings.yml", ".github/workflows/greetings.yaml",
}
CONFIG_HINTS = ("vitest", "jest", "pytest", "codecov", "coveragerc", "pyproject.toml",
                "setup.cfg", "tox.ini", "package.json", ".nycrc")
COVERAGE_RE = re.compile(
    r"(lines|branches|functions|statements|fail_under|fail-under|minimum_coverage|"
    r"coverage_threshold|thresholds?|coverage)[^0-9]{0,24}?(\d+(?:\.\d+)?)",
    re.IGNORECASE,
)


def git(*args):
    return subprocess.run(["git", "-c", "core.quotepath=false", *args],
                          capture_output=True, text=True, errors="replace")


def is_test_path(path):
    p = Path(path)
    name = p.name.lower()
    parts = {part.lower() for part in p.parts}
    if parts & {"test", "tests", "__tests__", "spec", "specs", "e2e"}:
        return True
    return bool(re.search(r"(^test_.*\.py$|_test\.(go|py)$|\.(test|spec)\.[a-z]+$|_spec\.rb$)", name))


def count_tests(path, content):
    ext = Path(path).suffix.lower()
    total = 0
    if ext == ".py" and is_test_path(path):
        total += len(re.findall(r"^\s*(?:async\s+)?def\s+test_\w+\s*\(", content, re.M))
    if ext in (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs") and is_test_path(path):
        total += len(re.findall(r"\b(?:it|test)(?:\.\w+)?\s*\(", content))
    if ext == ".go" and path.endswith("_test.go"):
        total += len(re.findall(r"^func\s+(?:Test|Benchmark|Fuzz|Example)\w*\s*\(", content, re.M))
    if ext == ".rs":
        total += len(re.findall(r"#\[test\]", content))
    if ext in (".java", ".kt", ".kts", ".swift", ".cs") and is_test_path(path):
        total += len(re.findall(r"@Test\b", content))
    return total


def base_files(base):
    proc = git("ls-tree", "-r", "--name-only", base)
    return proc.stdout.splitlines() if proc.returncode == 0 else []


def base_content(base, path):
    proc = git("show", f"{base}:{path}")
    return proc.stdout if proc.returncode == 0 else ""


def current_files():
    proc = git("ls-files", "--cached", "--others", "--exclude-standard")
    return proc.stdout.splitlines() if proc.returncode == 0 else []


def coverage_values(path, content):
    name = Path(path).name.lower()
    if not any(hint in name for hint in CONFIG_HINTS):
        return {}
    values = {}
    for line in content.splitlines():
        for key, num in COVERAGE_RE.findall(line):
            values[key.lower()] = max(values.get(key.lower(), 0.0), float(num))
    return values


def parse_added(diff_text):
    added = {}
    current = None
    new_line = None
    for raw in diff_text.splitlines():
        if raw.startswith("+++ "):
            target = raw[4:].strip()
            current = None if target == "/dev/null" else (target[2:] if target.startswith("b/") else target)
            if current:
                added.setdefault(current, [])
            new_line = None
        elif raw.startswith("@@ "):
            m = re.search(r"\+(\d+)", raw)
            new_line = int(m.group(1)) if m else None
        elif current is not None and new_line is not None:
            if raw.startswith("+") and not raw.startswith("+++"):
                added[current].append((new_line, raw[1:]))
                new_line += 1
            elif raw.startswith("-") and not raw.startswith("---"):
                pass
            elif raw.startswith("\\"):
                pass
            else:
                new_line += 1
    return added


def main(argv):
    mode = "block"
    base = None
    allow_workflow = os.environ.get("PRAWN_ALLOW_WORKFLOW_EDIT") == "1" or \
        os.environ.get("PRAWN_HUMAN_APPROVED") == "1"
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--warn":
            mode = "warn"
        elif arg == "--block":
            mode = "block"
        elif arg == "--base":
            i += 1
            if i >= len(argv):
                print("check-anti-weakening: --base needs a ref", file=sys.stderr)
                return 2
            base = argv[i]
        elif arg.startswith("--base="):
            base = arg.split("=", 1)[1]
        elif arg == "--allow-workflow-edit":
            allow_workflow = True
        elif arg in ("-h", "--help"):
            print("usage: check-anti-weakening.sh [--warn|--block] [--base <ref>] [--allow-workflow-edit]")
            print("workflow/lefthook edits also pass with PRAWN_ALLOW_WORKFLOW_EDIT=1")
            return 0
        else:
            print(f"check-anti-weakening: unknown argument: {arg}", file=sys.stderr)
            return 2
        i += 1

    if base is None:
        proc = git("rev-parse", "--verify", "--quiet", "HEAD~1")
        if proc.returncode != 0:
            print("check-anti-weakening: no base commit (initial history); skipping")
            return 0
        base = "HEAD~1"
    if git("rev-parse", "--verify", "--quiet", f"{base}^{{commit}}").returncode != 0:
        print(f"check-anti-weakening: base ref not found: {base}", file=sys.stderr)
        return 1

    violations = []

    # Only test-countable / coverage-config files need content reads;
    # reading every tracked file (e.g. thousands of PNGs) timed out CI.
    def countable(path):
        ext = Path(path).suffix.lower()
        return ext == ".rs" or (ext in (".py", ".js", ".jsx", ".ts", ".tsx",
                                        ".mjs", ".cjs", ".go", ".java", ".kt",
                                        ".kts", ".swift", ".cs")
                                and is_test_path(path))

    def coverage_candidate(path):
        name = Path(path).name.lower()
        return any(hint in name for hint in CONFIG_HINTS)

    base_list = base_files(base)
    current_list = current_files()
    base_count = sum(count_tests(p, base_content(base, p))
                     for p in base_list if countable(p))
    current_count = 0
    for p in current_list:
        if not countable(p):
            continue
        fp = Path(p)
        if fp.is_file():
            current_count += count_tests(p, fp.read_text(encoding="utf-8", errors="replace"))
    if current_count < base_count:
        violations.append(
            f"test count dropped: {base_count} at {base} -> {current_count} now")

    diff = git("diff", "-U0", "--no-color", base)
    if diff.returncode != 0:
        print(diff.stderr.strip(), file=sys.stderr)
        return 1
    for path, lines in parse_added(diff.stdout).items():
        if path in SELF_EXEMPT:
            continue
        for lineno, text in lines:
            for marker, marker_re in zip(SKIP_MARKERS, SKIP_MARKER_RES):
                if marker_re.search(text):
                    violations.append(f"{path}:{lineno}: skip/focus marker added: {marker}")

    for path in sorted(set(base_list) | set(current_list)):
        if not coverage_candidate(path):
            continue
        before = coverage_values(path, base_content(base, path))
        if not before:
            continue
        fp = Path(path)
        after = coverage_values(path, fp.read_text(encoding="utf-8", errors="replace")) if fp.is_file() else {}
        for key, old in before.items():
            new = after.get(key)
            if new is None:
                violations.append(f"{path}: coverage threshold '{key}' removed (was {old:g})")
            elif new < old:
                violations.append(f"{path}: coverage threshold '{key}' lowered {old:g} -> {new:g}")

    if not allow_workflow:
        # Explicit human approval trailer on any commit in base..HEAD
        # (PR merge commits carry branch commits in range; squash merges
        # preserve the trailer in the merge commit message).
        bodies = git("log", "--format=%B%x00", f"{base}..HEAD").stdout.replace("\x00", "\n")
        if re.search(r"(?im)^Prawn-Workflow-Edit:\s*approved\s*$", bodies):
            allow_workflow = True
            print("check-anti-weakening: Prawn-Workflow-Edit trailer found; "
                  "workflow edits exempt")

    changed = git("diff", "--name-only", base).stdout.splitlines()
    if not allow_workflow and changed and set(changed) <= SYNC_MANAGED_PATHS:
        subject = git("log", "-1", "--format=%s", "HEAD").stdout.strip()
        if subject == SYNC_COMMIT_SUBJECT:
            # Repo-sync commit touching only managed paths: workflow edits are
            # the sync itself. Test-count/skip/coverage checks above still apply.
            allow_workflow = True
            print("check-anti-weakening: repo-sync commit, managed paths only; "
                  "workflow edits exempt")
    if not allow_workflow:
        for path in changed:
            if path.startswith(".github/workflows/") or path == "lefthook.yml" or \
                    path.startswith("packs/lefthook/"):
                violations.append(
                    f"{path}: workflow/hook config edited without approval "
                    f"(set PRAWN_ALLOW_WORKFLOW_EDIT=1 if human-approved)")

    if violations:
        label = "WARNING" if mode == "warn" else "BLOCKED"
        for v in violations:
            print(f"check-anti-weakening: {label}: {v}")
        return 0 if mode == "warn" else 1
    print(f"check-anti-weakening: OK (tests {base_count} -> {current_count}, base {base})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
PYEOF
