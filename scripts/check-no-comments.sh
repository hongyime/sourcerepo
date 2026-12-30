#!/bin/bash
set -u
if ! command -v ast-grep >/dev/null 2>&1; then
  echo "check-no-comments: ast-grep not found in PATH; install ast-grep (never bare sg) and retry" >&2
  exit 1
fi
if ! command -v python3 >/dev/null 2>&1; then
  echo "check-no-comments: python3 not found in PATH" >&2
  exit 1
fi
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export PRAWN_SCRIPT_DIR="$SCRIPT_DIR"
exec python3 - "$@" <<'PYEOF'
import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ALLOW_PATTERNS = [
    r"^#!",
    r"@ts-expect-error",
    r"@ts-ignore",
    r"@ts-nocheck",
    r"///\s*<reference",
    r"eslint-disable",
    r"biome-ignore",
    r"prettier-ignore",
    r"/\*\s*istanbul",
    r"/\*\s*c8\b",
    r"/\*\s*v8\b",
    r"#\s*noqa\b",
    r"#\s*type:",
    r"#\s*pragma:",
    r"#\s*pylint:",
    r"#\s*pyright:",
    r"#\s*ruff:",
    r"#\s*fmt:",
    r"#\s*isort:",
    r"#\s*-\*-\s*coding:",
    r"#\s*shellcheck\b",
    r"//go:",
    r"//nolint\b",
    r"#\[allow\b",
    r"//\s*SAFETY:",
]
ALLOW_RE = [re.compile(p) for p in ALLOW_PATTERNS]

EXCLUDE_BASENAMES = ["*.md", "*.txt", "*.json", "*.lock", "*.svg", "LICENSE*", "NOTICE*", "*.min.*"]
EXCLUDE_PARTS = {".agents", "vendor", "node_modules", "dist", "build", ".next"}

AST_MAP = {
    ".ts": ("typescript.yml", ".ts"),
    ".mts": ("typescript.yml", ".ts"),
    ".cts": ("typescript.yml", ".ts"),
    ".tsx": ("tsx.yml", ".tsx"),
    ".js": ("javascript.yml", ".js"),
    ".mjs": ("javascript.yml", ".js"),
    ".cjs": ("javascript.yml", ".js"),
    ".jsx": ("javascript.yml", ".jsx"),
    ".py": ("python.yml", ".py"),
    ".pyi": ("python.yml", ".py"),
    ".go": ("go.yml", ".go"),
    ".rs": ("rust.yml", ".rs"),
    ".java": ("java.yml", ".java"),
    ".kt": ("kotlin.yml", ".kt"),
    ".kts": ("kotlin.yml", ".kt"),
    ".swift": ("swift.yml", ".swift"),
    ".c": ("c.yml", ".c"),
    ".h": ("c.yml", ".c"),
    ".cpp": ("cpp.yml", ".cpp"),
    ".cc": ("cpp.yml", ".cpp"),
    ".cxx": ("cpp.yml", ".cpp"),
    ".hpp": ("cpp.yml", ".cpp"),
    ".hh": ("cpp.yml", ".cpp"),
    ".css": ("css.yml", ".css"),
    ".scss": ("css.yml", ".css"),
}
FALLBACK_EXTS = {".sh", ".bash", ".html", ".htm", ".tpl", ".vue", ".ps1", ".scss", ".sql"}


def excluded(path):
    p = Path(path)
    if any(part in EXCLUDE_PARTS for part in p.parts):
        return True
    return any(fnmatch.fnmatch(p.name, pat) for pat in EXCLUDE_BASENAMES)


def allowed(comment_text):
    text = comment_text.strip()
    return any(rx.search(text) for rx in ALLOW_RE)


def rules_dir():
    override = os.environ.get("PRAWN_NO_COMMENTS_RULES")
    if override:
        return Path(override)
    return Path(os.environ["PRAWN_SCRIPT_DIR"]).parent / "rules" / "no-comments"


