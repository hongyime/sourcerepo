#!/usr/bin/env python3
"""Strictly opt-in Wave 0 factory sync for hongyime repositories.

Targets only repos.yml entries with factory_tier: owned-strict. Team-safe,
excluded, private, archived, fork, disabled, and the source repo itself are
hard-skipped. Dry-run is the default; --apply clones, commits, and pushes
only the Wave 0 factory set. Repository settings and secrets are never
touched: the only GitHub API call is a read-only org repo listing used to
verify private/archived/fork/disabled state before any clone.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

SOURCE_REPO = "hongyime/theprawnsource"
# No [skip ci]: the sync commit must trigger the new reusable-ci caller so
# Build Check runs and the green branch advances on a verified commit.
COMMIT_MESSAGE = "chore(config): sync from theprawnsource"

MARKER_REPLACEMENTS = (
    ("hongyime/sourcerepo", "hongyime/theprawnsource"),
    ("managed via sourcerepo", "managed via theprawnsource"),
    ("sync from sourcerepo", "sync from theprawnsource"),
)

# Files whose legacy markers are migrated in place. Everything else in a
# target repo is repository-owned and left byte-identical, LICENSE* included.
MARKER_FILES = (
    ".gitignore",
    ".gitattributes",
    "AGENTS.md",
    "agents.md",
    "CONTRIBUTING.md",
    "SECURITY.md",
    "STANDARDS.md",
    ".github/dependabot.yml",
    ".github/labels.yml",
    ".github/pull_request_template.md",
)
MARKER_GLOBS = (".github/workflows/*.yml", ".github/workflows/*.yaml")

GENERATED_PATHS = {
    ".github/workflows/ci.yml",
    ".github/workflows/factory-ci.yml",
    ".github/workflows/approve-green.yml",
    "lefthook.yml",
}
DELETE_PATHS = (
    ".github/workflows/summary.yml",
    ".github/workflows/summary.yaml",
    ".github/workflows/greetings.yml",
    ".github/workflows/greetings.yaml",
)

def render_approve_green(default_branch: str = "main") -> str:
    # Non-main repos pass default_branch so green ancestry checks target
    # their real default branch; main repos keep the historical caller.
    branch = (
        f"      default_branch: {default_branch}\n" if default_branch != "main" else ""
    )
    return f"""name: Approve Green

on:
  workflow_dispatch:
    inputs:
      commit_sha:
        description: Full 40-hex SHA on the default branch to promote to green
        type: string
        required: true
      reason:
        description: Why this commit is being promoted
        type: string
        required: true

permissions:
  contents: write

