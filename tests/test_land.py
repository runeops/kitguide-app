"""KG-03b: tools/ci/land.py fast-forwards build/windows-first only for a reviewed, tested, CI-green PR.

`gh` is faked with canned JSON (an unexpected gh call fails the test). `git` is real, run against a temporary
bare `origin.git` whose PR heads are exposed as refs/pull/<n>/head with `git update-ref`, exactly as GitHub
exposes them. origin's URLs are GitHub URLs; the fake runner maps each one to the bare repo with
`-c url.<file URI>.insteadOf=<URL>` on every git call except `git remote get-url`, so land.py reads the
configured URLs while fetch, push and ls-remote stay local. The trunk carries a stub tools/ci/lane_check.py
(R8) that echoes what it was given and exits with the code a `stub-exit-N` label asks for. Nothing here touches the network or the user's git configuration.
"""
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools" / "ci"))
import land  # noqa: E402

TRUNK = "build/windows-first"
REPO = "runeops/demo"
LOCK_NAME = "kitguide-land.lock"
CHECKER = "tools/ci/lane_check.py"

STUB_CHECKER = """import json, sys
args = sys.argv[1:]
opts = dict(zip(args[::2], args[1::2]))
with open(opts["--event-path"], encoding="utf-8") as handle:
    labels = [label["name"] for label in json.load(handle)["pull_request"]["labels"]]
print("STUB ARGV " + json.dumps(args))
print("STUB LABELS " + json.dumps(labels))
print("STUB FILE " + json.dumps(__file__))
print("STUB FLAGS " + json.dumps([sys.flags.isolated, sys.flags.dont_write_bytecode]))
codes = [int(label[len("stub-exit-"):]) for label in labels if label.startswith("stub-exit-")]
sys.exit(codes[-1] if codes else 0)
"""


def git_env():
    env = dict(os.environ)
    for key in list(env):
        if key.startswith("GIT_"):
            del env[key]
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


GIT_ENV = git_env()
GIT_IDENTITY = ["-c", "user.name=Land Test", "-c", "user.email=land-test@example.invalid",
                "-c", "init.defaultBranch=main", "-c", "commit.gpgsign=false"]


def git(cwd, *args):
    done = subprocess.run(["git", *GIT_IDENTITY, *args], cwd=str(cwd), env=GIT_ENV,
                          capture_output=True, text=True)
    if done.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {done.stderr}")
    return done.stdout.strip()


def commit(cwd, name, text):
    (Path(cwd) / name).parent.mkdir(parents=True, exist_ok=True)
    (Path(cwd) / name).write_text(text, encoding="utf-8")
    git(cwd, "add", name)
    git(cwd, "commit", "-q", "-m", name)
    return git(cwd, "rev-parse", "HEAD")


class Template:
    """One bare origin + work clone, built once and copied per test."""
    temp = None
    dir = None
    shas = {}


def setUpModule():
    Template.temp = tempfile.TemporaryDirectory(prefix="land-tmpl-", ignore_cleanup_errors=True)
    tmpl = Template.dir = Path(Template.temp.name)
    git(tmpl, "init", "-q", "--bare", "origin.git")
    bare = tmpl / "origin.git"
    git(tmpl, "clone", "-q", "origin.git", "author")
    author = tmpl / "author"
    shas = Template.shas
    commit(author, "base.txt", "base\n")
    shas["base"] = commit(author, CHECKER, STUB_CHECKER)
    git(author, "push", "-q", "origin", "HEAD:refs/heads/main", f"HEAD:refs/heads/{TRUNK}")
    for key in ("pr7", "pr7moved", "pr5", "pr9", "advance"):
        git(author, "checkout", "-q", "--detach", shas["base"])
        shas[key] = commit(author, f"{key}.txt", f"{key}\n")
        git(author, "push", "-q", "origin", f"HEAD:refs/heads/tmp-{key}")
    for key, ref in (("pr7", "refs/pull/7/head"), ("pr5", "refs/pull/5/head"), ("pr9", "refs/pull/9/head"),
                     ("pr7moved", "refs/kg/pr7moved"), ("advance", "refs/kg/advance")):
        git(bare, "update-ref", ref, shas[key])
        git(bare, "update-ref", "-d", f"refs/heads/tmp-{key}")
    git(tmpl, "clone", "-q", "origin.git", "work")


def tearDownModule():
    Template.temp.cleanup()  # resets read-only git objects on Windows


def view(number, head_ref, head_oid, **over):
    data = {"number": number, "state": "OPEN", "isDraft": False, "baseRefName": TRUNK,
            "headRefName": head_ref, "headRefOid": head_oid, "headRepositoryOwner": {"login": "runeops"},
            "isCrossRepository": False, "createdAt": "2026-12-01T00:00:00Z", "title": f"PR {number}",
            "url": f"https://github.com/{REPO}/pull/{number}"}
    data.update(over)
    return data


def run_entry(run_id, name, status="completed", conclusion="success", sha=None):
    return {"id": run_id, "name": name, "status": status, "conclusion": conclusion, "head_sha": sha,
            "html_url": f"https://github.com/{REPO}/actions/runs/{run_id}"}


def green(sha, start=100):
    return [run_entry(start, "windows", sha=sha), run_entry(start + 1, "lane-ownership", sha=sha)]


class FakeRunner:
    """Canned gh, real git (run in the work clone with an isolated config)."""

    def __init__(self, work, bare):
        self.work = work
        self.bare_uri = Path(bare).as_uri()
        self.remote_urls = []  # GitHub URLs that fetch, push and ls-remote reach as the local bare repo
        self.calls = []
        self.views = {}
        self.pr_list = []
        self.check_runs = {}
        self.raw_check_pages = {}
        # "comment", "close", "push-reject", "push-swallow", "labels", "lane-timeout", "close-view",
        # "close-view-garbage", "rev-list" (the R7 merge-commit listing)
        self.fail = set()
        self.labels = {}  # PR number -> label names
        self.timeouts = []  # (argv, timeout) of calls made with a timeout
        self.hooks = []  # [when(argv) -> bool, action(argv)]: action runs once, before the first matching call

    def on(self, when, action, once=True):
        """Run action just before the first (or, once=False, every) call for which when(argv) is true: a change
        made by someone else while land.py runs."""
        self.hooks.append([when, action, once])

    def __call__(self, argv, timeout=None):
        argv = list(argv)
        for hook in list(self.hooks):
            if hook[0](argv):
                if hook[2]:
                    self.hooks.remove(hook)
                hook[1](argv)
        self.calls.append(argv)
        if timeout is not None:
            self.timeouts.append((argv, timeout))
        if argv[0] == sys.executable:  # R8: the lane checker copied out of the trunk
            if "lane-timeout" in self.fail:
                raise subprocess.TimeoutExpired(argv, timeout)
            return subprocess.run(argv, cwd=str(self.work), env=GIT_ENV, capture_output=True, text=True,
                                  timeout=timeout)
        if argv[0] == "git":
            if argv[1:2] == ["push"] and "push-reject" in self.fail:
                return subprocess.CompletedProcess(argv, 1, "", " ! [rejected] (fake rejection)\n")
            if argv[1:2] == ["push"] and "push-swallow" in self.fail:
                return subprocess.CompletedProcess(argv, 0, "", "")
            if "rev-list" in argv and "--merges" in argv and "rev-list" in self.fail:
                return subprocess.CompletedProcess(argv, 128, "", "fatal: fake rev-list failure\n")
            rewrites = []
            if argv[1:3] != ["remote", "get-url"]:
                for url in self.remote_urls:
                    rewrites += ["-c", f"url.{self.bare_uri}.insteadOf={url}"]
            return subprocess.run(["git", *GIT_IDENTITY, *rewrites, *argv[1:]], cwd=str(self.work), env=GIT_ENV,
                                  capture_output=True, text=True)
        if argv[0] != "gh":
            raise AssertionError(f"unexpected command {argv}")
        opts = self._opts(argv)
        if argv[1] == "pr" and opts.get("--repo") != REPO:  # gh api carries the repo in its path
            raise AssertionError(f"gh call without --repo {REPO}: {argv}")
        if argv[1:3] == ["pr", "view"]:
            number = int(argv[3])
            data = self.views[number]
            if opts.get("--json") == "state,headRefOid":  # the fresh read before closing
                if "close-view" in self.fail:
                    return subprocess.CompletedProcess(argv, 1, "", "fake view failure\n")
                if "close-view-garbage" in self.fail:
                    return subprocess.CompletedProcess(argv, 0, "<html>", "")
                return self._ok({"state": data["state"], "headRefOid": data["headRefOid"]})
            if opts.get("--json") == "labels":
                if "labels" in self.fail:
                    return subprocess.CompletedProcess(argv, 1, "", "fake labels failure\n")
                return self._ok({"labels": [{"id": f"L{i}", "name": name, "color": "ededed"}
                                            for i, name in enumerate(self.labels.get(number, []))]})
            fields = opts.get("--json", "").split(",")
            for field in ("number", "state", "isDraft", "baseRefName", "headRefName", "headRefOid",
                          "isCrossRepository"):
                if field not in fields:
                    raise AssertionError(f"pr view without {field}: {argv}")
            return self._ok(data)
        if argv[1:3] == ["pr", "list"]:
            if opts.get("--state") != "open" or opts.get("--base") != TRUNK:
                raise AssertionError(f"unexpected pr list {argv}")
            return self._ok(self.pr_list)
        if argv[1:3] == ["api", "--paginate"]:
            match = re.fullmatch(rf"repos/{re.escape(REPO)}/commits/([0-9a-f]{{40}})/check-runs\?per_page=100",
                                 argv[3])
            if not match:
                raise AssertionError(f"unexpected gh api {argv}")
            sha = match.group(1)
            if sha in self.raw_check_pages:
                return subprocess.CompletedProcess(argv, 0, self.raw_check_pages[sha], "")
            runs = self.check_runs.get(sha, [])
            return self._ok({"total_count": len(runs), "check_runs": runs})
        if argv[1:3] == ["pr", "comment"]:
            if "comment" in self.fail:
                return subprocess.CompletedProcess(argv, 1, "", "fake comment failure\n")
            if "comment-closes" in self.fail:  # someone closed it in between
                self.views[int(argv[3])]["state"] = "CLOSED"
            return self._ok(None)
        if argv[1:3] == ["pr", "close"]:
            if "close" in self.fail:
                return subprocess.CompletedProcess(argv, 1, "", "fake close failure\n")
            self.views[int(argv[3])]["state"] = "CLOSED"
            return self._ok(None)
        raise AssertionError(f"unexpected gh call {argv}")

    @staticmethod
    def _opts(argv):
        opts = {}
        for index, item in enumerate(argv):
            if item.startswith("--") and index + 1 < len(argv) and not argv[index + 1].startswith("--"):
                opts[item] = argv[index + 1]
        return opts

    @staticmethod
    def _ok(data):
        return subprocess.CompletedProcess([], 0, "" if data is None else json.dumps(data), "")

    def gh_calls(self, *prefix):
        return [call for call in self.calls if call[0] == "gh" and call[1:1 + len(prefix)] == list(prefix)]

    def git_calls(self, sub):
        return [call for call in self.calls if call[0] == "git" and call[1:2] == [sub]]

    def checker_calls(self):
        return [call for call in self.calls if call[0] == sys.executable]


