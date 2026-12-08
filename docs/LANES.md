# Lanes

Every tracked path belongs to exactly one lane. `lanes.toml` at the repository root is the map, and the
`lane-ownership` CI job (`.github/workflows/lanes.yml`, running `tools/ci/lane_check.py`) checks every pull
request against it.

| Lane  | Branch prefix | Owns (current paths, provisional until the rename slice) |
|-------|---------------|-----------------------------------------------------------|
| app   | `lane/app/`   | `tools/**` (except `tools/ci/`), `tests/**` (except below), `config/**`, the vendored `design/**` and `design.lock.json`, Windows acceptance docs |
| coach | `lane/coach/` | `contract/**`, exchange and outbox fixtures, `tests/schema_check.py`, `tests/test_contract_*.py`, `docs/waypoint-exchange.md` |
| rails | `rails/`      | `.github/**`, `tools/ci/**`, `lanes.toml`, `tests/test_lane_*.py`, `tests/test_land*.py`, root `*.md`, handoffs and process docs |

## What the check enforces

1. **Promotion heads pass.** A PR whose head branch is the trunk itself (`build/windows-first`) is exempt,
   only when its head repository is the base repository. A fork's branch of that name is checked as usual.
2. **Every changed path has a lane.** The first `[[rule]]` whose glob matches wins. A path that matches no
   rule is *unowned* and fails the PR. Deleted files and both sides of a rename count.
3. **One lane per PR.** A PR may touch only one lane.
4. **The branch names the lane.** `lane/app/…` may only touch app paths, `lane/coach/…` coach paths,
   `rails/…` rails paths. Legacy `slice/…` branches have no branch lane, but must still stay in one lane.
   Any other branch name fails.
5. **Paired contracts.** A change that must cross lanes (for example a contract change plus its reader) is
   allowed when the PR carries the `paired-contract` label. Unowned paths and unknown branch names still fail.

Only the PR's own commits count: the diff is `base...head` (from the merge base).

## Paired grant: label first, trailer as fallback

- When the event payload shows the PR's labels, the `paired-contract` label alone decides. A trailer is
  ignored, so removing the label revokes the grant.
- When labels cannot be read (run by hand, no payload), a commit in `base..head` whose message ends with a
  trailer paragraph holding `Paired-Contract: <reason>` grants it. The key is case-sensitive, the value must
  not be empty, and a matching line anywhere but the last paragraph does not count.

The output says which source decided.

## The map judges itself from the base

The job checks out the PR base next to the head and runs the **base's** `lane_check.py` with the **base's**
`lanes.toml`, so a PR cannot loosen the rules or the checker it is judged by. A change to `lanes.toml` takes
effect for the PRs opened after it lands. Only the bootstrap PR (the base has neither file) uses the head copy,
with a notice.

## What the CI job cannot stop

A `pull_request` workflow runs the definition from the PR's own merge revision, so a PR could edit `lanes.yml`
into a no-op that still reports `lane-ownership`. Such a PR touches `lanes.yml`, `tools/ci/lane_check.py` or
`lanes.toml`, so it is rails-owned and judged by Lead's review. The landing tool (KG-03b) also re-runs this same
checker from the trunk's copy against the exact PR head before every fast-forward, so a neutered workflow
cannot land.

## Adding or moving paths

- New files under an owned tree need nothing. A new top-level file or folder needs a rule in `lanes.toml`
  (a rails PR), or the PR adding it fails as unowned.
- Put specific rules above broad ones: `tools/ci/**` (rails) must stay above `tools/**` (app).
- Catch-all globs (`**`, `*`, `**/*`) are rejected so unowned paths keep failing closed.
- `tests/test_lane_check.py` fails when any tracked file has no lane, so the map cannot drift from the tree.

## Running it locally

```
python -B tools/ci/lane_check.py --base origin/build/windows-first --head HEAD --head-ref lane/app/my-slice
```

Add `--config-from-head` to try an edited `lanes.toml` before it lands, and `--event-path <file>` to replay a
GitHub event payload. Exit status: 0 pass, 1 policy failure, 2 usage, config or git error.