jobs:
  approve-green:
    uses: hongyime/theprawnsource/.github/workflows/reusable-approve-green.yml@v1
    with:
      commit_sha: ${{{{ inputs.commit_sha }}}}
      reason: ${{{{ inputs.reason }}}}
{branch}"""


APPROVE_GREEN_YML = render_approve_green()


@dataclass
class RepoEntry:
    full_name: str
    factory_tier: str | None = None
    allow_no_tests: bool = False
    visibility: str | None = None
    max_file_mb: int | None = None
    skip_tests: bool = False
    sidecar: bool = False

    @property
    def name(self) -> str:
        return self.full_name.split("/", 1)[1]


@dataclass
class Change:
    path: str
    action: str  # "write" or "delete"
    content: bytes | None = None
    reason: str = ""


@dataclass
class Selection:
    selected: list[RepoEntry] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)


def parse_repos_yml(text: str) -> dict[str, RepoEntry]:
    """Parse the repos.yml subset this tool needs, without a YAML dependency.

    Top-level keys are full repo names; only factory_tier, allow_no_tests,
    visibility, max_file_mb, skip_tests, and sidecar scalars are read. Descriptions, topics, and nested lists
    are ignored, so quoted colons in descriptions cannot break parsing.
    """
    entries: dict[str, RepoEntry] = {}
    current: RepoEntry | None = None
    for line in text.splitlines():
        top = re.match(r"^([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+):\s*$", line)
        if top:
            current = RepoEntry(full_name=top.group(1))
            entries[current.full_name] = current
            continue
        if current is None:
            continue
        field_match = re.match(
            r"^  (factory_tier|allow_no_tests|visibility|max_file_mb|skip_tests|sidecar):\s*([^#\s]+)\s*$", line
        )
        if not field_match:
            continue
        key, value = field_match.groups()
        value = value.strip("\"'")
        if key == "factory_tier":
            current.factory_tier = value
        elif key == "visibility":
            current.visibility = value.lower()
        elif key == "allow_no_tests":
            if value.lower() not in ("true", "false"):
                raise ValueError(
                    f"{current.full_name}: allow_no_tests must be true or false, got {value!r}"
                )
            current.allow_no_tests = value.lower() == "true"
        elif key == "max_file_mb":
            try:
                parsed = int(value)
            except ValueError:
                parsed = 0
            if parsed <= 0:
                raise ValueError(
                    f"{current.full_name}: max_file_mb must be a positive integer, got {value!r}"
                )
            current.max_file_mb = parsed
        elif key == "skip_tests":
            if value.lower() not in ("true", "false"):
                raise ValueError(
                    f"{current.full_name}: skip_tests must be true or false, got {value!r}"
                )
            current.skip_tests = value.lower() == "true"
        elif key == "sidecar":
            if value.lower() not in ("true", "false"):
                raise ValueError(
                    f"{current.full_name}: sidecar must be true or false, got {value!r}"
                )
            current.sidecar = value.lower() == "true"
    return entries


def skip_reason(entry: RepoEntry, metadata: dict | None) -> str | None:
    if entry.full_name == SOURCE_REPO:
        return "source repo itself"
    if entry.factory_tier != "owned-strict":
        return f"factory_tier is {entry.factory_tier or 'unset'}, not owned-strict"
    if entry.visibility == "private":
        return "visibility: private in repos.yml"
    if metadata is not None:
        meta = metadata.get(entry.full_name)
        if meta is None:
            return "not found in live org listing (fail closed)"
        for flag in ("private", "archived", "fork", "disabled"):
            if meta.get(flag):
                return f"{flag} on GitHub"
    return None


def select_targets(
    entries: dict[str, RepoEntry],
    requested: list[str] | None = None,
    limit: int | None = None,
    metadata: dict | None = None,
) -> Selection:
    selection = Selection()
    if requested:
        wanted: list[RepoEntry] = []
        for name in requested:
            match = entries.get(name) or next(
                (e for e in entries.values() if e.name == name), None
            )
            if match is None:
                selection.skipped.append((name, "not in repos.yml"))
            elif match not in wanted:
                wanted.append(match)
    else:
        wanted = list(entries.values())
    for entry in wanted:
        reason = skip_reason(entry, metadata)
        if reason:
            # Explicitly requested non-owned-strict repos are still hard-skipped;
            # unrequested ones are only reported when a filter was given.
            if requested or entry.factory_tier is not None:
                selection.skipped.append((entry.full_name, reason))
            continue
        selection.selected.append(entry)
    if limit is not None:
        if limit < 0:
            raise ValueError("--limit must be >= 0")
        selection.selected = selection.selected[:limit]
    return selection


def migrate_markers(text: str) -> tuple[str, int]:
    count = 0
    for old, new in MARKER_REPLACEMENTS:
        count += text.count(old)
        text = text.replace(old, new)
    return text, count


def render_ci(
    allow_no_tests: bool,
    default_branch: str = "main",
    run_strict: bool = False,
    max_file_mb: int | None = None,
    skip_tests: bool = False,
    name: str = "Build Check",
) -> str:
    strict = "      run_strict: true\n" if run_strict else ""
    branch = (
        f"      default_branch: {default_branch}\n" if default_branch != "main" else ""
    )
    ceiling = f"      max_file_mb: {max_file_mb}\n" if max_file_mb is not None else ""
    skip = "      skip_tests: true\n" if skip_tests else ""
    return f"""name: {name}