class LandTestBase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="land-", ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        shutil.copytree(Template.dir / "origin.git", self.tmp / "origin.git")
        shutil.copytree(Template.dir / "work", self.tmp / "work")
        self.bare = self.tmp / "origin.git"
        self.work = self.tmp / "work"
        self.sha = dict(Template.shas)
        self.slices = self.tmp / "slices"
        self.runner = FakeRunner(self.work, self.bare)
        self.set_origin(f"https://github.com/{REPO}.git")
        self.runner.views[7] = view(7, "feature/pr7", self.sha["pr7"])
        self.runner.pr_list = [self.list_entry(7, "feature/pr7", self.sha["pr7"])]
        self.runner.check_runs[self.sha["pr7"]] = green(self.sha["pr7"])
        self.record7 = self.write_record("KG-77", "feature/pr7", self.sha["pr7"])
        self.env = {"KITGUIDE_ROLE": "lead", "KITGUIDE_SLICES_ROOT": str(self.slices)}
        self.lock = self.work / ".git" / LOCK_NAME

    def set_origin(self, fetch, *push):
        """origin fetches from `fetch` and pushes to every `push` URL (none: git pushes to `fetch`)."""
        git(self.work, "remote", "set-url", "origin", fetch)
        subprocess.run(["git", "config", "--unset-all", "remote.origin.pushurl"], cwd=str(self.work), env=GIT_ENV,
                       capture_output=True)
        for url in push:
            git(self.work, "config", "--add", "remote.origin.pushurl", url)
        self.runner.remote_urls = [fetch, *push]

    @staticmethod
    def list_entry(number, head_ref, head_oid, draft=False, cross=False):
        return {"number": number, "headRefName": head_ref, "headRefOid": head_oid, "isDraft": draft,
                "isCrossRepository": cross, "createdAt": "2026-12-01T00:00:00Z"}

    def write_record(self, slice_id, branch, sha, **over):
        data = {"slice_id": slice_id, "branch": f"{branch} (worktree /tmp/{slice_id})", "stage": "tested",
                "candidate_sha": sha, "reviewed_sha": sha, "tested_sha": sha, "pushed_sha": None,
                "review_verdict": None,
                "review_findings": [{"base_sha": "0" * 40, "candidate_sha": sha, "verdict": "Approve",
                                     "verified": []}],
                "updated_at": "2026-12-01 23:58 CST"}
        data.update(over)
        path = self.slices / slice_id / "record.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        return path

    def update_record(self, path, **over):
        data = json.loads(path.read_text(encoding="utf-8"))
        data.update(over)
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    def land(self, *extra, pr=7, env=None, repo=REPO):
        argv = ["--pr", str(pr), *(["--repo", repo] if repo else []), *extra]
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = land.main(argv, runner=self.runner, env=self.env if env is None else env, cwd=str(self.work))
        self.output = out.getvalue() + err.getvalue()
        return code

    def build(self, trunk_files, head_files, head_ref="feature/pr7"):
        """New trunk commit (on base) and PR #7 head on top of it, both pushed to the bare origin."""
        scratch = self.tmp / "scratch"
        git(self.tmp, "clone", "-q", str(self.bare), "scratch")
        git(scratch, "checkout", "-q", "--detach", self.sha["base"])
        shas = []
        for label, files in (("trunk", trunk_files), ("head", head_files)):
            for name, text in files.items():
                if text is None:
                    git(scratch, "rm", "-q", name)
                else:
                    (scratch / name).parent.mkdir(parents=True, exist_ok=True)
                    (scratch / name).write_text(text, encoding="utf-8", newline="\n")
                    git(scratch, "add", name)
            git(scratch, "commit", "-q", "-m", label)
            shas.append(git(scratch, "rev-parse", "HEAD"))
        trunk, head = shas
        git(scratch, "push", "-q", "origin", f"{trunk}:refs/heads/{TRUNK}", f"+{head}:refs/pull/7/head")
        self.runner.views[7] = view(7, head_ref, head)
        self.runner.pr_list = [self.list_entry(7, head_ref, head)]
        self.runner.check_runs[head] = green(head)
        self.record7 = self.write_record("KG-77", head_ref, head)
        return trunk, head

    def trunk(self):
        return git(self.bare, "rev-parse", f"refs/heads/{TRUNK}")

    def private_refs(self):
        return git(self.work, "for-each-ref", "--format=%(refname) %(objectname)", "refs/kitguide-land")

    def assert_untouched(self, record_before=None):
        self.assertEqual(self.trunk(), self.sha["base"], self.output)
        self.assertEqual(self.runner.git_calls("push"), [])
        self.assertEqual(self.runner.gh_calls("pr", "comment"), [])
        self.assertEqual(self.runner.gh_calls("pr", "close"), [])
        self.assertFalse(self.lock.exists(), "lock left behind")
        self.assertEqual(self.private_refs(), "")
        if record_before is not None:
            self.assertEqual(self.record7.read_text(encoding="utf-8"), record_before)

    def assert_refused(self, rule, *phrases, extra=(), env=None):
        before = self.record7.read_text(encoding="utf-8")
        code = self.land(*extra, env=env)
        self.assertEqual(code, 1, self.output)
        self.assertIn(f"REFUSED [{rule}]", self.output)
        for phrase in phrases:
            self.assertIn(phrase, self.output)
        self.assert_untouched(before)


