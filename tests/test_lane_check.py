"""Lane ownership check (tools/ci/lane_check.py): glob rules, config validation, paired grants, and PR scenarios.

The git scenarios build one throwaway repository and judge commits on it exactly as the lanes.yml job does.
Git runs with no global or system config, so the machine's own settings cannot change the results.
"""

import contextlib
import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location("lane_check", ROOT / "tools" / "ci" / "lane_check.py")
lane_check = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(lane_check)

GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_TERMINAL_PROMPT": "0",
}
# Variables that would point git or the checker somewhere other than the repository under test.
SCRUBBED_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_CONFIG", "GITHUB_EVENT_PATH", "GITHUB_HEAD_REF")

TEST_CONFIG = """\
version = 1
trunk = "build/windows-first"
promotion_heads = ["build/windows-first"]
legacy_branch_prefixes = ["slice/"]
paired_label = "paired-contract"
paired_trailer = "Paired-Contract"

[lanes.app]
branch_prefix = "lane/app/"
description = "App"

[lanes.coach]
branch_prefix = "lane/coach/"
description = "Coach"

[lanes.rails]
branch_prefix = "rails/"
description = "Rails"

[[rule]]
glob = ".github/**"
lane = "rails"

[[rule]]
glob = "tools/ci/**"
lane = "rails"

[[rule]]
glob = "lanes.toml"
lane = "rails"

[[rule]]
glob = "*.md"
lane = "rails"

[[rule]]
glob = "contract/**"
lane = "coach"

[[rule]]
glob = "tools/**"
lane = "app"
"""

# The same map with lanes.toml and contract/ handed to the app lane: what a PR might try in order to pass.
LOOSENED_CONFIG = TEST_CONFIG.replace(
    '[[rule]]\nglob = ".github/**"',
    '[[rule]]\nglob = "lanes.toml"\nlane = "app"\n\n[[rule]]\nglob = "contract/**"\nlane = "app"\n\n'
    '[[rule]]\nglob = ".github/**"',
)


def config(text=TEST_CONFIG):
    return lane_check.parse_config(text, "test")


def _make_writable_and_retry(func, path, _exc):
    os.chmod(path, stat.S_IWRITE)  # git marks object files read-only, which blocks deletion on Windows
    func(path)


def remove_tree(path):
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_make_writable_and_retry)
    else:
        shutil.rmtree(path, onerror=_make_writable_and_retry)


class GlobTests(unittest.TestCase):
    def match(self, glob, path):
        return lane_check.glob_regex(glob).fullmatch(path) is not None

    def test_double_star_matches_zero_or_many_segments(self):
        self.assertTrue(self.match("tools/desktop/**", "tools/desktop/index.html"))
        self.assertTrue(self.match("tools/desktop/**", "tools/desktop/src-tauri/src/main.rs"))
        self.assertTrue(self.match("tools/desktop/**", "tools/desktop"))
        self.assertFalse(self.match("tools/desktop/**", "tools/desktop.py"))
        self.assertFalse(self.match("tools/desktop/**", "tools/desktopx/a"))
        self.assertTrue(self.match("a/**/b.txt", "a/b.txt"))
        self.assertTrue(self.match("a/**/b.txt", "a/x/b.txt"))
        self.assertTrue(self.match("a/**/b.txt", "a/x/y/b.txt"))
        self.assertFalse(self.match("a/**/b.txt", "a/xb.txt"))
        self.assertTrue(self.match("**/b.txt", "b.txt"))
        self.assertTrue(self.match("**/b.txt", "x/y/b.txt"))
        self.assertFalse(self.match("**/b.txt", "xb.txt"))

    def test_double_star_inside_a_segment_is_two_single_stars(self):
        self.assertTrue(self.match("a**b", "axyb"))
        self.assertFalse(self.match("a**b", "ax/yb"))

    def test_single_star_does_not_cross_slash(self):
        self.assertTrue(self.match("*.md", "README.md"))
        self.assertFalse(self.match("*.md", "docs/README.md"))
        self.assertTrue(self.match("tests/test_lane_*.py", "tests/test_lane_check.py"))
        self.assertFalse(self.match("tests/test_lane_*.py", "tests/test_lane_/x.py"))
        self.assertTrue(self.match("docs/AW-01-*.md", "docs/AW-01-.md"))

    def test_question_mark_is_one_char_except_slash(self):
        self.assertTrue(self.match("a?c", "abc"))
        self.assertFalse(self.match("a?c", "ac"))
        self.assertFalse(self.match("a?c", "abbc"))
        self.assertFalse(self.match("a?c", "a/c"))

    def test_other_characters_are_literal(self):
        self.assertTrue(self.match("lanes.toml", "lanes.toml"))
        self.assertFalse(self.match("lanes.toml", "lanesxtoml"))
        self.assertTrue(self.match("a[1]+(b)$.txt", "a[1]+(b)$.txt"))
        self.assertFalse(self.match("a[1].txt", "a1.txt"))
        self.assertFalse(self.match("lanes.toml", "x/lanes.toml"))
        self.assertFalse(self.match("lanes.toml", "lanes.toml.bak"))

    def test_case_sensitive(self):
        self.assertFalse(self.match("README.md", "readme.md"))
        self.assertFalse(self.match("tools/**", "Tools/x.py"))


