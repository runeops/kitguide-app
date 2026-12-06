"""Kitguide's single merge queue: fast-forward build/windows-first to one reviewed, tested, CI-green PR.

Only Kitguide Lead runs this. It lands pull requests first-in, first-out, by fast-forward only. There is no
option to force a push, and the GitHub merge API is never used. Merges to main and releases stay with the owner.

    python tools/ci/land.py --pr N [--repo owner/name] [--slices-root DIR | --slice-dir DIR]
                            [--trunk build/windows-first] [--require NAME ...] [--dry-run]

Run it from a git checkout of the repository. It needs `git` and an authenticated `gh` (GitHub CLI).
It refuses (exit 1) unless every rule below holds:
  R1 KITGUIDE_ROLE is `lead` (a speed bump, not security).
  R2 no other landing holds <git-common-dir>/kitguide-land.lock (a stale lock is deleted by hand).
  R3 the PR is open, not a draft, targets the trunk and comes from this repository (no forks).
  R4 exactly one slice record.json has the PR head branch; reviewed_sha == tested_sha == PR head SHA,
     an "Approve" verdict is bound to that SHA, the stage is not `blocked`, and it is not already `pushed`
     with pushed_sha == that SHA.
  R5 on the exact head SHA, the latest run of every required check succeeded and no other check failed or is
     still running.
  R6 no older open PR into the trunk is ready to land (FIFO; PRs that are not ready never block); a listing
     that hits the 1000-PR cap, or a slices root that cannot be read, refuses.
  R7 the PR head on origin is still that SHA, is not already the fetched trunk, fast-forwards it, and no commit
     in trunk..head is a merge commit (the history stays linear).
  R8 the lane check passes when re-run here from the fetched trunk's own tools/ci/lane_check.py (the CI job
     runs the PR's own workflow, which the PR could have edited), with the PR's labels.
  R9 nothing changed during the checks: after the slow lane check every input above is sampled again (origin
     URLs, PR head, branch, base and state, record, CI, FIFO, labels, trunk, fast-forward) and must equal the
     first sample. The push uses that final sample; later changes are an accepted residual window of seconds.
--trunk may not be main, master, a release tag (v<digit>...) or release/... (exit 2). Every origin fetch and push
URL (after insteadOf) must be that same owner/name, ssh or https (exit 2), so the push cannot reach another repo.
Fetches go into private refs/kitguide-land/<pid>/* refs (never FETCH_HEAD), deleted on the way out.
Then it pushes `git push origin <sha>:<trunk>`, checks the remote moved, updates the slice record only if it still
equals the gated record, comments on the PR, and closes it only if a fresh read shows it OPEN at the landed SHA.
--dry-run runs every check once, reports every refusal, and pushes, comments and writes nothing.

Exit status: 0 landed (or dry run all green), 1 refused or push rejected, 2 usage, configuration or tool error,
3 landed but a follow-up step (record, comment or close) failed or was skipped as unsafe.
"""

import argparse
from dataclasses import dataclass, fields
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone

DEFAULT_TRUNK = "build/windows-first"
DEFAULT_SLICES_ROOT = "/workspace/waypoint/runs/slices"
DEFAULT_REQUIRED = ("windows", "lane-ownership")
LOCK_NAME = "kitguide-land.lock"
PR_FIELDS = ("number,state,isDraft,baseRefName,headRefName,headRefOid,headRepositoryOwner,isCrossRepository,"
             "createdAt,title,url")
LIST_FIELDS = "number,headRefName,headRefOid,isDraft,isCrossRepository,createdAt"
FINE_CONCLUSIONS = {"success", "skipped", "neutral"}
LANE_CHECKER = "tools/ci/lane_check.py"
LANE_CHECK_TIMEOUT = 120  # seconds
FIFO_LIMIT = 1000  # gh pr list --limit; a full page may have dropped older PRs
PRIVATE_REF_ROOT = "refs/kitguide-land"  # + /<pid>/trunk and /<pid>/pr: never the shared FETCH_HEAD

EXIT_LANDED, EXIT_REFUSED, EXIT_TOOL, EXIT_FOLLOW_UP = 0, 1, 2, 3

SHA_RE = re.compile(r"[0-9a-fA-F]{40}")
REPO_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
ORIGIN_RE = re.compile(r"(?:https://(?:[^@/\s]+@)?github\.com/|ssh://git@github\.com(?::\d+)?/|git@github\.com:)"
                       r"([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?")


class Refused(Exception):
    def __init__(self, rule, message):
        super().__init__(message)
        self.rule = rule

    def __str__(self):
        return f"REFUSED [{self.rule}] {self.args[0]}"


class ToolError(Exception):
    pass


class UsageError(Exception):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise UsageError(message)


def positive_int(text):
    if not re.fullmatch(r"[1-9][0-9]*", text):
        raise argparse.ArgumentTypeError(f"not a PR number: {text!r}")
    return int(text)


