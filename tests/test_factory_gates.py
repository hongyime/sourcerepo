import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"


def augmented_env():
    env = dict(os.environ)
    local_bin = str(Path.home() / ".local" / "bin")
    env["PATH"] = local_bin + os.pathsep + env.get("PATH", "")
    return env


ENV = augmented_env()
HAS_AST_GREP = shutil.which("ast-grep", path=ENV["PATH"]) is not None


class TempRepo:
    def __init__(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="prawn-factory-gates-")
        self.path = Path(self._tmp.name)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")

    def cleanup(self):
        self._tmp.cleanup()

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.path, env=ENV,
                              capture_output=True, text=True, check=True)

    def write(self, rel, content):
        target = self.path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return target

    def commit_all(self, message):
        self.git("add", "-A")
        self.git("commit", "-qm", message)

    def run_script(self, name, *args):
        return subprocess.run([str(SCRIPTS / name), *args], cwd=self.path, env=ENV,
                              capture_output=True, text=True)


@unittest.skipUnless(HAS_AST_GREP, "ast-grep not installed")
class CommentCheckerTests(unittest.TestCase):
    def setUp(self):
        self.repo = TempRepo()
        self.repo.write("seed.txt", "seed\n")
        self.repo.commit_all("seed")

    def tearDown(self):
        self.repo.cleanup()

    def staged_result(self, rel, content):
        self.repo.write(rel, content)
        self.repo.git("add", rel)
        return self.repo.run_script("check-no-comments.sh", "--staged")

    def test_ts_line_comment_fails(self):
        result = self.staged_result("bad.ts", "// bad comment\nconst x = 1;\n")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("bad.ts:1:", result.stdout)

    def test_python_comment_fails(self):
        result = self.staged_result("bad.py", "# bad comment\nx = 1\n")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("bad.py:1:", result.stdout)

    def test_bash_comment_fails(self):
        result = self.staged_result("bad.sh", "# bad comment\necho hi\n")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("bad.sh:1:", result.stdout)

    def test_allowed_directives_and_url_pass(self):
        self.repo.write("good.ts", 'const u = "https://example.com//ok";\n// @ts-expect-error\nconst x = 1;\n')
        self.repo.write("good.py", "x = 1  # noqa: E501\n")
        self.repo.write("good.sh", "#!/usr/bin/env bash\necho hi\n")
        self.repo.git("add", "good.ts", "good.py", "good.sh")
        result = self.repo.run_script("check-no-comments.sh", "--staged")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class AntiWeakeningTests(unittest.TestCase):
    def setUp(self):
        self.repo = TempRepo()
        self.repo.write("tests/test_x.py",
                        "def test_a():\n    assert True\n\n\ndef test_b():\n    assert True\n")
        self.repo.write(".github/workflows/ci.yml", "name: ci\n")
        self.repo.commit_all("base")

    def tearDown(self):
        self.repo.cleanup()

    def check(self):
        return self.repo.run_script("check-anti-weakening.sh", "--block", "--base", "HEAD~1")

    def test_normal_test_added_passes(self):
        self.repo.write("tests/test_x.py",
                        "def test_a():\n    assert True\n\n\ndef test_b():\n    assert True\n\n\ndef test_c():\n    assert True\n")
        self.repo.commit_all("add test")
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_deleted_test_fails(self):
        self.repo.write("tests/test_x.py", "def test_a():\n    assert True\n")
        self.repo.commit_all("delete test")
        result = self.check()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("test count dropped", result.stdout)

    def test_skip_markers_fail(self):
        self.repo.write("tests/test_x.py",
                        "import pytest\n\n\ndef test_a():\n    assert True\n\n\n@pytest.mark.skip\ndef test_b():\n    assert True\n")
        self.repo.write("tests/x.test.ts", 'test.skip("x", () => {});\n')
        self.repo.commit_all("skip")
        result = self.check()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(r"@pytest\.mark\.skip", result.stdout)
        self.assertIn(r"\.skip\(", result.stdout)

    def test_sys_exit_is_not_xit_marker(self):
        self.repo.write("lefthook.yml", "run: sys.exit(fail)\n")
        self.repo.commit_all("chore(config): sync from theprawnsource")
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_binary_file_does_not_crash(self):
        target = self.repo.path / "bun.lockb"
        target.write_bytes(b"\x00\x80\xff binary lockfile \x80\x81")
        self.repo.git("add", "bun.lockb")
        self.repo.git("commit", "-qm", "binary")
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_workflow_edit_fails(self):
        self.repo.write(".github/workflows/ci.yml", "name: ci-changed\n")
        self.repo.commit_all("workflow")
        result = self.check()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(".github/workflows/ci.yml", result.stdout)

    def test_sync_commit_managed_paths_passes(self):
        self.repo.write(".github/workflows/ci.yml", "name: ci-synced\n")
        self.repo.write(".github/workflows/approve-green.yml", "name: approve\n")
        self.repo.write("lefthook.yml", "pre-push:\n")
        self.repo.write(".gitignore", "lefthook-local.yml\n")
        self.repo.commit_all("chore(config): sync from theprawnsource")
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("repo-sync commit", result.stdout)

    def test_sidecar_sync_commit_passes(self):
        # Wave 3 sidecar: factory-ci + approve-green added, legacy
        # summary/greetings deleted, existing ci.yml untouched.
        self.repo.write(".github/workflows/summary.yml", "name: summary\n")
        self.repo.write(".github/workflows/greetings.yml", "name: greetings\n")
        self.repo.commit_all("base legacy workflows")
        self.repo.write(".github/workflows/factory-ci.yml", "name: Factory Check\n")
        self.repo.write(".github/workflows/approve-green.yml", "name: approve\n")
        self.repo.write("lefthook.yml", "pre-push:\n")
        self.repo.git("rm", "-q", ".github/workflows/summary.yml",
                      ".github/workflows/greetings.yml")
        self.repo.commit_all("chore(config): sync from theprawnsource")
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("repo-sync commit", result.stdout)

    def test_workflow_edit_trailer_passes(self):
        self.repo.write(".github/workflows/codeql.yml", "name: codeql\n")
        self.repo.commit_all("ci: add codeql\n\nPrawn-Workflow-Edit: approved")
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("trailer", result.stdout)

    def test_sync_subject_with_unmanaged_workflow_fails(self):
        self.repo.write(".github/workflows/codeql.yml", "name: codeql\n")
        self.repo.commit_all("chore(config): sync from theprawnsource")
        result = self.check()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(".github/workflows/codeql.yml", result.stdout)

    def test_sync_subject_still_blocks_test_deletion(self):
        self.repo.write(".github/workflows/ci.yml", "name: ci-synced\n")
        self.repo.write("tests/test_x.py", "def test_a():\n    assert True\n")
        self.repo.commit_all("chore(config): sync from theprawnsource")
        result = self.check()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("test count dropped", result.stdout)