class ClassifyTests(unittest.TestCase):
    def test_first_matching_rule_wins(self):
        cfg = config()
        self.assertEqual(lane_check.classify("tools/ci/run.py", cfg), "rails")
        self.assertEqual(lane_check.classify("tools/gui/app.js", cfg), "app")
        self.assertEqual(lane_check.classify("contract/v1/a.json", cfg), "coach")
        reordered = config(TEST_CONFIG + '\n[[rule]]\nglob = "tools/ci/**"\nlane = "coach"\n')
        self.assertEqual(lane_check.classify("tools/ci/run.py", reordered), "rails")

    def test_unmatched_path_is_unowned(self):
        cfg = config()
        self.assertIsNone(lane_check.classify("notes.txt", cfg))
        self.assertIsNone(lane_check.classify("docs/x.md", cfg))


class ConfigValidationTests(unittest.TestCase):
    def assertConfigError(self, text, fragment):
        with self.assertRaises(lane_check.ConfigError) as caught:
            config(text)
        self.assertIn(fragment, str(caught.exception))

    def test_valid_config_loads(self):
        cfg = config()
        self.assertEqual(sorted(cfg.lanes), ["app", "coach", "rails"])
        self.assertEqual(cfg.paired_label, "paired-contract")
        self.assertEqual(len(cfg.rules), 6)

    def test_version_must_be_one(self):
        self.assertConfigError(TEST_CONFIG.replace("version = 1", "version = 2"), "version")
        self.assertConfigError(TEST_CONFIG.replace("version = 1", 'version = "1"'), "version")

    def test_rule_lane_must_be_declared(self):
        self.assertConfigError(TEST_CONFIG + '\n[[rule]]\nglob = "x/**"\nlane = "hub"\n', "undeclared lane 'hub'")

    def test_catch_all_and_empty_globs_rejected(self):
        for glob in ("**", "*", "**/*", "*/**"):
            with self.subTest(glob=glob):
                self.assertConfigError(TEST_CONFIG + f'\n[[rule]]\nglob = "{glob}"\nlane = "app"\n', "catch-all")
        self.assertConfigError(TEST_CONFIG + '\n[[rule]]\nglob = ""\nlane = "app"\n', "empty")
        self.assertConfigError(TEST_CONFIG + '\n[[rule]]\nglob = "a//b"\nlane = "app"\n', "empty path segment")

    def test_branch_prefixes_distinct_non_empty_and_slash_terminated(self):
        self.assertConfigError(TEST_CONFIG.replace('"lane/coach/"', '"lane/app/"'), "branch_prefix")
        self.assertConfigError(TEST_CONFIG.replace('"lane/coach/"', '"lane/"'), "overlap")
        self.assertConfigError(TEST_CONFIG.replace('"lane/coach/"', '""'), "branch_prefix")
        self.assertConfigError(TEST_CONFIG.replace('"lane/coach/"', '"lane/coach"'), "end in '/'")

    def test_unknown_keys_and_missing_rules_rejected(self):
        self.assertConfigError(TEST_CONFIG + '\nallow_unmatched = ["x"]\n', "unknown key")
        self.assertConfigError(TEST_CONFIG.split("[[rule]]")[0], "rule")
        self.assertConfigError("version = 1\n[[rule\n", "TOML")