def repo_name(text):
    if not REPO_RE.fullmatch(text) or any(part in (".", "..") for part in text.split("/")):
        raise argparse.ArgumentTypeError(f"not owner/name: {text!r}")
    return text


def branch_name(text):
    bad = (not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_./-]*", text) or ".." in text or "//" in text
           or text.endswith(("/", ".", ".lock")) or text.startswith("refs/"))
    if bad:
        raise argparse.ArgumentTypeError(f"not a plain branch name: {text!r}")
    return text


def trunk_name(text):
    """A plain branch name that is not main/master or release-like: merges to main and releases stay with the owner."""
    text = branch_name(text)
    lower = text.lower()
    if (lower in ("main", "master") or re.match(r"v[0-9]", lower) or lower.startswith("release/")
            or lower.startswith(("heads/", "tags/", "remotes/"))):
        raise argparse.ArgumentTypeError(f"refusing trunk {text!r}: land.py never pushes to main, master, a "
                                         "release tag or a release branch; merges to main and releases stay "
                                         "with the owner")
    return text


def check_name(text):
    if not text.strip():
        raise argparse.ArgumentTypeError("empty check name")
    return text


def parse_args(argv):
    parser = Parser(prog="land.py", allow_abbrev=False,
                    description="Fast-forward the trunk to one reviewed, tested, CI-green PR (Kitguide Lead only).")
    parser.add_argument("--pr", type=positive_int, required=True, help="pull request number")
    parser.add_argument("--repo", type=repo_name, help="owner/name (default: from `git remote get-url origin`)")
    where = parser.add_mutually_exclusive_group()
    where.add_argument("--slices-root", help="folder of <slice>/record.json (default: $KITGUIDE_SLICES_ROOT, "
                                             f"else {DEFAULT_SLICES_ROOT})")
    where.add_argument("--slice-dir", help="the slice folder whose record.json belongs to this PR")
    parser.add_argument("--trunk", type=trunk_name, default=DEFAULT_TRUNK, help=f"default {DEFAULT_TRUNK}")
    parser.add_argument("--require", type=check_name, action="append", metavar="NAME",
                        help="required check run name; repeat for more (default: " + ", ".join(DEFAULT_REQUIRED) + ")")
    parser.add_argument("--dry-run", action="store_true", help="run every check; push, comment and write nothing")
    args = parser.parse_args(argv)
    args.require = tuple(dict.fromkeys(args.require or DEFAULT_REQUIRED))
    return args


def parse_repo(url):
    """owner/name from a GitHub https or ssh remote URL, else None."""
    match = ORIGIN_RE.fullmatch(url.strip())
    return f"{match.group(1)}/{match.group(2)}" if match else None


def origin_repos(tools, push):
    """owner/name (or None if unparseable) of every origin fetch or push URL, as git resolves them.

    --all because git pushes to every pushurl; the raw URLs never leave this function (they may hold a token).
    """
    argv = ["git", "remote", "get-url", *(["--push"] if push else []), "--all", "origin"]
    result = tools.run(argv, check=False)
    urls = (result.stdout or "").splitlines() if result.returncode == 0 else []
    return [parse_repo(url) for url in urls if url.strip()] or [None]


def check_origin(repo, fetch, push):
    """Every origin fetch and push URL must be the repository gh checks, or a push could move another repo."""
    if all(name is not None and name.lower() == repo.lower() for name in fetch + push):
        return
    fetch_shown, push_shown = (", ".join(name or "unparseable" for name in names) for names in (fetch, push))
    raise ToolError(f"origin must fetch from and push to {repo} (the repository gh checks), but its fetch URL is "
                    f"{fetch_shown} and its push URL is {push_shown}; fix `git remote -v` (and any pushurl or "
                    "insteadOf) or pass the matching --repo")


def default_runner(cwd):
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GH_PROMPT_DISABLED"] = "1"

    def run(argv, timeout=None):
        return subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout)
    return run


class Tools:
    """Every command goes through one injectable runner(argv[, timeout=s]) -> CompletedProcess-like result."""

    def __init__(self, runner):
        self.runner = runner

    def run(self, argv, check=True, timeout=None):
        try:
            result = self.runner(list(argv)) if timeout is None else self.runner(list(argv), timeout=timeout)
        except OSError as error:
            raise ToolError(f"cannot run {argv[0]}: {error}") from None
        if check and result.returncode != 0:
            detail = (result.stderr or "").strip()[-2000:]
            raise ToolError(f"`{' '.join(argv[:4])}` failed with exit {result.returncode}: {detail}")
        return result

    def text(self, argv):
        return (self.run(argv).stdout or "").strip()

    def json(self, argv):
        out = self.run(argv).stdout or ""
        try:
            return json.loads(out)
        except ValueError:
            raise ToolError(f"`{' '.join(argv[:4])}` did not print JSON") from None