class AgentStateTests(unittest.TestCase):
    def setUp(self):
        self.repo = TempRepo()

    def tearDown(self):
        self.repo.cleanup()

    def check_state(self, lines):
        self.repo.write(".agents/STATE.md", "\n".join(lines) + "\n")
        return self.repo.run_script("check-agent-state.sh")

    def test_valid_state_passes(self):
        lines = ["# STATE", "## VERIFIED", "- x", "## INFERRED", "- x",
                 "## PENDING", "- x", "## BLOCKED", "- x"] + ["- filler"] * 11
        self.assertEqual(len(lines), 20)
        result = self.check_state(lines)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_65_lines_fails(self):
        lines = ["## VERIFIED", "## INFERRED", "## PENDING", "## BLOCKED"] + ["x"] * 61
        self.assertEqual(len(lines), 65)
        result = self.check_state(lines)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("exceeds 60", result.stderr)

    def test_missing_blocked_fails(self):
        result = self.check_state(["## VERIFIED", "## INFERRED", "## PENDING", "- x"])
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("missing required section BLOCKED", result.stderr)


class GreenApprovalTests(unittest.TestCase):
    def run_validator(self, *args):
        return subprocess.run([str(SCRIPTS / "check-green-approval-input.sh"), *args],
                              env=ENV, capture_output=True, text=True)

    def test_valid_sha_and_reason_pass(self):
        result = self.run_validator("0123456789abcdef0123456789abcdef01234567",
                                    "manual promotion after review")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_short_sha_fails(self):
        result = self.run_validator("abc123", "reason")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)

    def test_blank_reason_fails(self):
        result = self.run_validator("0123456789abcdef0123456789abcdef01234567", "   ")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)


class LefthookPackPosixTests(unittest.TestCase):
    def pack_commands(self):
        commands = []
        for pack in sorted((ROOT / "packs" / "lefthook").glob("*.yml")):
            config = yaml.safe_load(pack.read_text(encoding="utf-8")) or {}
            for hook, body in config.items():
                if not isinstance(body, dict):
                    continue
                for name, spec in (body.get("commands") or {}).items():
                    run = (spec or {}).get("run", "")
                    if run:
                        commands.append((pack.name, hook, name, run))
        return commands

    def test_all_pack_run_commands_are_posix_sh(self):
        commands = self.pack_commands()
        self.assertGreaterEqual(len(commands), 14)
        for pack, hook, name, run in commands:
            with self.subTest(pack=pack, hook=hook, command=name):
                result = subprocess.run(["/bin/sh", "-n"], input=run,
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_large_files_executes_under_sh(self):
        run = next(run for pack, hook, name, run in self.pack_commands()
                   if pack == "team-safe.yml" and name == "large-files")
        repo = TempRepo()
        try:
            repo.write("seed.txt", "seed\n")
            repo.commit_all("seed")
            repo.write("small file.txt", "small\n")
            repo.git("add", "small file.txt")
            result = subprocess.run(["/bin/sh", "-c", run], cwd=repo.path,
                                    env=ENV, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            (repo.path / "big file.bin").write_bytes(b"\0" * 5242881)
            repo.git("add", "big file.bin")
            result = subprocess.run(["/bin/sh", "-c", run], cwd=repo.path,
                                    env=ENV, capture_output=True, text=True)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn("big file.bin", result.stderr)
        finally:
            repo.cleanup()


if __name__ == "__main__":
    unittest.main()