class TrailerTests(unittest.TestCase):
    KEY = "Paired-Contract"

    def granted(self, message):
        return lane_check.has_trailer(message, self.KEY)

    def test_trailer_in_last_paragraph_grants(self):
        self.assertTrue(self.granted("Subject\n\nBody text.\n\nPaired-Contract: coach reader first\n"))
        self.assertTrue(self.granted("Subject\n\nPaired-Contract: yes\nCo-Authored-By: A <a@example.invalid>\n"))
        self.assertTrue(self.granted("Subject\r\n\r\nPaired-Contract: yes\r\n"))

    def test_trailer_outside_last_paragraph_does_not_grant(self):
        self.assertFalse(self.granted("Subject\n\nPaired-Contract: yes\n\nMore prose after it.\n"))
        self.assertFalse(self.granted("Paired-Contract: yes\n"))  # the subject line is never a trailer
        self.assertFalse(self.granted("Subject\n\nSome prose here.\nPaired-Contract: yes\n"))

    def test_empty_value_rejected(self):
        self.assertFalse(self.granted("Subject\n\nPaired-Contract:\n"))
        self.assertFalse(self.granted("Subject\n\nPaired-Contract:    \n"))

    def test_key_is_case_sensitive(self):
        self.assertFalse(self.granted("Subject\n\npaired-contract: yes\n"))
        self.assertFalse(self.granted("Subject\n\nPAIRED-CONTRACT: yes\n"))
        self.assertFalse(self.granted("Subject\n\nPaired-Contracts: yes\n"))


class LabelTests(unittest.TestCase):
    def test_labels_readable(self):
        payload = {"pull_request": {"labels": [{"name": "paired-contract"}, {"name": "x"}, "junk", {"id": 1}]}}
        self.assertEqual(lane_check.labels_from_event(payload), ["paired-contract", "x"])
        self.assertEqual(lane_check.labels_from_event({"pull_request": {"labels": []}}), [])

    def test_labels_unreadable(self):
        for payload in (None, {}, {"ref": "refs/heads/x"}, {"pull_request": None}, {"pull_request": {}},
                        {"pull_request": {"labels": None}}, {"pull_request": {"labels": "paired-contract"}}, []):
            with self.subTest(payload=payload):
                self.assertIsNone(lane_check.labels_from_event(payload))