class HappyPathTests(LandTestBase):
    def test_lands_fast_forward_comments_closes_and_updates_record(self):
        code = self.land()
        self.assertEqual(code, 0, self.output)
        pr7 = self.sha["pr7"]
        self.assertEqual(self.trunk(), pr7)
        self.assertIn(f"LANDED #7 {pr7[:7]} -> {TRUNK}", self.output)
        comments = self.runner.gh_calls("pr", "comment")
        self.assertEqual(len(comments), 1)
        body = comments[0][comments[0].index("--body") + 1]
        self.assertIn(f"Landed on {TRUNK} as a fast-forward to {pr7} by Kitguide Lead", body)
        self.assertIn(f"review {pr7[:7]}", body)
        self.assertIn(f"https://github.com/{REPO}/actions/runs/100", body)
        self.assertEqual(len(self.runner.gh_calls("pr", "close")), 1)
        record = json.loads(self.record7.read_text(encoding="utf-8"))
        self.assertEqual(record["pushed_sha"], pr7)
        self.assertEqual(record["stage"], "pushed")
        self.assertEqual(record["landed_pr"], 7)
        self.assertRegex(record["updated_at"], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2} \S+$")
        self.assertEqual(record["slice_id"], "KG-77")  # other fields kept
        self.assertFalse(self.lock.exists())
        self.assertEqual(self.private_refs(), "")
        self.assertEqual(list(self.record7.parent.iterdir()), [self.record7])  # no temp file left
        # The working tree and its branch were not touched.
        self.assertEqual(git(self.work, "rev-parse", "HEAD"), self.sha["base"])
        self.assertEqual(git(self.work, "status", "--porcelain"), "")
        self.assertEqual(git(self.work, "rev-parse", "--abbrev-ref", "HEAD"), "main")

    def test_push_argv_is_exact_and_force_free(self):
        self.assertEqual(self.land(), 0, self.output)
        self.assertEqual(self.runner.git_calls("push"), [["git", "push", "origin", f"{self.sha['pr7']}:{TRUNK}"]])
        for call in self.runner.calls:
            if call[:3] == ["git", "update-ref", "-d"]:  # only ever this run's private fetch refs
                self.assertEqual(len(call), 4, call)
                self.assertRegex(call[3], r"^refs/kitguide-land/\d+/(trunk|pr)$")
                continue
            for item in call[1:]:
                self.assertFalse(item.startswith("--force") or item in ("-f", "--mirror", "--delete", "-d"),
                                 call)
            if call[:2] == ["git", "push"]:
                self.assertFalse(any(item.startswith("+") for item in call), call)

    def test_top_level_review_verdict_bound_to_head_approves(self):
        self.update_record(self.record7, review_findings=[], review_verdict="Approve")
        self.assertEqual(self.land(), 0, self.output)
        self.assertEqual(self.trunk(), self.sha["pr7"])

    def test_slice_dir_selects_the_record(self):
        self.write_record("KG-78", "feature/pr7", self.sha["pr7"])  # second match under slices-root
        self.assertEqual(self.land("--slice-dir", str(self.record7.parent)), 0, self.output)
        self.assertEqual(json.loads(self.record7.read_text(encoding="utf-8"))["stage"], "pushed")
        other = json.loads((self.slices / "KG-78" / "record.json").read_text(encoding="utf-8"))
        self.assertEqual(other["stage"], "tested")

    def test_slices_root_flag_overrides_env(self):
        env = {"KITGUIDE_ROLE": "lead", "KITGUIDE_SLICES_ROOT": str(self.tmp / "nowhere")}
        self.assertEqual(self.land("--slices-root", str(self.slices), env=env), 0, self.output)

    def test_dry_run_changes_nothing(self):
        before = self.record7.read_text(encoding="utf-8")
        code = self.land("--dry-run")
        self.assertEqual(code, 0, self.output)
        self.assertIn("DRY RUN", self.output)
        self.assertNotIn("LANDED", self.output)
        self.assertNotIn("R9", self.output)
        self.assertEqual(len(self.runner.gh_calls("pr", "view")), 2)  # one sample: pr and labels, no final gate
        self.assert_untouched(before)

    def test_dry_run_runs_every_check_and_reports_each_refusal(self):
        before = self.record7.read_text(encoding="utf-8")
        self.runner.views[7]["isDraft"] = True
        self.runner.check_runs[self.sha["pr7"]][0]["conclusion"] = "failure"
        code = self.land("--dry-run", env={"KITGUIDE_SLICES_ROOT": str(self.slices)})
        self.assertEqual(code, 1, self.output)
        for rule in ("R1", "R3", "R5"):
            self.assertIn(f"REFUSED [{rule}", self.output)
        self.assertNotIn("REFUSED [R4", self.output)
        self.assertEqual(len(self.runner.git_calls("fetch")), 2)  # R7 still ran
        self.assert_untouched(before)


class RoleAndLockTests(LandTestBase):
    def test_r1_role_missing_or_wrong(self):
        for env in ({"KITGUIDE_SLICES_ROOT": str(self.slices)},
                    {"KITGUIDE_ROLE": "writer", "KITGUIDE_SLICES_ROOT": str(self.slices)},
                    {"KITGUIDE_ROLE": "Lead", "KITGUIDE_SLICES_ROOT": str(self.slices)}):
            with self.subTest(env=env):
                self.runner.calls.clear()
                self.assert_refused("R1", "KITGUIDE_ROLE", env=env)
                self.assertEqual(self.runner.gh_calls(), [])

    def test_r2_existing_lock_refuses_and_is_left_for_the_operator(self):
        self.lock.write_text("someone else\n", encoding="utf-8")
        before = self.record7.read_text(encoding="utf-8")
        self.assertEqual(self.land(), 1, self.output)
        self.assertIn("REFUSED [R2", self.output)
        self.assertIn(LOCK_NAME, self.output)
        self.assertTrue(self.lock.exists())
        self.assertEqual(self.trunk(), self.sha["base"])
        self.assertEqual(self.record7.read_text(encoding="utf-8"), before)
        self.assertEqual(self.runner.git_calls("push"), [])

    def test_dry_run_honours_an_existing_lock_without_creating_one(self):
        self.lock.write_text("someone else\n", encoding="utf-8")
        self.assertEqual(self.land("--dry-run"), 1, self.output)
        self.assertIn("REFUSED [R2", self.output)
        self.assertTrue(self.lock.exists())

    def test_lock_removed_after_refusal(self):
        self.update_record(self.record7, stage="blocked")
        self.assert_refused("R4", "blocked")
        self.assertFalse(self.lock.exists())


class PullRequestStateTests(LandTestBase):
    def test_r3_refusals(self):
        cases = {"closed": {"state": "CLOSED"}, "merged": {"state": "MERGED"}, "draft": {"isDraft": True},
                 "base": {"baseRefName": "main"}, "fork": {"isCrossRepository": True}}
        for label, over in cases.items():
            with self.subTest(label):
                self.runner.views[7] = view(7, "feature/pr7", self.sha["pr7"], **over)
                self.assert_refused("R3")

    def test_r3_typo_trunk_is_a_legal_name_but_no_pr_targets_it(self):
        self.assert_refused("R3", f"not {TRUNK}-x", extra=("--trunk", f"{TRUNK}-x"))
        self.assertEqual(self.runner.gh_calls("pr", "list"), [])


class RecordTests(LandTestBase):
    def test_r4_stale_reviewed_sha_after_pr_head_moved(self):
        moved = self.sha["pr7moved"]
        self.runner.views[7]["headRefOid"] = moved
        self.runner.check_runs[moved] = green(moved)
        self.assert_refused("R4", "reviewed_sha")

    def test_r4_missing_tested_sha(self):
        data = json.loads(self.record7.read_text(encoding="utf-8"))
        del data["tested_sha"]
        self.record7.write_text(json.dumps(data), encoding="utf-8")
        self.assert_refused("R4", "tested_sha")

    def test_r4_null_values(self):
        for field in ("reviewed_sha", "tested_sha"):
            with self.subTest(field):
                self.record7 = self.write_record("KG-77", "feature/pr7", self.sha["pr7"], **{field: None})
                self.assert_refused("R4", field)

    def test_r4_wrong_types(self):
        cases = [{"reviewed_sha": 7}, {"tested_sha": ["x"]}, {"review_findings": {"verdict": "Approve"}},
                 {"review_findings": ["Approve"]}, {"branch": 7}]
        for over in cases:
            with self.subTest(over=over):
                self.record7 = self.write_record("KG-77", "feature/pr7", self.sha["pr7"])
                self.update_record(self.record7, **over)
                self.assert_refused("R4")

    def test_r4_request_changes(self):
        sha = self.sha["pr7"]
        self.record7 = self.write_record("KG-77", "feature/pr7", sha, review_findings=[
            {"candidate_sha": sha, "verdict": "Request changes"}])
        self.assert_refused("R4", "Request changes")

    def test_r4_later_request_changes_beats_earlier_approve(self):
        sha = self.sha["pr7"]
        self.record7 = self.write_record("KG-77", "feature/pr7", sha, review_findings=[
            {"candidate_sha": sha, "verdict": "Approve"}, {"candidate_sha": sha, "verdict": "Request changes"}])
        self.assert_refused("R4", "Request changes")

    def test_r4_later_request_changes_beats_top_level_approve(self):
        sha = self.sha["pr7"]
        self.record7 = self.write_record("KG-77", "feature/pr7", sha, review_verdict="Approve", review_findings=[
            {"candidate_sha": sha, "verdict": "Request changes"}])
        self.assert_refused("R4", "Request changes")

    def test_r4_approve_for_another_sha_or_wrong_spelling(self):
        sha = self.sha["pr7"]
        for findings in ([{"candidate_sha": self.sha["pr5"], "verdict": "Approve"}],
                         [{"candidate_sha": sha, "verdict": "approve"}],
                         [{"candidate_sha": sha, "verdict": "Approved"}],
                         [{"candidate_sha": sha, "verdict": None}],
                         []):
            with self.subTest(findings=findings):
                self.record7 = self.write_record("KG-77", "feature/pr7", sha, review_findings=findings)
                self.assert_refused("R4", "Approve")

    def test_r4_uppercase_record_shas_compare_equal(self):
        sha = self.sha["pr7"]
        self.record7 = self.write_record("KG-77", "feature/pr7", sha, reviewed_sha=sha.upper(),
                                         tested_sha=sha.upper())
        self.assertEqual(self.land(), 0, self.output)

    def test_r4_short_sha_refused(self):
        self.record7 = self.write_record("KG-77", "feature/pr7", self.sha["pr7"],
                                         reviewed_sha=self.sha["pr7"][:12])
        self.assert_refused("R4", "reviewed_sha")

    def test_r4_blocked_stage(self):
        self.update_record(self.record7, stage="blocked")
        self.assert_refused("R4", "blocked")

    def test_r4_record_already_pushed_at_head_refuses_a_retry(self):
        for pushed in (self.sha["pr7"], self.sha["pr7"].upper()):
            with self.subTest(pushed=pushed):
                self.update_record(self.record7, stage="pushed", pushed_sha=pushed, landed_pr=7)
                self.assert_refused("R4", f"already landed as {self.sha['pr7'][:7]}", "close it by hand")

    def test_r4_pushed_stage_for_another_sha_does_not_block(self):
        self.update_record(self.record7, stage="pushed", pushed_sha=self.sha["pr5"])
        self.assertEqual(self.land(), 0, self.output)
        self.assertEqual(self.trunk(), self.sha["pr7"])

    def test_r4_two_records_match(self):
        self.write_record("KG-78", "feature/pr7", self.sha["pr7"])
        self.assert_refused("R4", "KG-77", "KG-78", "--slice-dir")

    def test_r4_no_record_matches(self):
        self.update_record(self.record7, branch="feature/other")
        self.assert_refused("R4", "feature/pr7")

    def test_r4_slice_dir_with_another_branch_refused(self):
        other = self.write_record("KG-80", "feature/other", self.sha["pr7"])
        self.assert_refused("R4", "feature/other", extra=("--slice-dir", str(other.parent)))

    def test_unreadable_unrelated_record_is_ignored(self):
        broken = self.slices / "KG-99" / "record.json"
        broken.parent.mkdir(parents=True)
        broken.write_text("{not json", encoding="utf-8")
        self.assertEqual(self.land(), 0, self.output)