def json_values(text):
    """Every JSON value in text: gh api --paginate prints one object per page, back to back."""
    decoder, values, index = json.JSONDecoder(), [], 0
    while True:
        while index < len(text) and text[index].isspace():
            index += 1
        if index >= len(text):
            return values
        value, index = decoder.raw_decode(text, index)
        values.append(value)


def short(sha):
    return sha[:12] if isinstance(sha, str) else repr(sha)


# --- R1, R2 -----------------------------------------------------------------------------------------------

def check_role(env):
    role = env.get("KITGUIDE_ROLE")
    if role != "lead":
        raise Refused("R1", f"KITGUIDE_ROLE is {role!r}; only Kitguide Lead lands (KITGUIDE_ROLE=lead)")


def lock_path(tools, cwd):
    common = Path(tools.text(["git", "rev-parse", "--git-common-dir"]))
    return (common if common.is_absolute() else cwd / common) / LOCK_NAME


def stale_lock_message(path):
    return (f"another landing holds the lock {path}; landings run one at a time. If no landing is running, "
            "the lock is stale: delete that file and run again")


def check_lock_free(path):
    """Dry run: honour a held lock without taking one."""
    if path.exists():
        raise Refused("R2", stale_lock_message(path))


def write_lock_info(fd, pr):
    try:
        os.write(fd, f"PR #{pr} pid {os.getpid()} since {datetime.now(timezone.utc).isoformat()}\n".encode("utf-8"))
    finally:
        os.close(fd)


class Lock:
    """The landing lock. `owned` is set the moment O_EXCL creates the file, so release() removes exactly the
    lock this run created, including when writing its metadata fails."""

    def __init__(self, path):
        self.path = path
        self.owned = False

    def take(self, pr):
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            raise Refused("R2", stale_lock_message(self.path)) from None
        except OSError as error:
            raise ToolError(f"cannot create the lock {self.path}: {error}") from None
        self.owned = True
        try:
            write_lock_info(fd, pr)
        except BaseException as error:
            self.release()
            if isinstance(error, OSError):
                raise ToolError(f"cannot write the lock {self.path} (removed it again): {error}") from None
            raise

    def release(self):
        if not self.owned:
            return
        try:
            os.unlink(self.path)
            self.owned = False
        except OSError as error:
            print(f"WARNING: could not remove the lock {self.path}: {error}", file=sys.stderr)


# --- R3 ---------------------------------------------------------------------------------------------------

def view_pr(tools, repo, number):
    pr = tools.json(["gh", "pr", "view", str(number), "--repo", repo, "--json", PR_FIELDS])
    if not isinstance(pr, dict):
        raise ToolError(f"gh pr view {number} did not return an object")
    head = pr.get("headRefOid")
    if not isinstance(head, str) or not SHA_RE.fullmatch(head):
        raise ToolError(f"PR #{number} head SHA is not 40-hex: {head!r}")
    if not isinstance(pr.get("headRefName"), str) or not pr["headRefName"]:
        raise ToolError(f"PR #{number} has no head branch name")
    pr["headRefOid"] = head.lower()
    return pr


def check_pr_state(pr, number, trunk):
    problems = []
    if pr.get("state") != "OPEN":
        problems.append(f"state is {pr.get('state')!r}, not OPEN")
    if pr.get("isDraft") is not False:
        problems.append("it is a draft")
    if pr.get("baseRefName") != trunk:
        problems.append(f"base is {pr.get('baseRefName')!r}, not {trunk}")
    if pr.get("isCrossRepository") is not False:
        problems.append("it comes from a fork (cross-repository)")
    if problems:
        raise Refused("R3", f"PR #{number}: " + "; ".join(problems))


# --- R4 ---------------------------------------------------------------------------------------------------

def branch_token(value):
    if isinstance(value, str) and value.split():
        return value.split()[0]
    return None


