"""Check that a pull request stays inside one lane, using the ownership map in lanes.toml.

Every changed path (old and new side of renames, and deleted files) is classified by the first lanes.toml rule
whose glob matches it. The PR fails when a path matches no rule, when it touches more than one lane, or when its
branch name does not belong to the lane it touches. A paired-contract grant (PR label, or a commit trailer when
labels cannot be read) allows several lanes. A PR whose head is a promotion head (the trunk itself) is exempt,
but only when --head-repo and --base-repo are both given and name the same repository (a fork's branch of the
same name is checked like any other).

The map is read from the PR base commit, so a PR cannot loosen the rules it is judged by. Only when the base has
no lanes.toml (the bootstrap PR) is the head copy used. Only git plumbing reads run; nothing from the PR executes.

Usage:
  python tools/ci/lane_check.py --base <sha> --head <sha> --head-ref <branch>
      [--head-repo <owner/name>] [--base-repo <owner/name>] [--event-path <file>] [--repo <dir>]
      [--config-from-head]
--head-ref and --event-path fall back to GITHUB_HEAD_REF and GITHUB_EVENT_PATH.
Exit status: 0 pass, 1 policy failure, 2 usage, config or git error.
"""

import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass

try:
    import tomllib
except ImportError:  # Python < 3.11
    tomllib = None

CONFIG_PATH = "lanes.toml"
PASS, FAIL, ERROR = 0, 1, 2

TOP_KEYS = {"version", "trunk", "promotion_heads", "legacy_branch_prefixes", "paired_label", "paired_trailer",
            "lanes", "rule"}
LANE_KEYS = {"branch_prefix", "description"}
RULE_KEYS = {"glob", "lane"}
LANE_NAME = re.compile(r"[a-z][a-z0-9_-]*\Z")
TRAILER_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*\Z")
TRAILER_LINE = re.compile(r"([A-Za-z0-9][A-Za-z0-9-]*):(.*)\Z")


class ConfigError(Exception):
    pass


class GitError(Exception):
    pass


class UsageError(Exception):
    pass


@dataclass(frozen=True)
class Rule:
    glob: str
    lane: str
    regex: re.Pattern


@dataclass(frozen=True)
class Config:
    version: int
    trunk: str
    promotion_heads: tuple
    legacy_branch_prefixes: tuple
    paired_label: str
    paired_trailer: str
    lanes: dict  # lane name -> branch prefix
    rules: tuple


# --- globs -----------------------------------------------------------------------------------------------------

def _segment_regex(segment):
    out = []
    for char in segment:
        if char == "*":
            out.append("[^/]*")
        elif char == "?":
            out.append("[^/]")
        else:
            out.append(re.escape(char))
    return "".join(out)


def glob_regex(glob):
    """Compile a lanes.toml glob to a full-path regex.

    `**` as a whole segment is any number of segments (zero included); `*` is any run of characters except `/`;
    `?` is one character except `/`; everything else is literal. Matching is case-sensitive.
    """
    segments = []
    for segment in glob.split("/"):
        if not (segment == "**" and segments and segments[-1] == "**"):  # a/**/**/b is a/**/b
            segments.append(segment)
    parts = []
    last = len(segments) - 1
    for index, segment in enumerate(segments):
        if segment == "**":
            if index == last:
                parts.append("(?:[^/]+(?:/[^/]+)*)?" if index == 0 else "(?:/[^/]+)*")
            else:
                parts.append("(?:[^/]+/)*" if index == 0 else "/(?:[^/]+/)*")
        else:
            if index > 0 and segments[index - 1] != "**":
                parts.append("/")
            parts.append(_segment_regex(segment))
    return re.compile("".join(parts), re.DOTALL)


def classify(path, config):
    """The lane of the first rule whose glob matches `path`, or None when no rule does (unowned)."""
    for rule in config.rules:
        if rule.regex.fullmatch(path):
            return rule.lane
    return None


# --- config ----------------------------------------------------------------------------------------------------

def _require_str(value, where, allow_empty=False):
    if not isinstance(value, str) or (not allow_empty and not value):
        raise ConfigError(f"{where} must be a non-empty string")
    return value


def _require_str_list(value, where):
    if not isinstance(value, list):
        raise ConfigError(f"{where} must be a list of strings")
    return tuple(_require_str(item, f"{where} entry") for item in value)