class CheckRunTests(LandTestBase):
    def set_runs(self, runs):
        self.runner.check_runs[self.sha["pr7"]] = runs

    def test_r5_zero_check_runs(self):
        self.set_runs([])
        self.assert_refused("R5", "no check runs")

    def test_r5_required_missing(self):
        self.set_runs([run_entry(100, "windows")])
        self.assert_refused("R5", "lane-ownership")

    def test_r5_required_failed_or_running(self):
        for over in ({"conclusion": "failure"}, {"status": "in_progress", "conclusion": None},
                     {"conclusion": "skipped"}, {"conclusion": "neutral"}):
            with self.subTest(over=over):
                runs = green(self.sha["pr7"])
                runs[1].update(over)
                self.set_runs(runs)
                self.assert_refused("R5", "lane-ownership")

    def test_r5_old_failure_superseded_by_later_success_passes(self):
        self.set_runs([run_entry(90, "windows", conclusion="failure"), *green(self.sha["pr7"])])
        self.assertEqual(self.land(), 0, self.output)

    def test_r5_later_failure_after_earlier_success_refuses(self):
        self.set_runs([*green(self.sha["pr7"]), run_entry(200, "windows", conclusion="failure")])
        self.assert_refused("R5", "windows")

    def test_r5_order_in_response_does_not_matter(self):
        self.set_runs([run_entry(200, "windows", conclusion="failure"), *green(self.sha["pr7"])])
        self.assert_refused("R5", "windows")

    def test_r5_non_required_failing_or_unfinished_refuses(self):
        for conclusion in ("failure", "cancelled", "timed_out", "action_required", "startup_failure", "stale"):
            with self.subTest(conclusion):
                self.set_runs([*green(self.sha["pr7"]), run_entry(300, "lint", conclusion=conclusion)])
                self.assert_refused("R5", "lint")
        with self.subTest("queued"):
            self.set_runs([*green(self.sha["pr7"]), run_entry(300, "lint", status="queued", conclusion=None)])
            self.assert_refused("R5", "lint")

    def test_r5_non_required_skipped_neutral_success_pass(self):
        self.set_runs([*green(self.sha["pr7"]), run_entry(300, "a", conclusion="skipped"),
                       run_entry(301, "b", conclusion="neutral"), run_entry(302, "c")])
        self.assertEqual(self.land(), 0, self.output)

    def test_r5_paginated_pages_are_combined(self):
        sha = self.sha["pr7"]
        runs = green(sha)
        page1 = json.dumps({"total_count": 3, "check_runs": [runs[0]]})
        page2 = json.dumps({"total_count": 3, "check_runs": [runs[1], run_entry(50, "windows", conclusion="failure")]})
        self.runner.raw_check_pages[sha] = page1 + "\n" + page2
        self.assertEqual(self.land("--dry-run"), 0, self.output)
        self.runner.raw_check_pages[sha] = "[" + page1 + "," + page2 + "]"  # gh --slurp shape
        self.assertEqual(self.land("--dry-run"), 0, self.output)

    def test_r5_malformed_check_runs_is_a_tool_error(self):
        self.runner.raw_check_pages[self.sha["pr7"]] = "{not json"
        self.assertEqual(self.land(), 2, self.output)
        self.assert_untouched()

    def test_r5_require_flag_overrides_required_names(self):
        self.set_runs([run_entry(100, "windows")])
        self.assertEqual(self.land("--require", "windows"), 0, self.output)

    def test_r5_repeated_require_flags_all_required(self):
        self.assert_refused("R5", "extra-check", extra=("--require", "windows", "--require", "extra-check"))


class FifoTests(LandTestBase):
    def add_pr(self, number, key, ready=True, draft=False, record=True):
        sha = self.sha[key]
        ref = f"feature/{key}"
        self.runner.views[number] = view(number, ref, sha, isDraft=draft)
        self.runner.pr_list.append(self.list_entry(number, ref, sha, draft=draft))
        self.runner.pr_list.sort(key=lambda item: -item["number"])  # land.py must sort itself
        self.runner.check_runs[sha] = green(sha, start=500 + number)
        if not ready:
            self.runner.check_runs[sha][0]["conclusion"] = "failure"
        if record:
            self.write_record(f"KG-{number}", ref, sha)

    def test_r6_older_ready_pr_blocks(self):
        self.add_pr(5, "pr5")
        self.assert_refused("R6", "land #5 first")

    def test_r6_older_not_ready_does_not_block(self):
        for label, kwargs in (("ci red", {"ready": False}), ("no record", {"record": False}),
                              ("draft", {"draft": True})):
            with self.subTest(label):
                self.setUp()
                self.add_pr(5, "pr5", **kwargs)
                self.assertEqual(self.land("--dry-run"), 0, self.output)

    def test_r6_older_with_request_changes_does_not_block(self):
        self.add_pr(5, "pr5")
        self.update_record(self.slices / "KG-5" / "record.json",
                           review_findings=[{"candidate_sha": self.sha["pr5"], "verdict": "Request changes"}])
        self.assertEqual(self.land(), 0, self.output)

    def test_r6_listing_at_the_cap_refuses_even_if_none_is_ready(self):
        self.runner.pr_list = [self.list_entry(number, f"feature/n{number}", f"{number:040x}", draft=True)
                               for number in range(1000, 2000)]
        self.assertEqual(len(self.runner.pr_list), land.FIFO_LIMIT)
        self.assert_refused("R6", "FIFO listing hit the 1000-PR cap")
        lists = self.runner.gh_calls("pr", "list")
        self.assertEqual(lists[0][lists[0].index("--limit") + 1], "1000")

    def test_r6_listing_below_the_cap_lands(self):
        self.runner.pr_list += [self.list_entry(number, f"feature/n{number}", f"{number:040x}", draft=True)
                                for number in range(1000, 1998)]
        self.assertEqual(len(self.runner.pr_list), land.FIFO_LIMIT - 1)
        self.assertEqual(self.land(), 0, self.output)

    def test_r6_newer_ready_pr_never_blocks(self):
        self.add_pr(9, "pr9")
        self.assertEqual(self.land(), 0, self.output)
        self.assertEqual(self.trunk(), self.sha["pr7"])