def load_record(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def scan_records(root):
    """[(path, data)] of every <slice>/record.json under root that parses to an object, each read once.

    Raises OSError if root itself cannot be listed (an unreadable record file is skipped, like a broken one).
    """
    root = Path(root)
    if not root.is_dir():
        raise NotADirectoryError(f"{root} is not a folder")
    records = []
    for child in sorted(root.iterdir(), key=lambda item: item.name):
        path = child / "record.json"
        data = load_record(path)
        if data is not None:
            records.append((path, data))
    return records


def records_for(records, head_ref):
    return [(path, data) for path, data in records if branch_token(data.get("branch")) == head_ref]


def find_record(slices_root, slice_dir, head_ref):
    """(path, data) of the one record.json for head_ref, else Refused R4."""
    if slice_dir is not None:
        path = Path(slice_dir) / "record.json"
        data = load_record(path)
        if data is None:
            raise Refused("R4", f"{path} is missing or is not a JSON object")
        if branch_token(data.get("branch")) != head_ref:
            raise Refused("R4", f"{path} has branch {data.get('branch')!r}, not the PR head branch {head_ref}")
        return path, data
    root = Path(slices_root)
    try:
        matches = records_for(scan_records(root), head_ref)
    except OSError as error:
        raise Refused("R4", f"cannot read the slices root {root} ({error}); set --slices-root or "
                            "KITGUIDE_SLICES_ROOT") from None
    if not matches:
        raise Refused("R4", f"no <slice>/record.json under {root} has branch {head_ref}")
    if len(matches) > 1:
        names = ", ".join(path.parent.name for path, _ in matches)
        raise Refused("R4", f"{len(matches)} slice records have branch {head_ref} ({names}); pass --slice-dir")
    return matches[0]


def record_problems(data, head):
    """Why this record does not prove a review, test and Approve on exactly `head` (empty list: it does)."""
    problems = []
    if data.get("stage") == "blocked":
        problems.append("record stage is blocked")
    pushed = data.get("pushed_sha")
    if (data.get("stage") == "pushed" and isinstance(pushed, str) and SHA_RE.fullmatch(pushed)
            and pushed.lower() == head):
        problems.append(f"already landed as {head[:7]} (if the PR is still open, close it by hand)")
    for field in ("reviewed_sha", "tested_sha"):
        value = data.get(field)
        if not isinstance(value, str) or not SHA_RE.fullmatch(value):
            problems.append(f"{field} is {value!r}, not a full 40-hex SHA")
        elif value.lower() != head:
            problems.append(f"{field} {short(value)} is not the PR head {short(head)} "
                            "(the head moved: review and test the new SHA)")
    findings = data.get("review_findings")
    if findings is None:
        findings = []
    if not isinstance(findings, list):
        problems.append("review_findings is not a list")
        findings = []
    last = None
    for index, entry in enumerate(findings):
        if not isinstance(entry, dict):
            problems.append(f"review_findings[{index}] is not an object")
            continue
        candidate = entry.get("candidate_sha")
        if isinstance(candidate, str) and candidate.lower() == head:
            last = entry
    approved = False
    if last is not None:
        if last.get("verdict") == "Approve":
            approved = True
        else:
            problems.append(f"the last review of {short(head)} says {last.get('verdict')!r}, not 'Approve'")
    verdict = data.get("review_verdict")
    if verdict is not None:
        reviewed = data.get("reviewed_sha")
        if verdict != "Approve":
            problems.append(f"review_verdict is {verdict!r}, not 'Approve'")
        elif isinstance(reviewed, str) and reviewed.lower() == head:
            approved = True
    if not approved and not any("'Approve'" in problem for problem in problems):
        problems.append(f"no 'Approve' verdict is bound to {short(head)}")
    return problems


def check_record(slices_root, slice_dir, head_ref, head):
    path, data = find_record(slices_root, slice_dir, head_ref)
    problems = record_problems(data, head)
    if problems:
        raise Refused("R4", f"{path}: " + "; ".join(problems))
    return path, data


# --- R5 ---------------------------------------------------------------------------------------------------

def check_runs(tools, repo, sha):
    argv = ["gh", "api", "--paginate", f"repos/{repo}/commits/{sha}/check-runs?per_page=100"]
    try:
        values = json_values(tools.run(argv).stdout or "")
    except ValueError:
        raise ToolError(f"check runs for {short(sha)} are not JSON") from None
    runs = []
    for value in values:
        for page in value if isinstance(value, list) else [value]:
            if not isinstance(page, dict) or not isinstance(page.get("check_runs"), list):
                raise ToolError(f"check runs for {short(sha)} have an unexpected shape")
            runs.extend(page["check_runs"])
    for run in runs:
        if (not isinstance(run, dict) or not isinstance(run.get("name"), str)
                or not isinstance(run.get("id"), int) or isinstance(run.get("id"), bool)):
            raise ToolError(f"a check run for {short(sha)} has no name or numeric id")
    return [run for run in runs if not isinstance(run.get("head_sha"), str) or run["head_sha"].lower() == sha]


def ci_problems(runs, required):
    """(problems, required run URLs) using only the latest run (greatest id) of each check name."""
    latest = {}
    for run in runs:
        if run["name"] not in latest or run["id"] > latest[run["name"]]["id"]:
            latest[run["name"]] = run
    if not latest:
        return ["no check runs on this SHA"], []
    problems, urls = [], []
    for name in required:
        run = latest.get(name)
        if run is None:
            problems.append(f"required check {name} has no run")
        elif run.get("status") != "completed" or run.get("conclusion") != "success":
            problems.append(f"required check {name} is {run.get('status')}/{run.get('conclusion')}")
        else:
            urls.append(run.get("html_url") or f"(check run {run['id']})")
    for name in sorted(latest):
        if name in required:
            continue
        run = latest[name]
        if run.get("status") != "completed":
            problems.append(f"check {name} is {run.get('status')}")
        elif run.get("conclusion") not in FINE_CONCLUSIONS:
            problems.append(f"check {name} concluded {run.get('conclusion')}")
    return problems, urls


def check_ci(tools, repo, sha, required):
    problems, urls = ci_problems(check_runs(tools, repo, sha), required)
    if problems:
        raise Refused("R5", f"CI on {short(sha)}: " + "; ".join(problems))
    return urls


# --- R6 ---------------------------------------------------------------------------------------------------

def check_fifo(tools, repo, trunk, number, slices_root, required):
    root = Path(slices_root)
    try:
        records = scan_records(root)
    except OSError as error:
        # Every older PR would look "not ready" and FIFO would pass vacuously; --slice-dir does not excuse it.
        raise Refused("R6", f"cannot read the queue's slice records: slices root {root} is not a readable folder "
                            f"({error}); set --slices-root or KITGUIDE_SLICES_ROOT") from None
    listing = tools.json(["gh", "pr", "list", "--repo", repo, "--state", "open", "--base", trunk,
                          "--json", LIST_FIELDS, "--limit", str(FIFO_LIMIT)])
    if not isinstance(listing, list) or not all(isinstance(item, dict) for item in listing):
        raise ToolError("gh pr list did not return a list of objects")
    if len(listing) >= FIFO_LIMIT:
        raise Refused("R6", f"FIFO listing hit the {FIFO_LIMIT}-PR cap: older open PRs into {trunk} may be "
                            "missing, so first-in, first-out cannot be checked")
    older = sorted((item for item in listing if isinstance(item.get("number"), int) and item["number"] < number),
                   key=lambda item: item["number"])
    for item in older:
        head, ref = item.get("headRefOid"), item.get("headRefName")
        if item.get("isDraft") is not False or item.get("isCrossRepository") is not False:
            continue
        if not isinstance(head, str) or not SHA_RE.fullmatch(head) or not isinstance(ref, str) or not ref:
            continue
        head = head.lower()
        matches = records_for(records, ref)
        if len(matches) != 1 or record_problems(matches[0][1], head):
            continue
        if ci_problems(check_runs(tools, repo, head), required)[0]:
            continue
        raise Refused("R6", f"older PR #{item['number']} ({ref}) is ready to land: land #{item['number']} first")
    return "clear"


# --- R7 ---------------------------------------------------------------------------------------------------

class PrivateRefs:
    """refs/kitguide-land/<pid>/{trunk,pr}: fetch targets no other git command (or concurrent dry run) writes,
    unlike the repository-wide FETCH_HEAD. cleanup() deletes every one this run fetched into."""

    def __init__(self, pid=None):
        base = f"{PRIVATE_REF_ROOT}/{os.getpid() if pid is None else pid}"
        self.trunk, self.pr = f"{base}/trunk", f"{base}/pr"
        self.used = []

    def fetch(self, tools, source, ref):
        if ref not in self.used:
            self.used.append(ref)
        tools.run(["git", "fetch", "origin", f"+{source}:{ref}"])
        return tools.text(["git", "rev-parse", "--verify", f"{ref}^{{commit}}"]).lower()

    def cleanup(self, tools):
        for ref in self.used:
            try:
                result = tools.run(["git", "update-ref", "-d", ref], check=False)
            except ToolError as error:
                result = None
                detail = str(error)
            else:
                detail = (result.stderr or "").strip()
            if result is None or result.returncode != 0:
                print(f"WARNING: could not delete the private ref {ref}: {detail}", file=sys.stderr)
        self.used = []


def fetch_trunk(tools, trunk, refs):
    return refs.fetch(tools, f"refs/heads/{trunk}", refs.trunk)


def check_fast_forward(tools, trunk, trunk_sha, number, head, refs):
    if trunk_sha == head:
        raise Refused("R7", f"already landed on {trunk} as {head[:7]} (if PR #{number} is still open, close it "
                            "by hand)")
    fetched = refs.fetch(tools, f"refs/pull/{number}/head", refs.pr)
    if fetched != head:
        raise Refused("R7", f"PR #{number} moved: GitHub reported {short(head)} but origin pull/{number}/head is "
                            f"{short(fetched)}; land only after the new head is reviewed and tested")
    # --no-replace-objects: a local refs/replace/* entry must not make history look different from what the
    # push sends (git push ignores replace refs).
    result = tools.run(["git", "--no-replace-objects", "merge-base", "--is-ancestor", trunk_sha, head], check=False)
    if result.returncode == 1:
        raise Refused("R7", f"{short(head)} is not a fast-forward of origin/{trunk} ({short(trunk_sha)}): "
                            f"rebase onto origin/{trunk}, then fresh review+CI on the new SHA")
    if result.returncode != 0:
        raise ToolError(f"git merge-base --is-ancestor failed: {(result.stderr or '').strip()}")
    # Linear history: no commit in trunk..head may have two or more parents (a merge of the trunk into the PR,
    # an octopus, one buried mid-range or the head itself). With none, the range is exactly the head's
    # single-parent chain down to the trunk, so it cannot hold a root commit or an unrelated history either.
    merges = tools.run(["git", "--no-replace-objects", "rev-list", "--merges", f"{trunk_sha}..{head}"],
                       check=False)
    if merges.returncode != 0:
        raise Refused("R7", f"cannot list the merge commits in {short(trunk_sha)}..{short(head)} (exit "
                            f"{merges.returncode}): {(merges.stderr or '').strip()[-300:]}")
    found = (merges.stdout or "").split()
    if found:
        raise Refused("R7", f"PR #{number} contains merge commit(s) ({found[0][:7]}): rebase onto {trunk} so the "
                            "history stays linear")
    return trunk_sha


# --- R8 ---------------------------------------------------------------------------------------------------

def pr_labels(tools, repo, number):
    result = tools.run(["gh", "pr", "view", str(number), "--repo", repo, "--json", "labels"], check=False)
    if result.returncode != 0:
        raise Refused("R8", f"cannot read the labels of PR #{number}: {(result.stderr or '').strip()[-500:]}")
    try:
        labels = json.loads(result.stdout or "").get("labels")
    except (ValueError, AttributeError):
        labels = None
    if not isinstance(labels, list) or not all(isinstance(label, dict) and isinstance(label.get("name"), str)
                                               for label in labels):
        raise Refused("R8", f"gh pr view {number} --json labels did not return a list of named labels")
    return tuple(label["name"] for label in labels)


def check_lanes(tools, repo, head_ref, trunk_sha, head, labels, cwd):
    """Run the trunk's own lane checker on trunk..head with the PR's labels (never the PR's copy).

    Every input comes from the first snapshot; the final gate proves none of them changed while this ran.
    """
    shown = tools.run(["git", "show", f"{trunk_sha}:{LANE_CHECKER}"], check=False)
    if shown.returncode != 0:
        raise Refused("R8", f"trunk has no {LANE_CHECKER}; land KG-03a first "
                            f"(trunk {short(trunk_sha)}: {(shown.stderr or '').strip()[-300:]})")
    temp =Path(tempfile.mkdtemp(prefix="kitguide-lane-check-"))
    try:
        checker, event = temp / "lane_check.py", temp / "event.json"
        checker.write_text(shown.stdout or "", encoding="utf-8")
        event.write_text(json.dumps({"pull_request": {"labels": [{"name": name} for name in labels]}}),
                         encoding="utf-8")
        argv = [sys.executable, "-I", "-B", str(checker), "--repo", str(cwd), "--base", trunk_sha, "--head", head,
                "--head-ref", head_ref, "--head-repo", repo, "--base-repo", repo, "--event-path", str(event)]
        try:
            result = tools.run(argv, check=False, timeout=LANE_CHECK_TIMEOUT)
        except subprocess.TimeoutExpired:
            raise Refused("R8", f"the lane check did not finish within {LANE_CHECK_TIMEOUT} s") from None
    finally:
        shutil.rmtree(temp, ignore_errors=True)
    output = (result.stdout or "") + (result.stderr or "")
    if result.returncode != 0:
        raise Refused("R8", f"the lane check from trunk {short(trunk_sha)} exited {result.returncode} "
                            f"(labels: {', '.join(labels) or 'none'}):\n{output.rstrip()}")
    return output


# --- R9: one snapshot of every input, taken before the lane check and again just before the push -----------

@dataclass(frozen=True)
class Snapshot:
    """Everything the push is authorized by. A field whose rule refused (dry run, final gate) is None."""
    origin: tuple          # (fetch owner/names, push owner/names) as git resolves them
    head: str              # PR head SHA (gh pr view)
    head_ref: str          # PR head branch
    base_ref: object       # PR base branch
    pr_state: tuple        # (state, isDraft, isCrossRepository)
    record_path: object    # str path of the slice record, or None
    record: object         # that record as canonical JSON text (read once), or None
    ci_urls: object        # tuple of the required runs' URLs, or None
    fifo: object           # "clear", or None
    labels: object         # tuple of label names, or None
    trunk_sha: str         # fetched trunk SHA
    fast_forward: object   # True, or None

    @property
    def record_data(self):
        """A fresh dict of the gated record each call, so nothing can mutate the snapshot."""
        return None if self.record is None else json.loads(self.record)

    def changed(self, other):
        return [field.name for field in fields(self) if getattr(self, field.name) != getattr(other, field.name)]


def canonical_json(data):
    return json.dumps(data, sort_keys=True, ensure_ascii=False)


def gather_state(tools, args, repo, slices_root, refs, step, say=print):
    """Sample and check every input once, in rule order. Never pushes, comments or writes."""
    fetch_repos, push_repos = origin_repos(tools, push=False), origin_repos(tools, push=True)
    check_origin(repo, fetch_repos, push_repos)
    pr = view_pr(tools, repo, args.pr)
    head, head_ref = pr["headRefOid"], pr["headRefName"]
    say(f"PR #{args.pr} {pr.get('title', '')!s} {pr.get('url', '')!s} head {head_ref} {short(head)}")
    step(lambda: check_pr_state(pr, args.pr, args.trunk))
    record = step(lambda: check_record(slices_root, args.slice_dir, head_ref, head))
    if record:
        say(f"R4 ok: {record[0]} reviewed, tested and approved on {short(head)}")
    urls = step(lambda: check_ci(tools, repo, head, args.require))
    if urls:
        say("R5 ok: required checks green: " + ", ".join(urls))
    fifo = step(lambda: check_fifo(tools, repo, args.trunk, args.pr, slices_root, args.require))
    labels = step(lambda: pr_labels(tools, repo, args.pr))
    trunk_sha = fetch_trunk(tools, args.trunk, refs)
    fast_forward = step(lambda: check_fast_forward(tools, args.trunk, trunk_sha, args.pr, head, refs) and True)
    if fast_forward:
        say(f"R7 ok: {short(head)} fast-forwards origin/{args.trunk} ({short(trunk_sha)})")
    return Snapshot(origin=(tuple(fetch_repos), tuple(push_repos)), head=head, head_ref=head_ref,
                    base_ref=pr.get("baseRefName"),
                    pr_state=(pr.get("state"), pr.get("isDraft"), pr.get("isCrossRepository")),
                    record_path=str(record[0]) if record else None,
                    record=canonical_json(record[1]) if record else None,
                    ci_urls=tuple(urls) if urls is not None else None, fifo=fifo, labels=labels,
                    trunk_sha=trunk_sha, fast_forward=fast_forward)


def final_gate(tools, args, repo, slices_root, refs, first):
    """Re-sample everything after the lane check; any difference or new refusal is R9 and nothing is pushed."""
    now_refused = []

    def collect(check):
        try:
            return check()
        except Refused as refusal:
            now_refused.append(str(refusal))
            return None

    final = gather_state(tools, args, repo, slices_root, refs, collect, say=lambda _line: None)
    changed = first.changed(final)
    if changed or now_refused:
        detail = "".join(f"\n  now {line}" for line in now_refused)
        raise Refused("R9", f"changed during the checks: {', '.join(changed) or 'a rule now refuses'}; "
                            f"nothing pushed; run again{detail}")
    return final


# --- after the push ---------------------------------------------------------------------------------------

def chicago_stamp():
    try:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    except ImportError:  # pragma: no cover - zoneinfo is stdlib on 3.9+
        return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M") + " UTC"
    try:
        return datetime.now(ZoneInfo("America/Chicago")).strftime("%Y-%m-%d %H:%M %Z")
    except ZoneInfoNotFoundError:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M") + " UTC"


class RecordChanged(Exception):
    pass


def write_landed_record(path, gated, head, number):
    """Write the landed fields onto the gated record, only if the file still parses equal to it.

    Never re-validates from disk: a record that changed after the gate (say, a retracted approval) is left as is.
    """
    try:
        current = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise RecordChanged(f"record changed after the gate ({error}); landed fields not written") from None
    if current != gated:
        raise RecordChanged("record changed after the gate; landed fields not written")
    data = dict(gated)
    data.update(pushed_sha=head, stage="pushed", landed_pr=number, updated_at=chicago_stamp())
    fd, temp = tempfile.mkstemp(prefix=".record.", suffix=".tmp", dir=Path(path).parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


def close_if_still_landed(tools, repo, number, head):
    """Close PR #number only if a fresh read succeeds and shows it OPEN at exactly the landed SHA.

    Returns a problem string (exit 3) when the read failed or the head moved; None when closed or not open.
    The PR is left open whenever in doubt: closing a PR that holds newer commits would hide them.
    """
    fresh = tools.run(["gh", "pr", "view", str(number), "--repo", repo, "--json", "state,headRefOid"], check=False)
    try:
        if fresh.returncode != 0:
            raise ValueError((fresh.stderr or "").strip()[-500:] or f"exit {fresh.returncode}")
        data = json.loads(fresh.stdout or "")
        if not isinstance(data, dict):
            raise ValueError("not a JSON object")
        state, now = data.get("state"), data.get("headRefOid")
    except ValueError as error:
        return f"could not re-read PR #{number} before closing it ({error}); left open: close it by hand"
    if state != "OPEN":
        print(f"PR #{number} is already {state}; not closing it")
        return None
    if not isinstance(now, str) or now.lower() != head:
        return (f"PR #{number} head is now {short(now)}, not the landed {short(head)}; left open (its newer "
                "commits did not land)")
    result = tools.run(["gh", "pr", "close", str(number), "--repo", repo], check=False)
    if result.returncode != 0:
        return f"closing PR #{number} failed: {(result.stderr or '').strip()}"
    return None


def follow_up(tools, repo, number, trunk, final):
    """Record, comment and close after a verified landing of `final`; returns the problems (exit 3 if any)."""
    problems = []
    gated = final.record_data
    try:
        write_landed_record(final.record_path, gated, final.head, number)
        print(f"record updated: {final.record_path}")
    except RecordChanged as error:
        problems.append(f"record {final.record_path}: {error}")
    except (OSError, ValueError) as error:
        problems.append(f"record {final.record_path} was not updated: {error}")
    body = (f"Landed on {trunk} as a fast-forward to {final.head} by Kitguide Lead "
            f"(review {gated['reviewed_sha'].lower()[:7]}, tests, CI {', '.join(final.ci_urls)}).")
    result = tools.run(["gh", "pr", "comment", str(number), "--repo", repo, "--body", body], check=False)
    if result.returncode != 0:
        problems.append(f"comment on PR #{number} failed: {(result.stderr or '').strip()}")
    problem = close_if_still_landed(tools, repo, number, final.head)
    if problem:
        problems.append(problem)
    return problems


# --- the landing ------------------------------------------------------------------------------------------

def land(args, tools, env, cwd):
    dry = args.dry_run
    refusals = []

    def step(check):
        """Run one rule. A refusal stops a real landing; a dry run records it and goes on."""
        try:
            return check()
        except Refused as refusal:
            if not dry:
                raise
            refusals.append(refusal)
            print(refusal, file=sys.stderr)
            return None

    step(lambda: check_role(env))
    repo = args.repo
    if repo is None:
        repo = origin_repos(tools, push=False)[0]
        if repo is None:
            raise UsageError("cannot read owner/name from the origin remote URL; pass --repo owner/name")
    slices_root = args.slices_root or env.get("KITGUIDE_SLICES_ROOT") or DEFAULT_SLICES_ROOT
    lock = Lock(lock_path(tools, cwd))
    refs = PrivateRefs()
    try:
        if dry:
            step(lambda: check_lock_free(lock.path))
        else:
            lock.take(args.pr)
        first = gather_state(tools, args, repo, slices_root, refs, step)
        if first.labels is not None:  # unreadable labels already refused R8
            lanes = step(lambda: check_lanes(tools, repo, first.head_ref, first.trunk_sha, first.head, first.labels,
                                             cwd))
            if lanes is not None:
                print(f"R8 ok: lane check from trunk {short(first.trunk_sha)} passed:\n{lanes.rstrip()}")
        if dry:
            push = ["git", "push", "origin", f"{first.head}:{args.trunk}"]
            if refusals:
                print(f"DRY RUN: {len(refusals)} refusal(s); nothing pushed, commented or written", file=sys.stderr)
                return EXIT_REFUSED
            print(f"DRY RUN: all checks pass; would run: {' '.join(push)}")
            return EXIT_LANDED
        final = final_gate(tools, args, repo, slices_root, refs, first)
        head = final.head
        print(f"R9 ok: nothing changed during the checks (head {short(head)}, trunk {short(final.trunk_sha)})")
        push = ["git", "push", "origin", f"{head}:{args.trunk}"]
        result = tools.run(push, check=False)
        if result.returncode != 0:
            print(f"REJECTED: git refused the push (no retry, never forced):\n{(result.stderr or '').strip()}",
                  file=sys.stderr)
            return EXIT_REFUSED
        remote = tools.run(["git", "ls-remote", "origin", f"refs/heads/{args.trunk}"], check=False)
        now = (remote.stdout or "").split()[:1]
        if remote.returncode != 0 or [sha.lower() for sha in now] != [head]:
            print(f"ERROR: push reported success but git ls-remote shows origin {args.trunk} at "
                  f"{now[0] if now else 'nothing'} (exit {remote.returncode}), not {head}. Check the remote by hand; "
                  "the record was not updated.", file=sys.stderr)
            return EXIT_REFUSED
        problems = follow_up(tools, repo, args.pr, args.trunk, final)
        for problem in problems:
            print(f"WARNING (already landed): {problem}", file=sys.stderr)
        print(f"LANDED #{args.pr} {head[:7]} -> {args.trunk}")
        return EXIT_FOLLOW_UP if problems else EXIT_LANDED
    finally:
        try:
            refs.cleanup(tools)
        finally:
            lock.release()


def main(argv=None, *, runner=None, env=None, cwd=None):
    env = os.environ if env is None else env
    cwd = Path(os.getcwd() if cwd is None else cwd)
    try:
        args = parse_args(sys.argv[1:] if argv is None else argv)
        tools = Tools(runner if runner is not None else default_runner(str(cwd)))
        return land(args, tools, env, cwd)
    except SystemExit as stop:  # --help
        return stop.code if isinstance(stop.code, int) else EXIT_TOOL
    except UsageError as error:
        print(f"usage error: {error}", file=sys.stderr)
        return EXIT_TOOL
    except Refused as refusal:
        print(refusal, file=sys.stderr)
        return EXIT_REFUSED
    except ToolError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return EXIT_TOOL


if __name__ == "__main__":
    sys.exit(main())
