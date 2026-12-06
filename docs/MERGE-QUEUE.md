# Merge queue: how work lands on build/windows-first

## The rule

- Only **Kitguide Lead** moves `build/windows-first`, and only with `tools/ci/land.py`.
- One queue, first in, first out: the oldest **ready** PR into the trunk lands first. A PR is ready when its
  review, its tests and its CI are all green on its exact head SHA. A PR that is not ready never blocks the queue.
- Fast-forward only. There is no force option, nothing is rebased or merged by the tool, and the GitHub merge
  API is never used. If the trunk moved, the PR is rebased by its lane and reviewed and tested again.
- Merges to `main` and releases stay with the owner. `land.py` cannot push anywhere but the trunk, and refuses a
  `--trunk` of `main`, `master`, a release tag (`v1...`) or `release/...` (exit 2).
- Every `origin` fetch and push URL (including any `pushurl` or `insteadOf`) must name the `--repo` it checks, by ssh or https; otherwise it stops before fetching (exit 2).

## How Lead runs it

From a clone of the repo, with `gh` signed in:

```
KITGUIDE_ROLE=lead python tools/ci/land.py --pr 42 --dry-run   # every check, nothing pushed or written
KITGUIDE_ROLE=lead python tools/ci/land.py --pr 42             # land it
```

Options: `--repo owner/name` (default: from the `origin` URL), `--trunk` (default `build/windows-first`),
`--slices-root DIR` (default `$KITGUIDE_SLICES_ROOT`, else `/workspace/waypoint/runs/slices`) or
`--slice-dir DIR` when more than one record claims the branch, `--require NAME` (repeatable; default the
`windows` and `lane-ownership` jobs).

It refuses, naming the rule, unless all of these hold:

| Rule | Must be true |
|------|--------------|
| R1 | `KITGUIDE_ROLE=lead` (a speed bump, not security) |
| R2 | no other landing holds `<git-common-dir>/kitguide-land.lock`; a stale lock is deleted by hand |
| R3 | the PR is open, not a draft, targets the trunk and is not from a fork |
| R4 | exactly one `<slice>/record.json` has the PR head branch as the first word of `branch`; `reviewed_sha` == `tested_sha` == PR head SHA; the last review of that SHA says `Approve` (or `review_verdict` is `Approve`); stage is not `blocked`, and not `pushed` with `pushed_sha` == that SHA (already landed) |
| R5 | on that SHA, the latest run of each required check succeeded, and no other check failed or is still running |
| R6 | no older open PR into the trunk is ready (otherwise: "land #K first"); a list that hits the 1000-PR cap, or a slices root that cannot be read (even with `--slice-dir`), refuses |
| R7 | origin's `pull/N/head` is still that SHA, the fetched trunk is not already that SHA, it is a fast-forward of the trunk, and no commit in `trunk..head` is a merge commit (a merge of the trunk into the PR, an octopus, or one anywhere in the range: "contains merge commit(s) ...: rebase onto the trunk so the history stays linear"); if the merge commits cannot be listed, it refuses |
| R8 | the lane check passes when re-run from the fetched trunk's own `tools/ci/lane_check.py` with the PR's labels (CI runs the PR's own workflow, which the PR could edit); no checker on the trunk refuses |
| R9 | nothing changed during the checks: after the (slow) lane check, R3 to R7, the labels and the `origin` URLs are sampled again and must equal the first sample (PR head, branch, base and state, record contents, CI, FIFO, labels, trunk SHA); otherwise "changed during the checks: <fields>; nothing pushed; run again" |

Then it runs `git push origin <sha>:build/windows-first` with the final sample's SHA and checks `git ls-remote`
shows it. A rejected push is reported and not retried. After landing it marks the slice record `pushed`
(`pushed_sha`, `landed_pr`, `updated_at`) only if the file still equals the gated record, comments on the PR with
the SHA, review, tests and CI run links, closes the PR only if a fresh read shows it `OPEN` at the landed SHA, and
prints `LANDED #N <sha7> -> build/windows-first` for the ping. Fetches go into private
`refs/kitguide-land/<pid>/*` refs, never the shared `FETCH_HEAD`, and are deleted on the way out.

**Accepted residual window.** State is re-sampled once, seconds before the push; a change after that is accepted.
The server still rejects a push that is not a fast-forward of the trunk as it is then, and the PR is closed only
if it is still open at the landed SHA, so a newer push to the PR is left open (exit 3), never hidden.

Exit codes: `0` landed (or dry run green), `1` refused or push rejected, `2` usage or tool error, `3` landed but
the record, comment or close step failed or was skipped as unsafe: the record changed after the gate, or the PR
head moved or could not be re-read (fix that step by hand; do not land again).

## How lanes use it

1. Branch from the current trunk and open a PR **into `build/windows-first`** from this repository.
2. Keep your slice `record.json` honest: `branch` starts with the PR head branch name; `reviewed_sha` and
   `tested_sha` are the full head SHA; the reviewer's `Approve` is recorded against that same SHA.
3. Wait for CI (`windows`, `lane-ownership`) to go green on that SHA, then tell Lead the PR is ready.
4. Any new push (fixes, rebase) makes a new SHA: review, tests and CI must be redone on it before it can land.
5. If Lead reports R7 "rebase onto origin/build/windows-first" (the trunk moved) or "contains merge commit(s)"
   (never merge the trunk into your branch), rebase onto the trunk, push, and go back to step 2.

Lanes never push to the trunk themselves. `--dry-run` shows what would block a PR (expect R1 unless you are Lead).
