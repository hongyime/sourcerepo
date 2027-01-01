"""Unit tests for the strictly opt-in Wave 0 repo sync."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".github/scripts/repo-sync.py"
_spec = importlib.util.spec_from_file_location("repo_sync", SCRIPT)
assert _spec is not None and _spec.loader is not None
sync = importlib.util.module_from_spec(_spec)
sys.modules["repo_sync"] = sync
_spec.loader.exec_module(sync)

FIXTURE_REPOS = """
hongyime/alpha:
  factory_tier: owned-strict
  allow_no_tests: true
  description: "Alpha: quoted colon stays harmless"
hongyime/beta:
  factory_tier: owned-strict
  allow_no_tests: false
hongyime/teamy:
  factory_tier: team-safe
  allow_no_tests: false
hongyime/secret:
  factory_tier: excluded
  allow_no_tests: false
  visibility: private
hongyime/plain:
  allow_no_tests: false
"""


def entry(name="hongyime/alpha", tier="owned-strict", allow=False, visibility=None):
    return sync.RepoEntry(name, tier, allow, visibility)


class ParseTests(unittest.TestCase):
    def test_parse_fixture_tiers(self):
        entries = sync.parse_repos_yml(FIXTURE_REPOS)
        self.assertEqual(entries["hongyime/alpha"].factory_tier, "owned-strict")
        self.assertEqual(entries["hongyime/teamy"].factory_tier, "team-safe")
        self.assertEqual(entries["hongyime/secret"].factory_tier, "excluded")
        self.assertIsNone(entries["hongyime/plain"].factory_tier)

    def test_parse_allow_no_tests_booleans(self):
        entries = sync.parse_repos_yml(FIXTURE_REPOS)
        self.assertTrue(entries["hongyime/alpha"].allow_no_tests)
        self.assertFalse(entries["hongyime/beta"].allow_no_tests)

    def test_parse_visibility(self):
        entries = sync.parse_repos_yml(FIXTURE_REPOS)
        self.assertEqual(entries["hongyime/secret"].visibility, "private")

    def test_parse_rejects_non_boolean_allow_no_tests(self):
        with self.assertRaises(ValueError):
            sync.parse_repos_yml(
                "hongyime/x:\n  factory_tier: owned-strict\n  allow_no_tests: maybe\n"
            )

    def test_parse_max_file_mb(self):
        entries = sync.parse_repos_yml(
            "hongyime/x:\n  factory_tier: owned-strict\n  max_file_mb: 25\n"
        )
        self.assertEqual(entries["hongyime/x"].max_file_mb, 25)
        self.assertIsNone(sync.parse_repos_yml(FIXTURE_REPOS)["hongyime/alpha"].max_file_mb)

    def test_parse_rejects_invalid_max_file_mb(self):
        for bad in ("0", "-1", "big", "2.5"):
            with self.assertRaises(ValueError):
                sync.parse_repos_yml(
                    f"hongyime/x:\n  factory_tier: owned-strict\n  max_file_mb: {bad}\n"
                )

    def test_real_max_file_mb_ceilings(self):
        entries = sync.parse_repos_yml((ROOT / "repos.yml").read_text())
        self.assertEqual(entries["hongyime/pocketclawd"].max_file_mb, 6)
        self.assertEqual(entries["hongyime/sgBusLaoBu2021"].max_file_mb, 10)
        self.assertEqual(entries["hongyime/sgNRIC2003"].max_file_mb, 25)
        self.assertTrue(entries["hongyime/ticketremaster-b"].skip_tests)
        self.assertTrue(entries["hongyime/playsplendor"].allow_no_tests)

    def test_real_repos_yml_tier_counts(self):
        entries = sync.parse_repos_yml((ROOT / "repos.yml").read_text())
        tiers = [e.factory_tier for e in entries.values()]
        self.assertEqual(tiers.count("owned-strict"), 52)
        self.assertEqual(tiers.count("team-safe"), 1)
        self.assertEqual(tiers.count("excluded"), 9)


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.entries = sync.parse_repos_yml(FIXTURE_REPOS)

    def test_only_owned_strict_selected_by_default(self):
        selection = sync.select_targets(self.entries)
        self.assertEqual(
            [e.full_name for e in selection.selected],
            ["hongyime/alpha", "hongyime/beta"],
        )

    def test_team_safe_hard_skipped(self):
        selection = sync.select_targets(self.entries, requested=["teamy"])
        self.assertEqual(selection.selected, [])
        self.assertIn("team-safe", selection.skipped[0][1])

    def test_excluded_hard_skipped_even_when_requested(self):
        selection = sync.select_targets(self.entries, requested=["hongyime/secret"])
        self.assertEqual(selection.selected, [])
        self.assertTrue(selection.skipped)

    def test_every_real_excluded_and_team_safe_repo_skipped(self):
        entries = sync.parse_repos_yml((ROOT / "repos.yml").read_text())
        guarded = [
            e.full_name for e in entries.values()
            if e.factory_tier in ("excluded", "team-safe")
        ]
        self.assertEqual(len(guarded), 10)
        selection = sync.select_targets(entries, requested=guarded)
        self.assertEqual(selection.selected, [])
        self.assertEqual(len(selection.skipped), 10)

    def test_unset_tier_skipped(self):
        selection = sync.select_targets(self.entries, requested=["plain"])
        self.assertEqual(selection.selected, [])

    def test_private_visibility_skipped_even_if_owned_strict(self):
        entries = {"hongyime/x": entry("hongyime/x", visibility="private")}
        self.assertEqual(sync.select_targets(entries).selected, [])

    def test_private_metadata_skipped(self):
        meta = {"hongyime/alpha": {"private": True}}
        selection = sync.select_targets(
            self.entries, requested=["alpha"], metadata=meta
        )
        self.assertEqual(selection.selected, [])
        self.assertIn("private", selection.skipped[0][1])

    def test_archived_metadata_skipped(self):
        meta = {"hongyime/alpha": {"archived": True}}
        selection = sync.select_targets(
            self.entries, requested=["alpha"], metadata=meta
        )
        self.assertEqual(selection.selected, [])

    def test_fork_and_disabled_metadata_skipped(self):
        for flag in ("fork", "disabled"):
            meta = {"hongyime/alpha": {flag: True}}
            selection = sync.select_targets(
                self.entries, requested=["alpha"], metadata=meta
            )
            self.assertEqual(selection.selected, [], flag)

    def test_missing_metadata_fails_closed(self):
        selection = sync.select_targets(
            self.entries, requested=["alpha"], metadata={}
        )
        self.assertEqual(selection.selected, [])

    def test_source_repo_itself_skipped(self):
        entries = {sync.SOURCE_REPO: entry(sync.SOURCE_REPO)}
        selection = sync.select_targets(entries)
        self.assertEqual(selection.selected, [])
        self.assertIn("source repo", selection.skipped[0][1])

    def test_repo_filter_accepts_short_and_full_names(self):
        selection = sync.select_targets(
            self.entries, requested=["alpha", "hongyime/beta"]
        )
        self.assertEqual(len(selection.selected), 2)

    def test_unknown_repo_reported_skipped(self):
        selection = sync.select_targets(self.entries, requested=["nope"])
        self.assertEqual(selection.selected, [])
        self.assertIn("not in repos.yml", selection.skipped[0][1])

    def test_limit_caps_selection(self):
        selection = sync.select_targets(self.entries, limit=1)
        self.assertEqual([e.name for e in selection.selected], ["alpha"])

    def test_limit_zero_selects_nothing(self):
        self.assertEqual(sync.select_targets(self.entries, limit=0).selected, [])

    def test_negative_limit_rejected(self):
        with self.assertRaises(ValueError):
            sync.select_targets(self.entries, limit=-1)


class MarkerTests(unittest.TestCase):
    def test_managed_via_marker_migrates(self):
        text, count = sync.migrate_markers("# block (managed via sourcerepo)\n")
        self.assertEqual(text, "# block (managed via theprawnsource)\n")
        self.assertEqual(count, 1)

    def test_sync_from_marker_migrates(self):
        text, _ = sync.migrate_markers("chore(config): sync from sourcerepo [skip ci]")
        self.assertIn("sync from theprawnsource", text)
        self.assertNotIn("sourcerepo", text)

    def test_hongyime_sourcerepo_reference_migrates(self):
        text, _ = sync.migrate_markers(
            "uses: hongyime/sourcerepo/.github/workflows/reusable-ci.yml@v1"
        )
        self.assertIn("hongyime/theprawnsource/.github/workflows/", text)

    def test_migration_is_idempotent(self):
        once, _ = sync.migrate_markers("managed via sourcerepo")
        twice, count = sync.migrate_markers(once)
        self.assertEqual(once, twice)
        self.assertEqual(count, 0)

    def test_unrelated_text_untouched(self):
        text, count = sync.migrate_markers("custom project notes\n")
        self.assertEqual((text, count), ("custom project notes\n", 0))


class RenderCiTests(unittest.TestCase):
    def test_allow_no_tests_true_propagates(self):
        self.assertIn("allow_no_tests: true", sync.render_ci(True))

    def test_allow_no_tests_false_propagates(self):
        self.assertIn("allow_no_tests: false", sync.render_ci(False))

    def test_ci_calls_reusable_v1_and_advances_green(self):
        ci = sync.render_ci(False)
        self.assertIn(
            "uses: hongyime/theprawnsource/.github/workflows/reusable-ci.yml@v1", ci
        )
        self.assertIn("advance_green: true", ci)

    def test_ci_uses_default_branch(self):
        self.assertIn("branches: [master]", sync.render_ci(False, "master"))

    def test_run_strict_rendered_only_when_enabled(self):
        self.assertIn("run_strict: true", sync.render_ci(False, run_strict=True))
        self.assertNotIn("run_strict", sync.render_ci(False))

    def test_default_branch_input_only_for_non_main(self):
        self.assertIn("default_branch: master", sync.render_ci(False, "master"))
        self.assertNotIn("default_branch:", sync.render_ci(False, "main"))
        self.assertNotIn("default_branch:", sync.render_ci(False))

    def test_max_file_mb_input_only_when_declared(self):
        self.assertIn("max_file_mb: 25", sync.render_ci(False, max_file_mb=25))
        self.assertNotIn("max_file_mb", sync.render_ci(False))

    def test_approve_green_default_branch_input(self):
        self.assertIn("default_branch: master", sync.render_approve_green("master"))
        self.assertNotIn("default_branch:", sync.render_approve_green("main"))
        self.assertEqual(sync.APPROVE_GREEN_YML, sync.render_approve_green())

    def test_reusable_workflows_declare_new_inputs(self):
        ci = (ROOT / ".github/workflows/reusable-ci.yml").read_text()
        self.assertIn("default_branch:", ci)
        self.assertIn("default: 'main'", ci)
        self.assertIn("max_file_mb:", ci)
        self.assertIn("default: 5", ci)
        self.assertIn("inputs.default_branch", ci)
        self.assertIn("inputs.max_file_mb", ci)
        approve = (ROOT / ".github/workflows/reusable-approve-green.yml").read_text()
        self.assertIn("default_branch:", approve)
        self.assertIn("default: 'main'", approve)
        self.assertIn("origin/$DEFAULT_BRANCH", approve)

    def test_skip_tests_input_only_when_declared(self):
        self.assertIn("skip_tests: true", sync.render_ci(False, skip_tests=True))
        self.assertNotIn("skip_tests", sync.render_ci(False))

    def test_skip_tests_parsed_and_validated(self):
        entries = sync.parse_repos_yml(
            "hongyime/demo:\n  factory_tier: owned-strict\n  skip_tests: true\n"
        )
        self.assertTrue(entries["hongyime/demo"].skip_tests)
        with self.assertRaises(ValueError):
            sync.parse_repos_yml(
                "hongyime/demo:\n  factory_tier: owned-strict\n  skip_tests: yes\n"
            )

    def test_reusable_ci_skip_tests_gate(self):
        ci = (ROOT / ".github/workflows/reusable-ci.yml").read_text()
        self.assertIn("skip_tests:", ci)
        self.assertIn("if: ${{ !inputs.skip_tests }}", ci)

    def test_real_skip_tests_value(self):
        entries = sync.parse_repos_yml((ROOT / "repos.yml").read_text())
        self.assertTrue(entries["hongyime/ticketremaster-b"].skip_tests)
        self.assertFalse(entries["hongyime/ticketremaster-b"].allow_no_tests)

    def test_sidecar_parsed_and_validated(self):
        entries = sync.parse_repos_yml(
            "hongyime/demo:\n  factory_tier: owned-strict\n  sidecar: true\n"
        )
        self.assertTrue(entries["hongyime/demo"].sidecar)
        with self.assertRaises(ValueError):
            sync.parse_repos_yml(
                "hongyime/demo:\n  factory_tier: owned-strict\n  sidecar: yes\n"
            )

    def test_real_sidecar_wave3_set(self):
        entries = sync.parse_repos_yml((ROOT / "repos.yml").read_text())
        sidecar = {e.name for e in entries.values() if e.sidecar}
        self.assertEqual(len(sidecar), 27)
        self.assertTrue({"piixesicons", "pokemoncards", "spritescavenger"} <= sidecar)
        self.assertEqual(entries["hongyime/sgCertWatch2026"].max_file_mb, 100)
        self.assertEqual(entries["hongyime/sgSHIOK2026"].max_file_mb, 100)
        self.assertEqual(entries["hongyime/smucourses"].max_file_mb, 45)
        self.assertEqual(entries["hongyime/shotsift"].max_file_mb, 15)
        self.assertEqual(entries["hongyime/uniqlosgproducts"].max_file_mb, 10)
        self.assertTrue(entries["hongyime/pocketclawd"].skip_tests)

    def test_real_allow_no_tests_values_propagate(self):
        entries = sync.parse_repos_yml((ROOT / "repos.yml").read_text())
        alpha = entries["hongyime/anywheelsQR2020"]
        foundry = entries["hongyime/FOUNDRY"]
        self.assertIn("allow_no_tests: true", sync.render_ci(alpha.allow_no_tests))
        self.assertIn("allow_no_tests: false", sync.render_ci(foundry.allow_no_tests))


class PlanApplyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.write("LICENSE", "Apache License\nmanaged via sourcerepo\n")
        self.write("README.md", "custom readme, managed via sourcerepo stays\n")
        self.write("docs/manual.txt", "managed via sourcerepo\n")
        self.write(".gitignore", "node_modules/\n# AI (managed via sourcerepo)\n")
        self.write(".gitattributes", "*.png binary\n")
        self.write("AGENTS.md", "sync from sourcerepo; see hongyime/sourcerepo\n")
        self.write(".github/dependabot.yml", "# not synced from sourcerepo\n")
        self.write(
            ".github/workflows/custom.yml",
            "name: Custom\n# hongyime/sourcerepo reference\njobs: {}\n",
        )
        self.write(".github/workflows/summary.yml", "name: Summary\n")
        self.write(".github/workflows/greetings.yml", "name: Greetings\n")
        self.write("src/app.py", "print('app')\n")
        self.entry = entry(allow=True)

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def plan(self):
        return sync.plan_repo_changes(self.root, self.entry, ROOT)

    def apply(self):
        changes, warnings = self.plan()
        sync.apply_changes(self.root, changes)
        return changes, warnings

    def test_sidecar_plan_leaves_ci_untouched(self):
        self.write(".github/workflows/ci.yml", "name: Custom CI # managed via sourcerepo\n")
        self.write(".github/workflows/custom.yml", "name: Custom # managed via sourcerepo\n")
        entry = sync.RepoEntry("hongyime/demo", "owned-strict", sidecar=True, max_file_mb=45)
        changes, warnings = sync.plan_repo_changes(self.root, entry, ROOT)
        paths = {(c.path, c.action) for c in changes}
        self.assertNotIn((".github/workflows/ci.yml", "write"), paths)
        self.assertNotIn((".github/workflows/ci.yml", "delete"), paths)
        self.assertNotIn((".github/workflows/custom.yml", "write"), paths)
        factory = next(c for c in changes if c.path == ".github/workflows/factory-ci.yml")
        self.assertIn("skip_tests: true", factory.content.decode())
        self.assertIn("max_file_mb: 45", factory.content.decode())
        self.assertIn("name: Factory Check", factory.content.decode())
        self.assertTrue(any(c.path == ".github/workflows/approve-green.yml" for c in changes))

    def test_plan_creates_wave0_files(self):
        changes, _ = self.plan()
        paths = {c.path for c in changes if c.action == "write"}
        self.assertTrue(
            {
                ".github/workflows/ci.yml",
                ".github/workflows/approve-green.yml",
                "lefthook.yml",
            }
            <= paths
        )

    def test_plan_does_not_modify_working_tree(self):
        before = (self.root / ".gitignore").read_text()
        self.plan()
        self.assertEqual((self.root / ".gitignore").read_text(), before)
        self.assertFalse((self.root / "lefthook.yml").exists())

    def test_apply_writes_ci_with_allow_no_tests(self):
        self.apply()
        ci = (self.root / ".github/workflows/ci.yml").read_text()
        self.assertIn("allow_no_tests: true", ci)
        self.assertIn("reusable-ci.yml@v1", ci)

    def test_apply_writes_approve_green_caller(self):
        self.apply()
        approve = (self.root / ".github/workflows/approve-green.yml").read_text()
        self.assertIn("reusable-approve-green.yml@v1", approve)

    def test_apply_lefthook_matches_team_safe_pack(self):
        self.apply()
        self.assertEqual(
            (self.root / "lefthook.yml").read_bytes(),
            (ROOT / "packs/lefthook/team-safe.yml").read_bytes(),
        )

    def test_gitignore_entry_added_and_marker_migrated(self):
        self.apply()
        gitignore = (self.root / ".gitignore").read_text()
        self.assertIn("lefthook-local.yml", gitignore.splitlines())
        self.assertIn("managed via theprawnsource", gitignore)
        self.assertIn("node_modules/", gitignore)

    def test_gitattributes_entry_added_preserving_existing(self):
        self.apply()
        attrs = (self.root / ".gitattributes").read_text()
        self.assertIn(".agents/JOURNAL.md merge=union", attrs.splitlines())
        self.assertIn("*.png binary", attrs)

    def test_summary_and_greetings_removed(self):
        self.apply()
        self.assertFalse((self.root / ".github/workflows/summary.yml").exists())
        self.assertFalse((self.root / ".github/workflows/greetings.yml").exists())

    def test_license_never_modified(self):
        self.apply()
        self.assertEqual(
            (self.root / "LICENSE").read_text(),
            "Apache License\nmanaged via sourcerepo\n",
        )

    def test_custom_workflow_preserved_except_marker(self):
        self.apply()
        custom = (self.root / ".github/workflows/custom.yml").read_text()
        self.assertEqual(
            custom, "name: Custom\n# hongyime/theprawnsource reference\njobs: {}\n"
        )

    def test_agents_markers_migrate(self):
        self.apply()
        agents = (self.root / "AGENTS.md").read_text()
        self.assertNotIn("sourcerepo", agents)
        self.assertIn("hongyime/theprawnsource", agents)

    def test_unmanaged_files_untouched(self):
        self.apply()
        self.assertEqual(
            (self.root / "docs/manual.txt").read_text(), "managed via sourcerepo\n"
        )
        self.assertEqual((self.root / "src/app.py").read_text(), "print('app')\n")
        self.assertIn("managed via sourcerepo", (self.root / "README.md").read_text())

    def test_existing_run_strict_preserved(self):
        self.write(
            ".github/workflows/ci.yml",
            sync.render_ci(True, run_strict=True),
        )
        changes, _ = self.plan()
        self.assertNotIn(
            ".github/workflows/ci.yml", {c.path for c in changes}
        )

    def test_apply_is_idempotent(self):
        self.apply()
        changes, _ = self.plan()
        self.assertEqual(changes, [])

    def test_ensured_lines_not_duplicated(self):
        self.apply()
        self.apply()
        gitignore = (self.root / ".gitignore").read_text()
        self.assertEqual(gitignore.splitlines().count("lefthook-local.yml"), 1)

    def test_symlinked_managed_path_refused(self):
        target = self.root / "elsewhere.yml"
        target.write_text("name: elsewhere\n")
        link = self.root / ".github/workflows/ci.yml"
        link.symlink_to(target)
        changes, warnings = self.plan()
        self.assertNotIn(".github/workflows/ci.yml", {c.path for c in changes})
        self.assertTrue(any("symlinked" in w for w in warnings))

    def test_apply_refuses_license_change(self):
        with self.assertRaises(ValueError):
            sync.apply_changes(
                self.root, [sync.Change("LICENSE", "write", b"x", "test")]
            )

    def test_apply_refuses_path_escape(self):
        with self.assertRaises(ValueError):
            sync.apply_changes(
                self.root, [sync.Change("../escape.txt", "write", b"x", "test")]
            )


class CliTests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            capture_output=True,
            text=True,
            timeout=60,
        )

    def fixture(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        repos = base / "repos.yml"
        repos.write_text(FIXTURE_REPOS)
        target = base / "target"
        target.mkdir()
        (target / ".github/workflows").mkdir(parents=True)
        (target / ".github/workflows/summary.yml").write_text("name: Summary\n")
        return repos, target

    def test_cli_dry_run_default_does_not_modify(self):
        repos, target = self.fixture()
        result = self.run_cli(
            "--repos-file", str(repos), "--repo", "alpha",
            "--target-dir", str(target),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("DRY-RUN", result.stdout)
        self.assertTrue((target / ".github/workflows/summary.yml").exists())
        self.assertFalse((target / "lefthook.yml").exists())

    def test_cli_apply_target_dir_modifies(self):
        repos, target = self.fixture()
        result = self.run_cli(
            "--apply", "--repos-file", str(repos), "--repo", "alpha",
            "--target-dir", str(target),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((target / ".github/workflows/summary.yml").exists())
        self.assertTrue((target / "lefthook.yml").exists())

    def test_cli_excluded_repo_hard_skipped(self):
        repos, target = self.fixture()
        result = self.run_cli(
            "--apply", "--repos-file", str(repos), "--repo", "secret",
            "--target-dir", str(target),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("SKIPPED hongyime/secret", result.stdout)
        self.assertTrue((target / ".github/workflows/summary.yml").exists())

    def test_cli_dry_run_and_apply_conflict(self):
        result = self.run_cli("--dry-run", "--apply")
        self.assertEqual(result.returncode, 2)

    def test_live_clone_is_blobless_sparse(self):
        source = SCRIPT.read_text()
        self.assertIn('"--filter=blob:none"', source)
        self.assertIn('"--sparse"', source)
        self.assertIn('"sparse-checkout", "set", ".github"', source)

    def test_commit_message_does_not_skip_ci(self):
        self.assertNotIn("[skip ci]", sync.COMMIT_MESSAGE)
        self.assertIn("sync from theprawnsource", sync.COMMIT_MESSAGE)

    def test_reusable_ci_detects_root_python_tests(self):
        reusable = (ROOT / ".github/workflows/reusable-ci.yml").read_text()
        self.assertIn("ls test_*.py", reusable)
        self.assertIn("pip install --disable-pip-version-check -r requirements.txt", reusable)

    def test_wrapper_delegates_to_repo_sync(self):
        wrapper = (ROOT / ".github/scripts/sync-selected-paths.sh").read_text()
        self.assertIn("repo-sync.py", wrapper)
        self.assertNotIn("SYNC_ITEMS", wrapper)
        self.assertNotIn("gh secret", wrapper)


if __name__ == "__main__":
    unittest.main()