class FastForwardTests(LandTestBase):
    def test_r7_trunk_advanced_is_not_a_fast_forward(self):
        git(self.bare, "update-ref", f"refs/heads/{TRUNK}", self.sha["advance"])
        before = self.record7.read_text(encoding="utf-8")
        self.assertEqual(self.land(), 1, self.output)
        self.assertIn("REFUSED [R7", self.output)
        self.assertIn(f"rebase onto origin/{TRUNK}, then fresh review+CI on the new SHA", self.output)
        self.assertEqual(self.trunk(), self.sha["advance"])
        self.assertEqual(self.runner.git_calls("push"), [])
        self.assertEqual(self.record7.read_text(encoding="utf-8"), before)
        self.assertFalse(self.lock.exists())

    def test_r7_trunk_already_at_the_head_refuses(self):
        git(self.bare, "update-ref", f"refs/heads/{TRUNK}", self.sha["pr7"])
        before = self.record7.read_text(encoding="utf-8")
        self.assertEqual(self.land(), 1, self.output)
        self.assertIn(f"REFUSED [R7] already landed on {TRUNK} as {self.sha['pr7'][:7]}", self.output)
        self.assertNotIn("LANDED", self.output)
        self.assertEqual(self.runner.git_calls("push"), [])
        self.assertEqual(self.runner.gh_calls("pr", "comment"), [])
        self.assertEqual(self.runner.gh_calls("pr", "close"), [])
        self.assertEqual(self.record7.read_text(encoding="utf-8"), before)
        self.assertFalse(self.lock.exists())

    def test_retry_after_close_failure_refuses_and_does_not_push_again(self):
        self.runner.fail.add("close")
        self.assertEqual(self.land(), 3, self.output)
        self.runner.calls.clear()
        self.assertEqual(self.land(), 1, self.output)
        self.assertIn("REFUSED [R4] ", self.output)
        self.assertIn(f"already landed as {self.sha['pr7'][:7]}", self.output)
        self.assertNotIn("LANDED", self.output)
        self.assertEqual(self.runner.git_calls("push"), [])
        self.assertEqual(self.runner.gh_calls("pr", "comment"), [])

    def test_r7_pr_moved_after_view(self):
        git(self.bare, "update-ref", "refs/pull/7/head", self.sha["pr7moved"])
        self.assert_refused("R7", "moved")

    def test_push_rejected_is_reported_without_retry(self):
        self.runner.fail.add("push-reject")
        before = self.record7.read_text(encoding="utf-8")
        self.assertEqual(self.land(), 1, self.output)
        self.assertIn("fake rejection", self.output)
        self.assertEqual(len(self.runner.git_calls("push")), 1)
        self.assertEqual(self.trunk(), self.sha["base"])
        self.assertEqual(self.record7.read_text(encoding="utf-8"), before)
        self.assertEqual(self.runner.gh_calls("pr", "comment"), [])
        self.assertFalse(self.lock.exists())

    def test_remote_not_at_sha_after_push_fails_loudly(self):
        self.runner.fail.add("push-swallow")
        before = self.record7.read_text(encoding="utf-8")
        self.assertEqual(self.land(), 1, self.output)
        self.assertIn("ls-remote", self.output)
        self.assertEqual(self.record7.read_text(encoding="utf-8"), before)
        self.assertEqual(self.runner.gh_calls("pr", "comment"), [])


class LinearHistoryTests(LandTestBase):
    """R7 refuses any merge commit in trunk..head, so a fast-forward can never put one on the trunk."""

    def scratch(self):
        scratch = self.tmp / "scratch"
        git(self.tmp, "clone", "-q", str(self.bare), "scratch")
        git(scratch, "checkout", "-q", "--detach", self.sha["base"])
        return scratch

    @staticmethod
    def on_top(scratch, start, *names):
        """Linear commits on `start`, one per file name; returns their SHAs."""
        git(scratch, "checkout", "-q", "--detach", start)
        return [commit(scratch, name, f"{name}\n") for name in names]

    def publish(self, scratch, trunk, head):
        """Put the trunk and PR #7 head on origin and make PR #7 otherwise ready to land."""
        git(scratch, "push", "-q", "origin", f"+{trunk}:refs/heads/{TRUNK}", f"+{head}:refs/pull/7/head")
        self.runner.views[7] = view(7, "feature/pr7", head)
        self.runner.pr_list = [self.list_entry(7, "feature/pr7", head)]
        self.runner.check_runs[head] = green(head)
        self.record7 = self.write_record("KG-77", "feature/pr7", head)

    def assert_r7_refused(self, trunk, *phrases):
        before = self.record7.read_text(encoding="utf-8")
        for extra in ((), ("--dry-run",)):
            with self.subTest(extra=extra):
                self.runner.calls.clear()
                self.assertEqual(self.land(*extra), 1, self.output)
                self.assertIn("REFUSED [R7] ", self.output)
                for phrase in phrases:
                    self.assertIn(phrase, self.output)
                self.assertNotIn("LANDED", self.output)
                self.assertEqual(self.trunk(), trunk)
                self.assertEqual(self.runner.git_calls("push"), [])
                self.assertEqual(self.runner.gh_calls("pr", "comment"), [])
                self.assertEqual(self.runner.gh_calls("pr", "close"), [])
                self.assertEqual(self.record7.read_text(encoding="utf-8"), before)
                self.assertFalse(self.lock.exists())
                self.assertEqual(self.private_refs(), "")

    def merged_trunk(self, scratch):
        """Trunk base -> t1; the PR branches from base, then merges the trunk into itself (head = the merge)."""
        (trunk,) = self.on_top(scratch, self.sha["base"], "t1.txt")
        (work,) = self.on_top(scratch, self.sha["base"], "p1.txt")
        git(scratch, "merge", "-q", "--no-ff", "--no-edit", trunk)
        return trunk, work, git(scratch, "rev-parse", "HEAD")

    def test_head_that_merged_the_trunk_is_refused_without_a_push(self):
        scratch = self.scratch()
        trunk, _, merge = self.merged_trunk(scratch)
        self.publish(scratch, trunk, merge)
        self.assertEqual(git(self.bare, "merge-base", "--is-ancestor", trunk, merge), "")  # it is a fast-forward
        self.assert_r7_refused(trunk, f"PR #7 contains merge commit(s) ({merge[:7]}): rebase onto {TRUNK} so the "
                                      "history stays linear")

    def test_merge_buried_mid_range_is_refused(self):
        scratch = self.scratch()
        trunk, _, merge = self.merged_trunk(scratch)
        head = self.on_top(scratch, merge, "p2.txt", "p3.txt")[-1]
        self.publish(scratch, trunk, head)
        self.assert_r7_refused(trunk, f"contains merge commit(s) ({merge[:7]})")

    def test_octopus_merge_is_refused(self):
        scratch = self.scratch()
        tips = [self.on_top(scratch, self.sha["base"], f"o{n}.txt")[0] for n in range(3)]
        git(scratch, "checkout", "-q", "--detach", tips[0])
        git(scratch, "merge", "-q", "--no-edit", tips[1], tips[2])
        octopus = git(scratch, "rev-parse", "HEAD")
        self.assertEqual(len(git(scratch, "rev-list", "--parents", "-n", "1", octopus).split()), 4)
        self.publish(scratch, self.sha["base"], octopus)
        self.assert_r7_refused(self.sha["base"], f"contains merge commit(s) ({octopus[:7]})")

    def test_a_local_replace_ref_cannot_hide_a_merge(self):
        scratch = self.scratch()
        trunk, _, merge = self.merged_trunk(scratch)
        self.publish(scratch, trunk, merge)
        git(self.work, "fetch", "-q", str(self.bare), "refs/pull/7/head:refs/kg/merge")
        git(self.work, "replace", "--graft", merge, trunk)  # locally, the merge now has one parent
        self.assertEqual(git(self.work, "rev-list", "--merges", f"{trunk}..{merge}"), "")
        self.assert_r7_refused(trunk, f"contains merge commit(s) ({merge[:7]})")

    def test_merge_list_failure_refuses(self):
        self.runner.fail.add("rev-list")
        self.assert_r7_refused(self.sha["base"], "cannot list the merge commits", "fake rev-list failure")

    def test_linear_multi_commit_pr_lands(self):
        scratch = self.scratch()
        head = self.on_top(scratch, self.sha["base"], "l1.txt", "l2.txt", "l3.txt")[-1]
        self.publish(scratch, self.sha["base"], head)
        self.assertEqual(self.land(), 0, self.output)
        self.assertEqual(self.trunk(), head)
        self.assertEqual(len([call for call in self.runner.calls if "rev-list" in call and "--merges" in call]), 2,
                         "the merge check runs in the first sample and again in the final gate")

    def test_unrelated_history_is_not_a_fast_forward(self):
        scratch = self.scratch()
        git(scratch, "checkout", "-q", "--orphan", "unrelated")
        git(scratch, "rm", "-rq", "--cached", ".")
        orphan = commit(scratch, "orphan.txt", "orphan\n")
        self.assertEqual(git(scratch, "rev-list", "--count", orphan), "1")  # a root commit
        self.publish(scratch, self.sha["base"], orphan)
        self.assert_r7_refused(self.sha["base"], f"{orphan[:12]} is not a fast-forward of origin/{TRUNK}")

    def test_head_behind_the_trunk_is_not_a_fast_forward(self):
        scratch = self.scratch()
        (trunk,) = self.on_top(scratch, self.sha["pr7"], "after.txt")  # the range trunk..head is empty
        self.publish(scratch, trunk, self.sha["pr7"])
        self.assertEqual(git(scratch, "rev-list", f"{trunk}..{self.sha['pr7']}"), "")
        self.assert_r7_refused(trunk, f"{self.sha['pr7'][:12]} is not a fast-forward of origin/{TRUNK}")