def parse_config(text, source):
    """Parse and validate lanes.toml text. Raises ConfigError naming `source` on any problem."""
    if tomllib is None:
        raise ConfigError("Python 3.11 or newer is required (tomllib)")
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{source}: invalid TOML: {exc}") from None
    try:
        return _validate(data)
    except ConfigError as exc:
        raise ConfigError(f"{source}: {exc}") from None


def _validate(data):
    unknown = sorted(set(data) - TOP_KEYS)
    if unknown:
        raise ConfigError(f"unknown key(s): {', '.join(unknown)}")
    version = data.get("version")
    if type(version) is not int or version != 1:
        raise ConfigError(f"version must be the integer 1, found {version!r}")
    trunk = _require_str(data.get("trunk"), "trunk")
    promotion_heads = _require_str_list(data.get("promotion_heads", []), "promotion_heads")
    legacy = _require_str_list(data.get("legacy_branch_prefixes", []), "legacy_branch_prefixes")
    paired_label = _require_str(data.get("paired_label"), "paired_label")
    paired_trailer = _require_str(data.get("paired_trailer"), "paired_trailer")
    if not TRAILER_KEY.match(paired_trailer):
        raise ConfigError(f"paired_trailer {paired_trailer!r} is not a valid trailer key")

    lanes_table = data.get("lanes")
    if not isinstance(lanes_table, dict) or not lanes_table:
        raise ConfigError("[lanes] must declare at least one lane")
    lanes = {}
    for name, lane in lanes_table.items():
        if not LANE_NAME.match(name):
            raise ConfigError(f"lane name {name!r} must be lower-case letters, digits, '-' or '_'")
        if not isinstance(lane, dict):
            raise ConfigError(f"lanes.{name} must be a table")
        unknown = sorted(set(lane) - LANE_KEYS)
        if unknown:
            raise ConfigError(f"lanes.{name}: unknown key(s): {', '.join(unknown)}")
        prefix = _require_str(lane.get("branch_prefix"), f"lanes.{name}.branch_prefix")
        if not prefix.endswith("/"):
            raise ConfigError(f"lanes.{name}.branch_prefix {prefix!r} must end in '/'")
        _require_str(lane.get("description", ""), f"lanes.{name}.description", allow_empty=True)
        for other, other_prefix in lanes.items():
            if prefix == other_prefix:
                raise ConfigError(f"lanes.{name}.branch_prefix {prefix!r} duplicates lanes.{other}")
            if prefix.startswith(other_prefix) or other_prefix.startswith(prefix):
                raise ConfigError(f"lanes.{name}.branch_prefix {prefix!r} and lanes.{other} "
                                  f"{other_prefix!r} overlap")
        lanes[name] = prefix

    rules_list = data.get("rule")
    if not isinstance(rules_list, list) or not rules_list:
        raise ConfigError("at least one [[rule]] is required")
    rules = []
    for number, rule in enumerate(rules_list, 1):
        where = f"rule #{number}"
        if not isinstance(rule, dict):
            raise ConfigError(f"{where} must be a table")
        unknown = sorted(set(rule) - RULE_KEYS)
        if unknown:
            raise ConfigError(f"{where}: unknown key(s): {', '.join(unknown)}")
        glob = rule.get("glob")
        if not isinstance(glob, str) or not glob:
            raise ConfigError(f"{where}: glob must be a non-empty string (empty)")
        if "" in glob.split("/"):
            raise ConfigError(f"{where}: glob {glob!r} has an empty path segment")
        if all(segment in ("*", "**") for segment in glob.split("/")):
            raise ConfigError(f"{where}: glob {glob!r} is a catch-all; unowned paths must fail closed")
        lane = rule.get("lane")
        if not isinstance(lane, str) or lane not in lanes:
            raise ConfigError(f"{where} ({glob}): undeclared lane {lane!r}")
        rules.append(Rule(glob, lane, glob_regex(glob)))

    return Config(1, trunk, promotion_heads, legacy, paired_label, paired_trailer, lanes, tuple(rules))


# --- paired grant ----------------------------------------------------------------------------------------------