class GitScenarioTests(unittest.TestCase):
    """Each test checks out a commit, makes the PR's change, commits it, and runs the checker on it."""

    @classmethod
    def setUpClass(cls):
        if shutil.which("git") is None:
            raise unittest.SkipTest("git is not installed")
        cls.env_patch = mock.patch.dict(os.environ, GIT_ENV)
        cls.env_patch.start()
        for name in SCRUBBED_ENV:
            os.environ.pop(name, None)
        cls.tmp = Path(tempfile.mkdtemp(prefix="lane-check-"))
        cls.repo = cls.tmp / "repo"
        cls.repo.mkdir()
        cls.git("-c", "init.defaultBranch=main", "init", "-q")
        cls.write("tools/app.py", "print('app')\n")
        cls.write("tools/old.py", "print('old')\n")
        cls.write("contract/c.json", "{}\n")
        cls.write("README.md", "# test\n")
        cls.pre = cls.commit("pre: no lanes.toml yet")
        cls.write("lanes.toml", TEST_CONFIG)
        cls.base = cls.commit("base: add lanes.toml")

    @classmethod
    def tearDownClass(cls):
        cls.env_patch.stop()
        remove_tree(cls.tmp)

    @classmethod
    def git(cls, *args):
        result = subprocess.run(
            ["git", "-c", "user.name=Lane Test", "-c", "user.email=lane@example.invalid",
             "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false", "-C", str(cls.repo), *args],
            capture_output=True, text=True, check=False)
        if result.returncode != 0:
            raise AssertionError(f"git {' '.join(args)} failed: {result.stderr}")
        return result.stdout.strip()

    @classmethod
    def write(cls, rel, text):
        path = cls.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")

    @classmethod
    def commit(cls, *messages):
        cls.git("add", "-A")
        args = []
        for message in messages:
            args += ["-m", message]
        cls.git("commit", "-q", "--allow-empty", *args)
        return cls.git("rev-parse", "HEAD")

    def start(self, at=None):
        self.git("checkout", "-q", "-f", "--detach", at or self.base)
        self.git("clean", "-q", "-f", "-d", "-x")

    def pr(self, changes, messages=("change",), at=None):
        """Commit `changes` ({path: text, or None to delete}) on top of `at`; return the head sha."""
        self.start(at)
        for rel, text in changes.items():
            if text is None:
                self.git("rm", "-q", rel)
            else:
                self.write(rel, text)
        return self.commit(*messages)

    def check(self, head, head_ref, *extra, base=None):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = lane_check.main(["--repo", str(self.repo), "--base", base or self.base,
                                    "--head", head, "--head-ref", head_ref, *extra])
        return code, out.getvalue()

    def event(self, payload):
        path = self.tmp / "event.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        return str(path)

    def test_single_lane_app_pr_passes_on_its_lane_branch_only(self):
        head = self.pr({"tools/app.py": "print('v2')\n", "tools/new.py": "x = 1\n"})
        code, out = self.check(head, "lane/app/x")
        self.assertEqual(code, 0, out)
        self.assertIn("tools/app.py -> app", out)
        self.assertIn("tools/new.py -> app", out)
        self.assertIn("PASS", out)
        code, out = self.check(head, "lane/coach/x")
        self.assertEqual(code, 1, out)
        self.assertIn("FAIL", out)

    def test_two_lane_pr_fails(self):
        head = self.pr({"tools/app.py": "v = 2\n", "contract/c.json": "[]\n"})
        code, out = self.check(head, "lane/app/x")
        self.assertEqual(code, 1, out)
        self.assertIn("app, coach", out)

    def test_rails_branch_owns_workflows(self):
        head = self.pr({".github/workflows/y.yml": "name: y\n"})
        code, out = self.check(head, "rails/x")
        self.assertEqual(code, 0, out)
        self.assertIn(".github/workflows/y.yml -> rails", out)

    def test_delete_and_rename_count_the_old_path(self):
        head = self.pr({"tools/app.py": None})
        code, out = self.check(head, "lane/app/x")
        self.assertEqual(code, 0, out)
        self.assertIn("tools/app.py -> app", out)
        self.assertEqual(self.check(head, "lane/coach/x")[0], 1)
        self.start()
        (self.repo / "contract").mkdir(exist_ok=True)
        self.git("mv", "tools/old.py", "contract/old.py")
        head = self.commit("move into the contract")
        code, out = self.check(head, "lane/coach/x")
        self.assertEqual(code, 1, out)
        self.assertIn("tools/old.py -> app", out)
        self.assertIn("contract/old.py -> coach", out)

    def test_unowned_new_root_file_fails_closed(self):
        head = self.pr({"notes.txt": "hello\n"})
        code, out = self.check(head, "rails/x")
        self.assertEqual(code, 1, out)
        self.assertIn("notes.txt -> UNOWNED", out)

    def test_legacy_branch_checks_files_only(self):
        one = self.pr({"tools/app.py": "v = 3\n"})
        code, out = self.check(one, "slice/x")
        self.assertEqual(code, 0, out)
        self.assertIn("legacy", out)
        two = self.pr({"tools/app.py": "v = 3\n", "README.md": "# changed\n"})
        self.assertEqual(self.check(two, "slice/x")[0], 1)

    def test_unknown_branch_name_fails(self):
        head = self.pr({"tools/app.py": "v = 4\n"})
        code, out = self.check(head, "feature/x")
        self.assertEqual(code, 1, out)
        self.assertIn("branch name", out)

    def test_promotion_head_is_exempt_only_from_the_same_repo(self):
        head = self.pr({"tools/app.py": "v = 5\n", "contract/c.json": "[1]\n", "notes.txt": "x\n"})
        same = ("--head-repo", "Owner/Repo", "--base-repo", "owner/repo")  # compared without case
        code, out = self.check(head, "build/windows-first", *same)
        self.assertEqual(code, 0, out)
        self.assertIn("promotion head of", out)
        fork = ("--head-repo", "someone/repo", "--base-repo", "owner/repo")
        for extra in (fork, (), same[:2], same[2:], ("--head-repo", "", "--base-repo", "")):
            code, out = self.check(head, "build/windows-first", *extra)
            self.assertEqual(code, 1, (extra, out))
            self.assertIn("checking it like any other PR", out)
            self.assertIn("branch name 'build/windows-first'", out)

    def test_empty_diff_passes(self):
        head = self.pr({}, messages=("nothing",))
        code, out = self.check(head, "lane/app/x")
        self.assertEqual(code, 0, out)
        self.assertIn("no changed files", out)

    def test_paired_label_grants(self):
        head = self.pr({"tools/app.py": "v = 6\n", "contract/c.json": "[2]\n"})
        event = self.event({"pull_request": {"labels": [{"name": "paired-contract"}]}})
        code, out = self.check(head, "lane/app/x", "--event-path", event)
        self.assertEqual(code, 0, out)
        self.assertIn("paired-contract: app, coach", out)
        self.assertIn("label", out)

    def test_trailer_ignored_when_labels_are_readable(self):
        head = self.pr({"tools/app.py": "v = 7\n", "contract/c.json": "[3]\n"},
                       messages=("pair", "Paired-Contract: coach reader"))
        event = self.event({"pull_request": {"labels": [{"name": "other"}]}})
        code, out = self.check(head, "lane/app/x", "--event-path", event)
        self.assertEqual(code, 1, out)
        self.assertIn("labels", out)

    def test_trailer_grants_without_event_payload(self):
        head = self.pr({"tools/app.py": "v = 8\n", "contract/c.json": "[4]\n"},
                       messages=("pair", "Why this pairs.", "Paired-Contract: coach reader"))
        code, out = self.check(head, "lane/app/x")
        self.assertEqual(code, 0, out)
        self.assertIn("paired-contract: app, coach", out)
        self.assertIn("trailer", out)
        # A push-style payload has no pull_request, so its labels are unreadable and the trailer decides.
        code, out = self.check(head, "lane/app/x", "--event-path", self.event({"ref": "refs/heads/x"}))
        self.assertEqual(code, 0, out)

    def test_trailer_outside_last_paragraph_does_not_grant(self):
        head = self.pr({"tools/app.py": "v = 9\n", "contract/c.json": "[5]\n"},
                       messages=("pair", "Paired-Contract: coach reader", "A closing paragraph."))
        code, out = self.check(head, "lane/app/x")
        self.assertEqual(code, 1, out)

    def test_paired_still_fails_on_unowned_path(self):
        head = self.pr({"tools/app.py": "v = 10\n", "contract/c.json": "[6]\n", "notes.txt": "x\n"})
        event = self.event({"pull_request": {"labels": [{"name": "paired-contract"}]}})
        code, out = self.check(head, "lane/app/x", "--event-path", event)
        self.assertEqual(code, 1, out)
        self.assertIn("notes.txt -> UNOWNED", out)

    def test_config_comes_from_base_not_head(self):
        head = self.pr({"lanes.toml": LOOSENED_CONFIG, "contract/c.json": "[7]\n"})
        code, out = self.check(head, "lane/app/x")
        self.assertEqual(code, 1, out)
        self.assertIn("lanes.toml -> rails", out)
        self.assertIn("contract/c.json -> coach", out)
        code, out = self.check(head, "lane/app/x", "--config-from-head")
        self.assertEqual(code, 0, out)  # the same PR judged by its own map would pass

    def test_bootstrap_base_without_config_uses_head_with_notice(self):
        head = self.pr({"lanes.toml": TEST_CONFIG, "tools/ci/lane_check.py": "pass\n"}, at=self.pre)
        code, out = self.check(head, "rails/x", base=self.pre)
        self.assertEqual(code, 0, out)
        self.assertIn("bootstrap", out)

    def test_git_and_config_errors_exit_2(self):
        code, out = self.check("0" * 40, "lane/app/x")
        self.assertEqual(code, 2, out)
        head = self.pr({"tools/app.py": "v = 11\n"}, at=self.pre)  # neither side has lanes.toml
        code, out = self.check(head, "lane/app/x", base=self.pre)
        self.assertEqual(code, 2, out)
        bad = self.pr({"lanes.toml": TEST_CONFIG.replace('lane = "app"', 'lane = "hub"')})
        code, out = self.check(head, "lane/app/x", base=bad)
        self.assertEqual(code, 2, out)
        code, out = self.check(head, "lane/app/x", "--event-path", str(self.tmp / "missing.json"))
        self.assertEqual(code, 2, out)

    def test_env_fallbacks(self):
        head = self.pr({"tools/app.py": "v = 12\n", "contract/c.json": "[8]\n"})
        event = self.event({"pull_request": {"labels": [{"name": "paired-contract"}]}})
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"GITHUB_HEAD_REF": "lane/coach/x", "GITHUB_EVENT_PATH": event}), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = lane_check.main(["--repo", str(self.repo), "--base", self.base, "--head", head])
        self.assertEqual(code, 0, out.getvalue())
        self.assertIn("lane/coach/x", out.getvalue())


class RealTreeTests(unittest.TestCase):
    """lanes.toml must keep up with the tree: every tracked file in this repository belongs to a lane."""

    def test_every_tracked_file_has_exactly_one_lane(self):
        if shutil.which("git") is None:
            self.skipTest("git is not installed")
        result = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z"], capture_output=True, check=False)
        if result.returncode != 0 or not result.stdout:
            self.skipTest("not running inside a git checkout")
        paths = sorted(p for p in result.stdout.decode("utf-8", "surrogateescape").split("\0") if p)
        cfg = lane_check.parse_config((ROOT / "lanes.toml").read_text(encoding="utf-8"), "lanes.toml")
        unowned = [path for path in paths if lane_check.classify(path, cfg) is None]
        self.assertEqual(unowned, [], "tracked files with no lane; add a rule to lanes.toml")
        for deliverable in ("lanes.toml", "tools/ci/lane_check.py", ".github/workflows/lanes.yml",
                            "tests/test_lane_check.py", "docs/LANES.md"):
            self.assertEqual(lane_check.classify(deliverable, cfg), "rails", deliverable)


if __name__ == "__main__":
    unittest.main()