class OriginUrlTests(LandTestBase):
    def assert_origin_refused(self, *phrases, extra=(), secret=None):
        before = self.record7.read_text(encoding="utf-8")
        self.assertEqual(self.land(*extra), 2, self.output)
        self.assertIn("ERROR: origin must fetch from and push to", self.output)
        for phrase in phrases:
            self.assertIn(phrase, self.output)
        for raw in ("://", "git@", "github.com") + ((secret,) if secret else ()):
            self.assertNotIn(raw, self.output)  # only owner/name is ever printed, never a URL or token
        self.assertEqual(self.runner.git_calls("fetch"), [])
        self.assertEqual([call for call in self.runner.calls if call[0] == "gh"], [])
        self.assert_untouched(before)

    def assert_lands(self, repo=REPO):
        self.assertEqual(self.land(repo=repo), 0, self.output)
        self.assertEqual(self.trunk(), self.sha["pr7"])
        self.assertEqual(len(self.runner.git_calls("push")), 1)

    def test_push_url_to_a_fork_refuses_before_any_fetch_or_push(self):
        self.set_origin(f"https://github.com/{REPO}.git", "https://github.com/other/fork.git")
        for extra in ((), ("--dry-run",)):
            with self.subTest(extra=extra):
                self.runner.calls.clear()
                self.assert_origin_refused(f"fetch URL is {REPO} and its push URL is other/fork", extra=extra)

    def test_a_second_push_url_to_a_fork_refuses(self):
        self.set_origin(f"git@github.com:{REPO}.git", f"git@github.com:{REPO}.git", "git@github.com:other/fork.git")
        self.assert_origin_refused(f"push URL is {REPO}, other/fork")

    def test_push_insteadof_to_a_fork_refuses(self):
        git(self.work, "config", "url.https://github.com/other/fork.git.pushInsteadOf",
            f"https://github.com/{REPO}.git")
        self.assert_origin_refused("push URL is other/fork")

    def test_fetch_url_of_another_repo_refuses(self):
        self.set_origin("https://github.com/other/fork.git", f"https://github.com/{REPO}.git")
        self.assert_origin_refused(f"fetch URL is other/fork and its push URL is {REPO}")

    def test_unparseable_or_tokened_urls_print_no_secret(self):
        token = "ghp_" + "S3cr3t" * 6
        self.set_origin(f"https://x-access-token:{token}@gitlab.com/{REPO}.git")
        self.assert_origin_refused("fetch URL is unparseable and its push URL is unparseable", secret=token)
        self.runner.calls.clear()
        self.set_origin(f"https://github.com/{REPO}.git", f"https://x-access-token:{token}@github.com/other/fork.git")
        self.assert_origin_refused("push URL is other/fork", secret=token)

    def test_ssh_fetch_and_https_push_for_the_same_repo_land(self):
        self.set_origin(f"ssh://git@github.com/{REPO}.git", f"https://github.com/{REPO}.git")
        self.assert_lands()

    def test_https_fetch_and_scp_push_differing_only_in_case_land(self):
        self.set_origin("https://github.com/RuneOps/Demo", f"git@github.com:{REPO}.git")
        self.assert_lands()

    def test_matching_fetch_and_push_urls_land(self):
        self.set_origin(f"https://github.com/{REPO}.git", f"https://github.com/{REPO}.git")
        self.assert_lands()

    def test_default_repo_comes_from_the_fetch_url(self):
        self.set_origin(f"git@github.com:{REPO}.git")
        self.assert_lands(repo=None)


class AfterLandingTests(LandTestBase):
    def test_comment_failure_exits_3_after_landing_and_record_update(self):
        self.runner.fail.add("comment")
        self.assertEqual(self.land(), 3, self.output)
        self.assertEqual(self.trunk(), self.sha["pr7"])
        self.assertEqual(json.loads(self.record7.read_text(encoding="utf-8"))["stage"], "pushed")
        self.assertIn("fake comment failure", self.output)
        self.assertEqual(len(self.runner.gh_calls("pr", "close")), 1)  # close still attempted
        self.assertIn(f"LANDED #7 {self.sha['pr7'][:7]} -> {TRUNK}", self.output)

    def test_close_failure_exits_3(self):
        self.runner.fail.add("close")
        self.assertEqual(self.land(), 3, self.output)
        self.assertEqual(self.trunk(), self.sha["pr7"])
        self.assertEqual(json.loads(self.record7.read_text(encoding="utf-8"))["pushed_sha"], self.sha["pr7"])
        self.assertFalse(self.lock.exists())

    def test_already_closed_pr_is_not_closed_again(self):
        self.runner.fail.add("comment-closes")
        self.assertEqual(self.land(), 0, self.output)
        self.assertEqual(self.runner.gh_calls("pr", "close"), [])


class LaneCheckTests(LandTestBase):
    def stub_line(self, tag):
        lines = [line for line in self.output.splitlines() if line.startswith(f"STUB {tag} ")]
        self.assertEqual(len(lines), 1, self.output)
        return json.loads(lines[0][len(f"STUB {tag} "):])

    def test_r8_runs_the_trunk_checker_isolated_with_exact_flags_and_labels(self):
        self.runner.labels[7] = ["paired-contract", "docs"]
        self.assertEqual(self.land(), 0, self.output)
        self.assertEqual(self.trunk(), self.sha["pr7"])
        self.assertIn("R8 ok", self.output)
        argv = self.stub_line("ARGV")
        event = argv[-1]
        self.assertEqual(argv[:2], ["--repo", argv[1]])
        self.assertTrue(os.path.samefile(argv[1], self.work))
        self.assertEqual(argv[2:], ["--base", self.sha["base"], "--head", self.sha["pr7"], "--head-ref", "feature/pr7",
                                    "--head-repo", REPO, "--base-repo", REPO, "--event-path", event])
        self.assertEqual(self.stub_line("LABELS"), ["paired-contract", "docs"])
        self.assertEqual(self.stub_line("FLAGS"), [1, 1])  # -I and -B
        script = self.stub_line("FILE")
        self.assertEqual(os.path.dirname(script), os.path.dirname(event))
        calls = self.runner.checker_calls()
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][:4], [sys.executable, "-I", "-B", script])
        self.assertEqual(self.runner.timeouts, [(calls[0], 120)])
        self.assertFalse(os.path.exists(os.path.dirname(script)), "temp dir left behind")
        # pr and labels before the lane check, both again at the final gate, state+head before closing
        self.assertEqual(len(self.runner.gh_calls("pr", "view")), 5)

    def test_r8_checker_failure_refuses_with_its_output(self):
        for code in (1, 2):
            with self.subTest(code=code):
                self.runner.labels[7] = [f"stub-exit-{code}"]
                self.assert_refused("R8", f"exited {code}", 'STUB LABELS ["stub-exit-', "STUB ARGV ")
                self.assertFalse(os.path.exists(os.path.dirname(self.stub_line("FILE"))))

    def test_r8_uses_the_trunk_copy_not_the_pr_copy(self):
        failing = "import sys\nprint('TRUNK COPY SAYS NO')\nsys.exit(1)\n"
        trunk, head = self.build({CHECKER: failing}, {CHECKER: STUB_CHECKER, "pr.txt": "pr\n"})
        self.assertEqual(self.land(), 1, self.output)
        self.assertIn("REFUSED [R8", self.output)
        self.assertIn("TRUNK COPY SAYS NO", self.output)
        self.assertEqual(self.trunk(), trunk)
        self.assertEqual(self.runner.git_calls("push"), [])
        self.assertIn(["git", "show", f"{trunk}:{CHECKER}"], self.runner.calls)
        self.assertFalse(self.lock.exists())

    def test_r8_trunk_without_checker_refuses(self):
        trunk, head = self.build({CHECKER: None}, {"pr.txt": "pr\n"})
        self.assertEqual(self.land(), 1, self.output)
        self.assertIn(f"REFUSED [R8] trunk has no {CHECKER}; land KG-03a first", self.output)
        self.assertEqual(self.trunk(), trunk)
        self.assertEqual(self.runner.checker_calls(), [])
        self.assertEqual(self.runner.git_calls("push"), [])

    def test_r8_labels_unreadable_refuses(self):
        self.runner.fail.add("labels")
        self.assert_refused("R8", "fake labels failure")
        self.assertEqual(self.runner.checker_calls(), [])

    def test_r8_timeout_refuses_and_cleans_up(self):
        self.runner.fail.add("lane-timeout")
        self.assert_refused("R8", "did not finish within 120 s")
        script = self.runner.checker_calls()[0][3]
        self.assertFalse(os.path.exists(os.path.dirname(script)))

    def test_r8_dry_run_runs_it(self):
        self.assertEqual(self.land("--dry-run"), 0, self.output)
        self.assertIn("R8 ok", self.output)
        self.runner.labels[7] = ["stub-exit-1"]
        self.assertEqual(self.land("--dry-run"), 1, self.output)
        self.assertIn("REFUSED [R8", self.output)
        self.assert_untouched()

    def test_r8_runs_only_for_the_landing_pr(self):
        for number, key in ((5, "pr5"), (9, "pr9")):
            self.runner.views[number] = view(number, f"feature/{key}", self.sha[key])
            self.runner.pr_list.append(self.list_entry(number, f"feature/{key}", self.sha[key]))
            self.runner.labels[number] = ["stub-exit-1"]
        self.runner.check_runs[self.sha["pr5"]] = green(self.sha["pr5"])  # no record: not ready
        self.assertEqual(self.land(), 0, self.output)
        self.assertEqual(len(self.runner.checker_calls()), 1)
        labels = [call for call in self.runner.gh_calls("pr", "view") if "labels" in call]
        self.assertEqual([call[3] for call in labels], ["7", "7"])  # first sample and final gate

    def test_r8_with_the_real_lane_checker(self):
        real, lanes = ROOT / CHECKER, ROOT / "lanes.toml"
        if not (real.is_file() and lanes.is_file()):
            self.skipTest(f"{CHECKER} and lanes.toml are not in this checkout yet (KG-03a)")
        files = {CHECKER: real.read_text(encoding="utf-8"), "lanes.toml": lanes.read_text(encoding="utf-8")}
        for head_ref, expected in (("rails/r8-probe", 0), ("lane/app/r8-probe", 1)):
            with self.subTest(head_ref=head_ref):
                self.setUp()
                trunk, head = self.build(files, {"tools/ci/r8-probe.txt": "probe\n"}, head_ref=head_ref)
                self.assertEqual(self.land(), expected, self.output)
                self.assertEqual(self.trunk(), head if expected == 0 else trunk)
                self.assertIn("R8 ok" if expected == 0 else "REFUSED [R8] the lane check from trunk", self.output)
                if expected:
                    self.assertIn("exited 1", self.output)  # a policy failure, not a checker error