def ast_grep_comments(content, rule_file, suffix):
    rule_path = rules_dir() / rule_file
    if not rule_path.is_file():
        print(f"check-no-comments: rule file missing: {rule_path}", file=sys.stderr)
        sys.exit(1)
    with tempfile.TemporaryDirectory(prefix="prawn-no-comments-") as td:
        tmp = Path(td) / f"input{suffix}"
        tmp.write_text(content, encoding="utf-8", errors="replace")
        proc = subprocess.run(
            ["ast-grep", "scan", "--rule", str(rule_path), "--json=compact", str(tmp)],
            capture_output=True, text=True,
        )
    if proc.returncode not in (0, 1) or not proc.stdout.strip().startswith("["):
        print(f"check-no-comments: ast-grep failed for {rule_file}: {proc.stderr.strip()}", file=sys.stderr)
        sys.exit(1)
    out = []
    for item in json.loads(proc.stdout):
        rng = item["range"]
        out.append((rng["start"]["line"] + 1, rng["end"]["line"] + 1, item.get("text", "")))
    return out


def scan_generic(content, line_tokens, block_pairs, hash_comments=False):
    comments = []
    i = 0
    line = 1
    n = len(content)
    quote = None
    while i < n:
        ch = content[i]
        if ch == "\n":
            line += 1
            i += 1
            continue
        if quote:
            if ch == "\\" and quote != "'":
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"', "`"):
            quote = ch
            i += 1
            continue
        matched = False
        for start_tok, end_tok in block_pairs:
            if content.startswith(start_tok, i):
                start_line = line
                end = content.find(end_tok, i + len(start_tok))
                if end == -1:
                    text = content[i:]
                    comments.append((start_line, line + text.count("\n"), text))
                    i = n
                else:
                    text = content[i:end + len(end_tok)]
                    comments.append((start_line, line + text.count("\n"), text))
                    line += text.count("\n")
                    i = end + len(end_tok)
                matched = True
                break
        if matched:
            continue
        for tok in line_tokens:
            if content.startswith(tok, i):
                end = content.find("\n", i)
                if end == -1:
                    end = n
                comments.append((line, line, content[i:end]))
                i = end
                matched = True
                break
        if matched:
            continue
        if hash_comments and ch == "#":
            prev = content[i - 1] if i > 0 else "\n"
            if prev in " \t\n;|&(":
                end = content.find("\n", i)
                if end == -1:
                    end = n
                comments.append((line, line, content[i:end]))
                i = end
                continue
        i += 1
    return comments


def fallback_comments(path, content):
    ext = Path(path).suffix.lower()
    if ext in (".sh", ".bash", ".ps1"):
        comments = []
        if ext == ".ps1":
            comments += scan_generic(content, [], [("<#", "#>")])
        comments += scan_generic(content, [], [], hash_comments=True)
        return comments
    if ext in (".html", ".htm", ".tpl"):
        return scan_generic(content, [], [("<!--", "-->"), ("{*", "*}")])
    if ext == ".vue":
        return scan_generic(content, ["//"], [("<!--", "-->"), ("/*", "*/")])
    if ext == ".scss":
        return scan_generic(content, ["//"], [("/*", "*/")])
    if ext == ".sql":
        return scan_generic(content, ["--"], [("/*", "*/")], hash_comments=True)
    return []


def comments_for(path, content):
    ext = Path(path).suffix.lower()
    found = []
    if ext in AST_MAP:
        rule_file, suffix = AST_MAP[ext]
        found += ast_grep_comments(content, rule_file, suffix)
    if ext in FALLBACK_EXTS:
        found += fallback_comments(path, content)
    return found


def check_one(display_path, content, added_lines):
    if excluded(display_path):
        return []
    ext = Path(display_path).suffix.lower()
    if ext not in AST_MAP and ext not in FALLBACK_EXTS:
        return []
    lines = content.splitlines()
    violations = {}
    for start, end, text in comments_for(display_path, content):
        if allowed(text):
            continue
        if added_lines is None:
            report_line = start
        else:
            hits = [ln for ln in range(start, end + 1) if ln in added_lines]
            if not hits:
                continue
            report_line = hits[0]
        snippet = lines[report_line - 1].strip() if 1 <= report_line <= len(lines) else text.strip().splitlines()[0]
        violations[(display_path, report_line)] = f"{display_path}:{report_line}: {snippet[:160]}"
    return [violations[k] for k in sorted(violations)]


def git(*args):
    return subprocess.run(["git", "-c", "core.quotepath=false", *args],
                          capture_output=True, text=True)


def parse_diff(diff_text):
    added = {}
    current = None
    new_line = None
    for raw in diff_text.splitlines():
        if raw.startswith("+++ "):
            target = raw[4:].strip()
            if target == "/dev/null":
                current = None
            else:
                current = target[2:] if target.startswith("b/") else target
                added.setdefault(current, set())
            new_line = None
        elif raw.startswith("@@ "):
            m = re.search(r"\+(\d+)(?:,(\d+))?", raw)
            new_line = int(m.group(1)) if m else None
        elif current is not None and new_line is not None:
            if raw.startswith("+") and not raw.startswith("+++"):
                added[current].add(new_line)
                new_line += 1
            elif raw.startswith("-") and not raw.startswith("---"):
                pass
            elif raw.startswith("\\"):
                pass
            else:
                new_line += 1
    return {p: ls for p, ls in added.items() if ls}


def content_at(spec):
    proc = git("show", spec)
    return proc.stdout if proc.returncode == 0 else None


def main(argv):
    if not shutil.which("ast-grep"):
        print("check-no-comments: ast-grep not found in PATH; install ast-grep (never bare sg) and retry", file=sys.stderr)
        return 1
    if not argv or argv[0] in ("-h", "--help"):
        print("usage: check-no-comments.sh --staged | --range <base>..HEAD | --files <path...>", file=sys.stderr)
        return 2
    mode = argv[0]
    violations = []
    if mode == "--staged":
        proc = git("diff", "--cached", "-U0", "--no-color", "--diff-filter=ACMR")
        if proc.returncode != 0:
            print(proc.stderr.strip(), file=sys.stderr)
            return 1
        for path, added in parse_diff(proc.stdout).items():
            content = content_at(f":{path}")
            if content is not None:
                violations += check_one(path, content, added)
    elif mode == "--range":
        if len(argv) != 2:
            print("usage: check-no-comments.sh --range <base>..HEAD", file=sys.stderr)
            return 2
        rng = argv[1]
        proc = git("diff", "-U0", "--no-color", "--diff-filter=ACMR", rng)
        if proc.returncode != 0:
            print(proc.stderr.strip(), file=sys.stderr)
            return 1
        if "..." in rng:
            end_rev = rng.split("...", 1)[1] or "HEAD"
        elif ".." in rng:
            end_rev = rng.split("..", 1)[1] or "HEAD"
        else:
            end_rev = None
        for path, added in parse_diff(proc.stdout).items():
            if end_rev:
                content = content_at(f"{end_rev}:{path}")
            else:
                p = Path(path)
                content = p.read_text(encoding="utf-8", errors="replace") if p.is_file() else None
            if content is not None:
                violations += check_one(path, content, added)
    elif mode == "--files":
        if len(argv) < 2:
            print("usage: check-no-comments.sh --files <path...>", file=sys.stderr)
            return 2
        paths = []
        for arg in argv[1:]:
            p = Path(arg)
            if p.is_dir():
                paths += sorted(str(x) for x in p.rglob("*") if x.is_file())
            elif p.is_file():
                paths.append(arg)
            else:
                print(f"check-no-comments: no such file: {arg}", file=sys.stderr)
                return 1
        for path in paths:
            content = Path(path).read_text(encoding="utf-8", errors="replace")
            violations += check_one(path, content, None)
    else:
        print(f"check-no-comments: unknown mode: {mode}", file=sys.stderr)
        return 2
    for v in violations:
        print(v)
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
PYEOF