def has_trailer(message, key):
    """True when the message's last paragraph is a trailer block holding `key: <non-empty value>`.

    The subject paragraph is never a trailer block, and every line of the last paragraph must be a
    `Key: value` trailer or an indented continuation, as git itself requires.
    """
    text = message.replace("\r\n", "\n").replace("\r", "\n")
    paragraphs = [p for p in re.split(r"\n[ \t]*\n", text.strip("\n")) if p.strip()]
    if len(paragraphs) < 2:
        return False
    trailers = []
    for line in paragraphs[-1].split("\n"):
        if line[:1] in (" ", "\t") and trailers:
            trailers[-1][1] += " " + line.strip()
            continue
        match = TRAILER_LINE.match(line.rstrip())
        if not match:
            return False
        trailers.append([match.group(1), match.group(2)])
    return any(name == key and value.strip() for name, value in trailers)


def labels_from_event(payload):
    """Label names when the event payload carries `pull_request.labels` as a list, else None (unreadable)."""
    if not isinstance(payload, dict):
        return None
    pull_request = payload.get("pull_request")
    if not isinstance(pull_request, dict):
        return None
    labels = pull_request.get("labels")
    if not isinstance(labels, list):
        return None
    return [label["name"] for label in labels if isinstance(label, dict) and isinstance(label.get("name"), str)]


def load_event(path):
    if not path:
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError) as exc:
        raise UsageError(f"cannot read event payload {path}: {exc}") from None


# --- git -------------------------------------------------------------------------------------------------------

def git(repo, *args):
    try:
        result = subprocess.run(["git", "-C", repo, *args], capture_output=True, check=False)
    except OSError as exc:
        raise GitError(f"cannot run git: {exc}") from None
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip()
        raise GitError(f"git {' '.join(args)} failed: {detail}")
    return result.stdout


def resolve_commit(repo, rev, name):
    try:
        return git(repo, "rev-parse", "--verify", "--quiet", "--end-of-options", rev + "^{commit}").decode().strip()
    except GitError:
        raise GitError(f"{name} {rev!r} is not a commit in {repo}") from None


def read_blob(repo, commit, path):
    """The bytes of `path` at `commit`, or None when the commit has no such file."""
    entry = git(repo, "ls-tree", "-z", "--full-tree", commit, "--", path)
    if not entry:
        return None
    meta = entry.split(b"\t", 1)[0].split()
    if len(meta) != 3 or meta[1] != b"blob":
        return None
    return git(repo, "cat-file", "blob", meta[2].decode())


def changed_paths(repo, base, head):
    out = git(repo, "diff", "--name-only", "--no-renames", "--no-relative", "--no-ext-diff", "--no-textconv",
              "-z", f"{base}...{head}", "--")
    return sorted({p for p in out.decode("utf-8", "surrogateescape").split("\0") if p})


def commit_messages(repo, base, head):
    shas = git(repo, "rev-list", f"{base}..{head}").decode().split()
    messages = []
    for sha in shas:
        raw = git(repo, "cat-file", "commit", sha).decode("utf-8", "replace")
        messages.append(raw.split("\n\n", 1)[1] if "\n\n" in raw else "")
    return messages


# --- check -----------------------------------------------------------------------------------------------------

def load_config(repo, base, head, from_head):
    if from_head:
        print(f"notice: --config-from-head: judging with the head's {CONFIG_PATH}, not the base's")
        source = head
    else:
        source = base
        if read_blob(repo, base, CONFIG_PATH) is None:
            print(f"notice: base {base[:12]} has no {CONFIG_PATH} (bootstrap PR); using the head copy")
            source = head
    blob = read_blob(repo, source, CONFIG_PATH)
    if blob is None:
        raise ConfigError(f"{CONFIG_PATH} not found at {source[:12]}")
    where = f"{source[:12]}:{CONFIG_PATH}"
    print(f"config: {where}")
    return parse_config(blob.decode("utf-8"), where)


def branch_lane(head_ref, config):
    """(lane, legacy): the lane the branch belongs to, or (None, True) for a legacy prefix, or (None, False)."""
    for lane in sorted(config.lanes):
        if head_ref.startswith(config.lanes[lane]):
            return lane, False
    if any(head_ref.startswith(prefix) for prefix in config.legacy_branch_prefixes):
        return None, True
    return None, False


def paired_grant(config, payload, messages):
    """(granted, how) where `how` says which source decided."""
    labels = labels_from_event(payload)
    if labels is not None:
        granted = config.paired_label in labels
        return granted, f"labels are readable; label '{config.paired_label}' {'present' if granted else 'absent'}"
    granted = any(has_trailer(message, config.paired_trailer) for message in messages)
    return granted, (f"labels unreadable; '{config.paired_trailer}:' trailer "
                     f"{'found' if granted else 'not found'} in base..head commits")