class FinalGateTests(LandTestBase):
    """R9: an input changes while the slow lane check runs; the final gate refuses and nothing is pushed."""

    def during_lane_check(self, action):
        self.runner.on(lambda argv: argv[0] == sys.executable, lambda argv: action())

    def assert_r9(self, *fields, trunk=None):
        code = self.land()
        self.assertEqual(code, 1, self.output)
        self.assertEqual(len(self.runner.checker_calls()), 1, "the change must happen during the lane check")
        self.assertEqual(self.runner.hooks, [], "the change never happened")
        match = re.search(r"REFUSED \[R9\] changed during the checks: (.*?); nothing pushed; run again", self.output)
        self.assertIsNotNone(match, self.output)
        self.assertEqual(set(match.group(1).split(", ")), set(fields), self.output)
        self.assertNotIn("R9 ok", self.output)
        self.assertEqual(self.runner.git_calls("push"), [])
        self.assertEqual(self.trunk(), trunk or self.sha["base"])
        self.assertEqual(self.runner.gh_calls("pr", "comment"), [])
        self.assertEqual(self.runner.gh_calls("pr", "close"), [])
        self.assertFalse(self.lock.exists())
        self.assertEqual(self.private_refs(), "")

    def test_pr_head_moves(self):
        moved = self.sha["pr7moved"]

        def move():
            self.runner.views[7]["headRefOid"] = moved
            git(self.bare, "update-ref", "refs/pull/7/head", moved)
            self.runner.check_runs[moved] = green(moved, start=700)
        self.during_lane_check(move)
        self.assert_r9("head", "record_path", "record", "ci_urls")
        self.assertIn("now REFUSED [R4]", self.output)  # the record does not cover the new head

    def test_labels_change(self):
        self.runner.labels[7] = ["docs"]
        self.during_lane_check(lambda: self.runner.labels.__setitem__(7, ["docs", "paired-contract"]))
        self.assert_r9("labels")
        self.assertIn('STUB LABELS ["docs"]', self.output)  # the check ran with the first sample

    def test_trunk_advances_and_still_fast_forwards(self):
        t1, head = self.build({"t1.txt": "t1\n"}, {"h.txt": "h\n"})
        git(self.bare, "update-ref", f"refs/heads/{TRUNK}", self.sha["base"])  # PR stacked on what lands next
        self.during_lane_check(lambda: git(self.bare, "update-ref", f"refs/heads/{TRUNK}", t1))
        self.assert_r9("trunk_sha", trunk=t1)

    def test_trunk_advances_past_the_pr(self):
        self.during_lane_check(lambda: git(self.bare, "update-ref", f"refs/heads/{TRUNK}", self.sha["advance"]))
        self.assert_r9("trunk_sha", "fast_forward", trunk=self.sha["advance"])
        self.assertIn("now REFUSED [R7]", self.output)

    def test_ci_flips_to_failing(self):
        self.during_lane_check(lambda: self.runner.check_runs[self.sha["pr7"]].append(
            run_entry(900, "windows", conclusion="failure", sha=self.sha["pr7"])))
        self.assert_r9("ci_urls")
        self.assertIn("now REFUSED [R5]", self.output)

    def test_record_retracts_approval(self):
        before = []

        def retract():
            self.update_record(self.record7, review_findings=[
                {"candidate_sha": self.sha["pr7"], "verdict": "Request changes"}])
            before.append(self.record7.read_text(encoding="utf-8"))
        self.during_lane_check(retract)
        self.assert_r9("record_path", "record")
        self.assertIn("now REFUSED [R4]", self.output)
        self.assertEqual(self.record7.read_text(encoding="utf-8"), before[0])  # never marked pushed

    def test_any_record_edit_refuses(self):
        self.during_lane_check(lambda: self.update_record(self.record7, updated_at="2026-12-02 09:00 CST"))
        self.assert_r9("record")

    def test_an_older_pr_becomes_ready(self):
        sha = self.sha["pr5"]
        self.runner.views[5] = view(5, "feature/pr5", sha)
        self.runner.pr_list.append(self.list_entry(5, "feature/pr5", sha))
        self.runner.check_runs[sha] = [run_entry(500, "windows", status="in_progress", conclusion=None, sha=sha),
                                       run_entry(501, "lane-ownership", sha=sha)]
        self.write_record("KG-5", "feature/pr5", sha)
        self.during_lane_check(lambda: self.runner.check_runs[sha][0].update(status="completed",
                                                                             conclusion="success"))
        self.assert_r9("fifo")
        self.assertIn("now REFUSED [R6] older PR #5", self.output)

    def test_pr_closed_or_retargeted(self):
        for label, over, fields in (("closed", {"state": "CLOSED"}, ("pr_state",)),
                                    ("draft", {"isDraft": True}, ("pr_state",)),
                                    ("retargeted", {"baseRefName": "build/other"}, ("base_ref",))):
            with self.subTest(label):
                self.setUp()
                self.during_lane_check(lambda: self.runner.views[7].update(over))
                self.assert_r9(*fields)
                self.assertIn("now REFUSED [R3]", self.output)

    def test_origin_url_changes(self):
        self.during_lane_check(lambda: self.set_origin("https://github.com/RuneOps/Demo.git"))
        self.assert_r9("origin")

    def test_nothing_changed_lands_the_final_sample(self):
        self.assertEqual(self.land(), 0, self.output)
        self.assertIn(f"R9 ok: nothing changed during the checks (head {self.sha['pr7'][:12]}", self.output)
        # Everything is sampled again after the lane check and before the push.
        checker = self.runner.calls.index(self.runner.checker_calls()[0])
        push = self.runner.calls.index(["git", "push", "origin", f"{self.sha['pr7']}:{TRUNK}"])
        gate = self.runner.calls[checker + 1:push]
        for prefix in (["gh", "pr", "view"], ["gh", "pr", "list"], ["gh", "api"], ["git", "fetch"],
                       ["git", "remote", "get-url"], ["git", "--no-replace-objects", "merge-base"],
                       ["git", "--no-replace-objects", "rev-list", "--merges"]):
            self.assertTrue(any(call[:len(prefix)] == prefix for call in gate), (prefix, gate))


class PrivateRefTests(LandTestBase):
    def test_fetches_use_private_refs_and_remove_them_after_success(self):
        seen = []
        self.runner.on(lambda argv: argv[0] == sys.executable, lambda argv: seen.append(self.private_refs()))
        self.assertEqual(self.land(), 0, self.output)
        pid = os.getpid()
        self.assertEqual(seen, [f"refs/kitguide-land/{pid}/pr {self.sha['pr7']}\n"
                                f"refs/kitguide-land/{pid}/trunk {self.sha['base']}"])
        self.assertEqual(self.private_refs(), "")
        for call in self.runner.calls:
            self.assertNotIn("FETCH_HEAD", " ".join(call))
        self.assertIn(["git", "fetch", "origin", f"+refs/heads/{TRUNK}:refs/kitguide-land/{pid}/trunk"],
                      self.runner.calls)
        self.assertIn(["git", "fetch", "origin", f"+refs/pull/7/head:refs/kitguide-land/{pid}/pr"], self.runner.calls)

    def test_private_refs_removed_after_refusal_and_dry_run(self):
        for extra, code in (((), 1), (("--dry-run",), 1), (("--dry-run",), 0)):
            with self.subTest(extra=extra, code=code):
                self.setUp()
                if code:
                    self.runner.labels[7] = ["stub-exit-1"]  # R8 refuses after both fetches
                self.assertEqual(self.land(*extra), code, self.output)
                self.assertEqual(len(self.runner.git_calls("fetch")), 2)
                self.assert_untouched()

    def test_a_concurrent_fetch_head_write_cannot_change_the_result(self):
        fetch_head = self.work / ".git" / "FETCH_HEAD"

        def clobber(argv):  # e.g. a --dry-run or an editor's background fetch in the same checkout
            fetch_head.write_text(f"{self.sha['advance']}\t\tbranch 'x' of elsewhere\n", encoding="utf-8")
        self.runner.on(lambda argv: argv[:2] == ["git", "rev-parse"], clobber, once=False)
        self.assertEqual(self.land(), 0, self.output)
        self.assertEqual(self.trunk(), self.sha["pr7"])
        self.assertIn(f"R7 ok: {self.sha['pr7'][:12]} fast-forwards origin/{TRUNK} ({self.sha['base'][:12]})",
                      self.output)