on:
  push:
    branches: [{default_branch}]
  pull_request:

permissions:
  contents: write

jobs:
  ci:
    uses: hongyime/theprawnsource/.github/workflows/reusable-ci.yml@v1
    with:
      allow_no_tests: {str(allow_no_tests).lower()}
{branch}{ceiling}{skip}{strict}      advance_green: true
"""


def _ensure_line(text: str, line: str) -> str:
    if line in text.splitlines():
        return text
    if text and not text.endswith("\n"):
        text += "\n"
    return text + line + "\n"


def _read_text(path: Path) -> str | None:
    try:
        return path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def plan_repo_changes(
    root: Path,
    entry: RepoEntry,
    source_root: Path,
    default_branch: str = "main",
) -> tuple[list[Change], list[str]]:
    """Plan Wave 0 changes for one checkout. Pure: reads only, writes nothing."""
    changes: list[Change] = []
    warnings: list[str] = []
    planned: dict[str, bytes | None] = {}

    def plan_write(rel: str, content: bytes, reason: str) -> None:
        target = root / rel
        if target.is_symlink():
            warnings.append(f"{rel}: symlinked managed path refused")
            return
        if target.is_file() and target.read_bytes() == content:
            planned.pop(rel, None)
            return
        planned[rel] = content
        changes[:] = [c for c in changes if c.path != rel]
        changes.append(Change(rel, "write", content, reason))

    def current_text(rel: str) -> str:
        if rel in planned and planned[rel] is not None:
            return planned[rel].decode("utf-8")
        target = root / rel
        if target.is_file() and not target.is_symlink():
            return _read_text(target) or ""
        return ""

    # Generated Wave 0 factory files. An existing caller that opted into
    # strict gates keeps run_strict; normalization must not weaken it.
    existing_ci = current_text(".github/workflows/ci.yml")
    run_strict = bool(re.search(r"^\s*run_strict:\s*true\s*$", existing_ci, re.M))
    if entry.sidecar:
        # Wave 3 custom-CI repos: factory gates run beside the repo's own
        # ci.yml, which is never written, deleted, or marker-migrated.
        plan_write(
            ".github/workflows/factory-ci.yml",
            render_ci(
                entry.allow_no_tests, default_branch, run_strict,
                entry.max_file_mb, True, name="Factory Check",
            ).encode(),
            "reusable-ci@v1 sidecar caller (skip_tests)",
        )
    else:
        plan_write(
            ".github/workflows/ci.yml",
            render_ci(
                entry.allow_no_tests, default_branch, run_strict,
                entry.max_file_mb, entry.skip_tests,
            ).encode(),
            "reusable-ci@v1 caller",
        )
    plan_write(
        ".github/workflows/approve-green.yml",
        render_approve_green(default_branch).encode(),
        "reusable-approve-green@v1 caller",
    )
    lefthook = (source_root / "packs/lefthook/team-safe.yml").read_bytes()
    plan_write("lefthook.yml", lefthook, "team-safe lefthook pack")

    # Ensured single-line entries, preserving all existing content.
    gitignore = _ensure_line(current_text(".gitignore"), "lefthook-local.yml")
    plan_write(".gitignore", gitignore.encode(), "gitignore lefthook-local.yml")
    gitattributes = _ensure_line(
        current_text(".gitattributes"), ".agents/JOURNAL.md merge=union"
    )
    plan_write(
        ".gitattributes", gitattributes.encode(), "gitattributes JOURNAL merge=union"
    )

    # Legacy workflow removal.
    for rel in DELETE_PATHS:
        target = root / rel
        if target.is_symlink():
            warnings.append(f"{rel}: symlinked managed path refused")
        elif target.is_file():
            planned[rel] = None
            changes.append(Change(rel, "delete", None, "legacy workflow removed"))

    # Legacy marker migration in managed files only. Generated and deleted
    # paths are already handled; LICENSE* is never in the managed set.
    marker_paths = list(MARKER_FILES)
    for pattern in MARKER_GLOBS:
        marker_paths.extend(
            str(p.relative_to(root)) for p in sorted(root.glob(pattern))
        )
    for rel in sorted(set(marker_paths)):
        if rel in GENERATED_PATHS or rel in DELETE_PATHS:
            continue
        if entry.sidecar and rel.startswith(".github/workflows/"):
            # Sidecar repos keep every existing workflow byte-identical;
            # marker migration there trips the anti-weakening gate.
            continue
        if Path(rel).name.upper().startswith("LICENSE"):
            continue
        target = root / rel
        if target.is_symlink():
            if target.exists():
                warnings.append(f"{rel}: symlinked managed path refused")
            continue
        if not target.is_file():
            continue
        text = _read_text(target)
        if text is None:
            warnings.append(f"{rel}: not UTF-8, marker migration skipped")
            continue
        base = current_text(rel) if rel in planned else text
        migrated, count = migrate_markers(base)
        if count:
            plan_write(rel, migrated.encode(), f"{count} legacy marker(s) migrated")

    changes.sort(key=lambda c: c.path)
    return changes, warnings


def apply_changes(root: Path, changes: list[Change]) -> None:
    root = root.resolve()
    for change in changes:
        if Path(change.path).name.upper().startswith("LICENSE"):
            raise ValueError(f"refusing to modify {change.path}")
        target = (root / change.path).resolve()
        if root not in target.parents and target != root:
            raise ValueError(f"refusing path outside target repo: {change.path}")
        if change.action == "delete":
            target.unlink(missing_ok=True)
        elif change.action == "write":
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(change.content or b"")
        else:
            raise ValueError(f"unknown action {change.action!r}")


def fetch_org_metadata() -> dict:
    result = subprocess.run(
        ["gh", "api", "--paginate", "orgs/hongyime/repos?per_page=100"],
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    repos = json.loads(result.stdout)
    return {repo["full_name"]: repo for repo in repos}


def _run(cmd: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=600)


def sync_one_live(
    entry: RepoEntry, source_root: Path, metadata: dict, apply: bool
) -> tuple[list[Change], list[str], str | None]:
    """Clone one repo, plan, and (only with apply) commit + push Wave 0 set."""
    default_branch = metadata.get(entry.full_name, {}).get("default_branch") or "main"
    with tempfile.TemporaryDirectory(prefix="prawn-repo-sync-") as tmp:
        checkout = Path(tmp) / entry.name
        # Blobless sparse clone: only root files + .github/ are ever read or
        # written, so multi-GB asset repos stay cheap to plan and apply.
        clone = _run(
            [
                "gh", "repo", "clone", entry.full_name, str(checkout), "--",
                "--depth", "1", "--filter=blob:none", "--sparse",
            ]
        )
        if clone.returncode != 0:
            return [], [], f"clone failed: {clone.stderr.strip()[:300]}"
        sparse = _run(
            ["git", "-C", str(checkout), "sparse-checkout", "set", ".github"]
        )
        if sparse.returncode != 0:
            return [], [], f"sparse-checkout failed: {sparse.stderr.strip()[:300]}"
        changes, warnings = plan_repo_changes(
            checkout, entry, source_root, default_branch
        )
        if not apply or not changes:
            return changes, warnings, None
        apply_changes(checkout, changes)
        paths = [c.path for c in changes]
        add = _run(["git", "add", "--", *paths], cwd=checkout)
        if add.returncode != 0:
            return changes, warnings, f"git add failed: {add.stderr.strip()[:300]}"
        commit = _run(
            [
                "git",
                "-c",
                "user.name=GitHub Actions Sync",
                "-c",
                "user.email=actions@github.com",
                "commit",
                "-m",
                COMMIT_MESSAGE,
            ],
            cwd=checkout,
        )
        if commit.returncode != 0:
            return changes, warnings, f"commit failed: {commit.stderr.strip()[:300]}"
        push = _run(["git", "push", "origin", f"HEAD:{default_branch}"], cwd=checkout)
        if push.returncode != 0:
            return changes, warnings, f"push failed: {push.stderr.strip()[:300]}"
        return changes, warnings, None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Opt-in Wave 0 factory sync (owned-strict repos only)."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run", action="store_true", help="plan only (default)"
    )
    mode.add_argument(
        "--apply", action="store_true", help="clone, commit, and push changes"
    )
    parser.add_argument(
        "--repo",
        action="append",
        default=[],
        metavar="NAME",
        help="repo name or hongyime/name; repeatable; still hard-skips non-owned-strict",
    )
    parser.add_argument("--limit", type=int, default=None, metavar="N")
    parser.add_argument(
        "--repos-file",
        type=Path,
        default=None,
        help="repos.yml path (default: <source-root>/repos.yml)",
    )
    parser.add_argument(
        "--source-root",
        type=Path,
        default=Path(__file__).resolve().parents[2],
        help="theprawnsource checkout holding packs/lefthook/team-safe.yml",
    )
    parser.add_argument(
        "--target-dir",
        type=Path,
        default=None,
        help="plan/apply against one local checkout instead of cloning; "
        "requires exactly one --repo; never commits or pushes",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    apply = bool(args.apply)
    source_root = args.source_root.resolve()
    repos_file = args.repos_file or (source_root / "repos.yml")
    entries = parse_repos_yml(repos_file.read_text(encoding="utf-8"))

    if args.target_dir is not None:
        if len(args.repo) != 1:
            print("--target-dir requires exactly one --repo", file=sys.stderr)
            return 2
        selection = select_targets(entries, requested=args.repo, metadata=None)
        for name, reason in selection.skipped:
            print(f"SKIPPED {name}: {reason}")
        if not selection.selected:
            return 0
        entry = selection.selected[0]
        changes, warnings = plan_repo_changes(args.target_dir, entry, source_root)
        for warning in warnings:
            print(f"WARNING {entry.full_name}: {warning}")
        for change in changes:
            print(f"{'APPLY' if apply else 'DRY-RUN'} {entry.full_name} {change.action} {change.path} ({change.reason})")
        if not changes:
            print(f"OK {entry.full_name}: already in Wave 0 state")
        if apply:
            apply_changes(args.target_dir, changes)
        return 0

    try:
        metadata = fetch_org_metadata()
    except Exception as error:  # fail closed: no metadata, no sync
        print(f"Cannot read live org metadata, refusing to sync: {error}", file=sys.stderr)
        return 1
    selection = select_targets(
        entries, requested=args.repo or None, limit=args.limit, metadata=metadata
    )
    for name, reason in selection.skipped:
        print(f"SKIPPED {name}: {reason}")
    print(
        f"{'APPLY' if apply else 'DRY-RUN'}: {len(selection.selected)} owned-strict repo(s) selected"
    )
    failures = 0
    for entry in selection.selected:
        changes, warnings, error = sync_one_live(entry, source_root, metadata, apply)
        for warning in warnings:
            print(f"WARNING {entry.full_name}: {warning}")
        for change in changes:
            print(f"{'APPLY' if apply else 'DRY-RUN'} {entry.full_name} {change.action} {change.path} ({change.reason})")
        if not changes and not error:
            print(f"OK {entry.full_name}: already in Wave 0 state")
        if error:
            failures += 1
            print(f"FAILED {entry.full_name}: {error}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