def same_repo(head_repo, base_repo):
    """True only when both `owner/name` values are given and equal, ignoring case."""
    return bool(head_repo and base_repo) and head_repo.casefold() == base_repo.casefold()


def check(repo, base, head, head_ref, payload, from_head=False, head_repo=None, base_repo=None):
    base = resolve_commit(repo, base, "base")
    head = resolve_commit(repo, head, "head")
    print(f"base {base[:12]}  head {head[:12]}  head ref '{head_ref}'")
    config = load_config(repo, base, head, from_head)

    if head_ref in config.promotion_heads:
        if same_repo(head_repo, base_repo):
            print(f"PASS: '{head_ref}' is a promotion head of {base_repo}; lane checks do not apply")
            return PASS
        print(f"notice: '{head_ref}' is named like a promotion head, but head repo {head_repo or '(not given)'} "
              f"is not base repo {base_repo or '(not given)'}; checking it like any other PR")

    paths = changed_paths(repo, base, head)
    if not paths:
        print("PASS: no changed files between the merge base and head")
        return PASS

    failures = []
    lanes_touched = set()
    unowned = []
    print(f"changed files ({len(paths)}):")
    for path in paths:
        lane = classify(path, config)
        print(f"  {path} -> {lane or 'UNOWNED'}")
        if lane is None:
            unowned.append(path)
        else:
            lanes_touched.add(lane)
    touched = ", ".join(sorted(lanes_touched)) or "none"
    print(f"lanes touched: {touched}")
    if unowned:
        failures.append(f"{len(unowned)} path(s) match no lanes.toml rule (unowned): {', '.join(unowned)}")

    lane, legacy = branch_lane(head_ref, config)
    if lane:
        print(f"branch lane: {lane}")
    elif legacy:
        print("branch lane: none (legacy branch prefix; files must still sit in one lane)")
    else:
        prefixes = ", ".join(f"{config.lanes[name]}..." for name in sorted(config.lanes))
        failures.append(f"branch name '{head_ref}' is not one of {prefixes}")

    granted, how = paired_grant(config, payload, commit_messages(repo, base, head))
    print(f"paired grant: {how}")
    if granted:
        print(f"paired-contract: {touched}")
    else:
        if len(lanes_touched) > 1:
            failures.append(f"touches {len(lanes_touched)} lanes ({touched}); split the PR or pair it "
                            f"(label '{config.paired_label}')")
        elif lane and not lanes_touched <= {lane}:
            failures.append(f"branch lane is {lane} but the files belong to {touched}")

    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        return FAIL
    print(f"PASS: lanes {touched}")
    return PASS


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--base", required=True, help="PR base commit")
    parser.add_argument("--head", required=True, help="PR head commit")
    parser.add_argument("--head-ref", default=None, help="PR head branch name (default: $GITHUB_HEAD_REF)")
    parser.add_argument("--event-path", default=None, help="GitHub event JSON (default: $GITHUB_EVENT_PATH)")
    parser.add_argument("--head-repo", default=None, help="PR head repository, owner/name")
    parser.add_argument("--base-repo", default=None, help="PR base repository, owner/name")
    parser.add_argument("--repo", default=".", help="git directory to read (default: current directory)")
    parser.add_argument("--config-from-head", action="store_true",
                        help="judge with the head's lanes.toml instead of the base's (local use only)")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return PASS if exc.code == 0 else ERROR
    head_ref = args.head_ref if args.head_ref is not None else os.environ.get("GITHUB_HEAD_REF", "")
    event_path = args.event_path if args.event_path is not None else os.environ.get("GITHUB_EVENT_PATH", "")
    try:
        if not head_ref:
            raise UsageError("no head ref: pass --head-ref or set GITHUB_HEAD_REF")
        payload = load_event(event_path)
        return check(args.repo, args.base, args.head, head_ref, payload, args.config_from_head,
                     args.head_repo, args.base_repo)
    except UsageError as exc:
        print(f"ERROR (usage): {exc}")
    except ConfigError as exc:
        print(f"ERROR (config): {exc}")
    except GitError as exc:
        print(f"ERROR (git): {exc}")
    except UnicodeDecodeError as exc:
        print(f"ERROR (config): {CONFIG_PATH} is not UTF-8: {exc}")
    return ERROR


if __name__ == "__main__":
    sys.exit(main())