class GuardedFollowUpTests(LandTestBase):
    def after_push(self, action):
        self.runner.on(lambda argv: argv[:2] == ["git", "push"], lambda argv: action())

    def assert_landed(self, code):
        self.assertEqual(self.land(), code, self.output)
        self.assertEqual(self.trunk(), self.sha["pr7"])
        self.assertIn(f"LANDED #7 {self.sha['pr7'][:7]} -> {TRUNK}", self.output)
        self.assertEqual(len(self.runner.gh_calls("pr", "comment")), 1)  # the comment names the landed SHA
        self.assertFalse(self.lock.exists())
        self.assertEqual(self.private_refs(), "")

    def test_close_skipped_when_the_head_moved_after_the_gate(self):
        self.after_push(lambda: self.runner.views[7].update(headRefOid=self.sha["pr7moved"]))
        self.assert_landed(3)
        self.assertEqual(self.runner.gh_calls("pr", "close"), [])
        self.assertIn(f"head is now {self.sha['pr7moved'][:12]}, not the landed {self.sha['pr7'][:12]}; left open",
                      self.output)
        self.assertEqual(json.loads(self.record7.read_text(encoding="utf-8"))["pushed_sha"], self.sha["pr7"])

    def test_close_skipped_when_not_open(self):
        for state in ("MERGED", "CLOSED"):
            with self.subTest(state):
                self.setUp()
                self.after_push(lambda: self.runner.views[7].update(state=state))
                self.assert_landed(0)
                self.assertEqual(self.runner.gh_calls("pr", "close"), [])

    def test_close_skipped_when_the_fresh_read_fails(self):
        for flag in ("close-view", "close-view-garbage"):
            with self.subTest(flag):
                self.setUp()
                self.runner.fail.add(flag)
                self.assert_landed(3)
                self.assertEqual(self.runner.gh_calls("pr", "close"), [])
                self.assertIn("could not re-read PR #7 before closing it", self.output)
                self.assertIn("left open", self.output)

    def test_close_checks_state_and_head(self):
        self.assert_landed(0)
        views = [call for call in self.runner.gh_calls("pr", "view") if "state,headRefOid" in call]
        self.assertEqual(len(views), 1)
        close = self.runner.gh_calls("pr", "close")[0]
        self.assertLess(self.runner.calls.index(views[0]), self.runner.calls.index(close))

    def test_record_changed_after_the_gate_is_left_untouched(self):
        edited = []

        def edit():
            self.update_record(self.record7, stage="blocked")
            edited.append(self.record7.read_text(encoding="utf-8"))
        self.after_push(edit)
        self.assert_landed(3)
        self.assertIn("record changed after the gate; landed fields not written", self.output)
        self.assertEqual(self.record7.read_text(encoding="utf-8"), edited[0])
        self.assertEqual(list(self.record7.parent.iterdir()), [self.record7])

    def test_record_deleted_after_the_gate_is_not_recreated(self):
        self.after_push(self.record7.unlink)
        self.assert_landed(3)
        self.assertIn("record changed after the gate", self.output)
        self.assertFalse(self.record7.exists())

    def test_record_written_from_the_gated_data(self):
        self.update_record(self.record7, notes={"keep": [1, 2]})
        self.assert_landed(0)
        record = json.loads(self.record7.read_text(encoding="utf-8"))
        self.assertEqual(record["notes"], {"keep": [1, 2]})
        self.assertEqual(record["stage"], "pushed")


class LockAndQueueRootTests(LandTestBase):
    def test_lock_removed_when_writing_its_metadata_fails(self):
        def boom(fd, pr):
            os.close(fd)  # as write_lock_info does on any failure (Windows cannot delete an open file)
            raise OSError(28, "No space left on device")
        with mock.patch.object(land, "write_lock_info", boom):
            code = self.land()
        self.assertEqual(code, 2, self.output)
        self.assertIn("cannot write the lock", self.output)
        self.assertIn("No space left on device", self.output)
        self.assertFalse(self.lock.exists(), "lock left behind")
        self.assertEqual([call for call in self.runner.calls if call[0] == "gh"], [])
        self.assert_untouched()

    def test_lock_interrupted_while_writing_is_removed_and_reraised(self):
        def interrupt(fd, pr):
            os.close(fd)
            raise KeyboardInterrupt
        with mock.patch.object(land, "write_lock_info", interrupt), self.assertRaises(KeyboardInterrupt):
            self.land()
        self.assertFalse(self.lock.exists(), "lock left behind")

    def test_r6_unreadable_slices_root_refuses_even_with_slice_dir(self):
        not_a_folder = self.tmp / "slices.txt"
        not_a_folder.write_text("x\n", encoding="utf-8")
        for label, root in (("missing", self.tmp / "nowhere"), ("a file", not_a_folder)):
            with self.subTest(label):
                self.runner.calls.clear()
                env = {"KITGUIDE_ROLE": "lead", "KITGUIDE_SLICES_ROOT": str(root)}
                self.assert_refused("R6", "cannot read the queue's slice records", str(root),
                                    extra=("--slice-dir", str(self.record7.parent)), env=env)
                self.assertNotIn("REFUSED [R4", self.output)  # --slice-dir found the PR's own record

    def test_r4_unreadable_slices_root_refuses(self):
        env = {"KITGUIDE_ROLE": "lead", "KITGUIDE_SLICES_ROOT": str(self.tmp / "nowhere")}
        self.assert_refused("R4", "cannot read the slices root", env=env)


class CliTests(unittest.TestCase):
    def call(self, argv, env=None):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            code = land.main(argv, runner=self.fail_runner, env=env or {"KITGUIDE_ROLE": "lead"}, cwd=os.getcwd())
        return code, out.getvalue()

    @staticmethod
    def fail_runner(argv):
        raise AssertionError(f"no command should run: {argv}")

    def test_force_flags_do_not_exist(self):
        for flag in ("--force", "--force-with-lease", "-f", "--forc", "--no-verify", "--mirror"):
            with self.subTest(flag):
                code, _ = self.call(["--pr", "7", "--repo", REPO, flag])
                self.assertEqual(code, 2)

    def test_abbreviations_rejected(self):
        code, _ = self.call(["--pr", "7", "--repo", REPO, "--dry"])
        self.assertEqual(code, 2)

    def test_slice_dir_and_slices_root_are_exclusive(self):
        code, _ = self.call(["--pr", "7", "--repo", REPO, "--slices-root", "a", "--slice-dir", "b"])
        self.assertEqual(code, 2)

    def test_bad_values_are_usage_errors(self):
        for argv in (["--pr", "0", "--repo", REPO], ["--pr", "x", "--repo", REPO],
                     ["--pr", "7", "--repo", "not-a-repo"], ["--pr", "7", "--repo", REPO, "--trunk", "+main"],
                     ["--pr", "7", "--repo", REPO, "--trunk", "-x"], ["--pr", "7", "--repo", REPO, "--trunk", "a:b"],
                     ["--pr", "7", "--repo", REPO, "--trunk", "a..b"], ["--pr", "7", "--repo", REPO, "--require", ""]):
            with self.subTest(argv=argv):
                code, _ = self.call(argv)
                self.assertEqual(code, 2)

    def test_protected_or_release_trunk_refused_before_any_command(self):
        for trunk in ("main", "Main", "MAIN", "master", "Master", "v1.2.3", "V2", "release/1.0", "Release/2",
                      "heads/main", "tags/v1"):
            with self.subTest(trunk=trunk):
                code, output = self.call(["--pr", "7", "--repo", REPO, "--trunk", trunk])
                self.assertEqual(code, 2, output)
                self.assertIn("usage error", output)
                self.assertIn("merges to main and releases stay with the owner", output)

    def test_ordinary_trunk_names_still_parse(self):
        for trunk in (TRUNK, "build/windows-first-x", "mainline", "build/main-next", "version-2", "v-next"):
            with self.subTest(trunk=trunk):
                self.assertEqual(land.parse_args(["--pr", "7", "--trunk", trunk]).trunk, trunk)
        self.assertEqual(land.parse_args(["--pr", "7"]).trunk, TRUNK)

    def test_repo_parsed_from_origin_url_forms(self):
        for url in ("https://github.com/runeops/PRIVATE-Addonwell.git", "https://github.com/runeops/PRIVATE-Addonwell",
                    "git@github.com:runeops/PRIVATE-Addonwell.git", "ssh://git@github.com/runeops/PRIVATE-Addonwell.git",
                    "https://x-access-token@github.com/runeops/PRIVATE-Addonwell.git/"):
            with self.subTest(url):
                self.assertEqual(land.parse_repo(url), "runeops/PRIVATE-Addonwell")
        for url in ("/tmp/origin.git", "https://gitlab.com/a/b.git", "file:///srv/a/b.git"):
            with self.subTest(url):
                self.assertIsNone(land.parse_repo(url))

    def test_source_has_no_fcntl_or_force(self):
        source = (ROOT / "tools" / "ci" / "land.py").read_text(encoding="utf-8")
        self.assertNotIn("fcntl", source)
        self.assertNotIn('"--force', source)
        self.assertNotIn("/merge", source)  # never the GitHub merge API


if __name__ == "__main__":
    unittest.main()
