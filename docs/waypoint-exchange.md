# Waypoint file exchange

Waypoint does not write on this PC. Importing a file fills the feature-plan
review list. It does not install an addon, change a protected choice, or read
your private notes.

## Inbox

Create `%USERPROFILE%\Downloads\Waypoint`, or use **Tools & settings → Create
inbox folder**. Kitguide does not create that folder on its own, and it never
edits or deletes the files there.

When Kitguide opens, and again when its window regains focus, it looks for
`feature-plan-proposals*.json` and `waypoint-suggestions*.json`. A new or
changed file (compared by sha256, stored in Kitguide's own data folder) shows
a banner: **New Waypoint proposals (N) · Review**, plus **Dismiss** while a
draft from one of those files is open.

**Review** loads those files into the same list as a manual import. Stale rows,
**Accept selected**, and **Undo last accepted batch** work the same way.
Each proposals file is its own draft: Review loads the oldest one (by
`generated_at`, then file name) and the banner stays up for the rest, which
load on the next Review. Proposal files are never merged, truncated or
de-duplicated against each other. While a draft still has rows to accept,
Review keeps it open and does not replace it. If that draft is out of date
(the plan or your addons changed), or the file it came from has changed or is
gone, Review says so and offers **Discard stale draft**. That clears only that
draft, marks no other file seen, and reviews the inbox again, so a file
Waypoint overwrote with new contents loads as a new file. The same applies to
an out-of-date draft from a manual import or a Codex draft. Suggestions files go straight to
**Suggested addons**. A file is marked seen only after it has been applied or
rejected with a reason. A file that fails while being applied stays new.
**Dismiss** sets the open draft aside by marking only that draft's file as
seen. Files waiting behind it, and any file you have not opened, stay new.
Nothing is applied or installed
until you accept a row, or you use **Open install** and the normal install dialog.

An invalid file is listed on the banner with the reason. It does not stop the
other files from loading. Each file is read once, up to 256 KB plus one byte,
and the same bytes are hashed and imported. A larger file is listed as too
large and hashed by those first bytes, so once Review reports it, it is not
listed again until it changes. A file that
disappears while it is being read is listed as unreadable. If the inbox, or
any folder above it, is a link or reparse point, Kitguide does not read it.

## Professions: cooldowns

A profession cooldowns file from Waypoint (`profession-cooldowns*.json`) goes in the same
inbox folder. Kitguide reads it, read-only, and lists each character's cooldowns in the
**Cooldowns** section of the **Professions** page, soonest first (ties by cooldown name, then
character), with the time in Central Time (CT) or **Ready** once it has passed. The page needs
no game installation. The file never makes a banner, never changes your feature plan, and is not
marked seen: the newest valid file is simply shown. A file that is a link, too large, not valid or
from a newer version is skipped with a plain reason and never hides a valid one. Kitguide does
nothing in the game with it.

## Professions: skills

A profession skills file from Waypoint (`profession-skills*.json`) goes in the same inbox folder.
Kitguide reads it, read-only, in the **Skills** section of the **Professions** page, after
Cooldowns: for each character, its current skill in each profession (with the max when saved),
when it was updated in Central Time (CT), and a daily history of each day's first and last skill,
exactly as saved and newest day first (the newest 30 days, less any with no saved skills, and a note
when the file has older days). The date is the player's
own calendar day as saved. Nothing is worked out from the numbers, and gold is never shown. A
value the file does not have shows as not saved, never as 0. As with cooldowns, the newest valid
file is shown, nothing is marked seen, and a file that is a link, too large, not valid or from a
newer version is skipped with a plain reason and never hides a valid one. Text with a control
character, C1 (U+0080 to U+009F) included, makes a file not valid. Kitguide does not
check `updated_ct` against `updated`, because it never reads `updated_ct`: it shows `updated`
in CT itself.

## Raid readiness

A raid readiness file from Waypoint (`raid-readiness*.json`) goes in the same inbox folder.
Kitguide reads it, read-only, on its own **Raid readiness** page (no game installation needed):
for each character, the lowest equipped durability as a whole percent, bags as free/total, the
instance runs with their entered and left times in Central Time (CT) or **still in**, and that
character's cooldowns, taken from the cooldowns file above by display name. Polestar's saved
attunement list is shown as saved text, in saved order, under **Polestar to-do, unverified**: it is
never shown as progress and nothing is counted from it. A value the file does not have shows as
not saved, never as 0. As with skills, the newest valid file is shown, nothing is marked seen, and
a file that is a link, too large, not valid or from a newer version is skipped with a plain reason.
Kitguide does not check `entered_ct` or `left_ct` against `entered` and `left`, because it never
reads them: it shows the epochs in CT itself.

## Reading the plan without Export

Waypoint may read the saved plan directly from Kitguide's local data folder,
read-only: `%LOCALAPPDATA%\io.addonwell.desktop\libraries\`. The plan file is
named from the game folder and ends in `.features.json`. That read makes
**Export plan** optional. The local file still holds private notes. The
exported `feature-owner-map` does not.

`collection_digest` in an export is the SHA-256 of the exact bytes that
**Export collection** writes for the full collection, as the contract defines
it. It is `null` when no collection can be exported. It matches Waypoint's own
hash only if the collection file Waypoint saw is that full, default export.

An export file holds at most 30 features and at most 256 KiB. Further features
are written beside it as `feature-owner-map-2.json`, and so on. Every addon in
an export has a name and a folders list, and a publisher URL unless it is an
external addon with at least one folder. An addon with neither a publisher
URL nor an external folder has no public identity, so it is left out of the
export (the feature is exported without that owner or supporting addon).

Open **Tools & settings**, then **Edit feature plan**, for the manual buttons.

## Export the plan

Choose **Export plan** and save `feature-owner-map.json` where you want it.
Attach that file in the Waypoint chat. Kitguide refuses to save into
`Downloads\Waypoint`, which is the inbox for files coming from Waypoint. If the
export needs numbered files (`feature-owner-map-2.json`, …) and any of them
already exist, Kitguide asks before replacing them. Cancelling writes nothing.

The file lists each feature's name, job, owner, supporting addons, and whether
the choice is protected or hidden. Addons are identified by publisher URL and
folder name. Kitguide's internal package ids are not in the file. Private
notes are not in the file.

## Import proposals

Download the file Waypoint gives you, then choose **Import Waypoint proposals**
and select it.

A `feature-plan-proposals` file uses the same review as **Draft with my ChatGPT
subscription**. Tick the rows you want, choose **Accept selected**, and use
**Undo last accepted batch** if you change your mind. Accepting a row protects
it, the same way an accepted Codex draft does. Your private notes stay on the
feature.

Rows that do not match the current feature (`expect_before`) are marked
**Stale** and are not applied. Protected and hidden features are skipped, and
the reason is listed above the review. If the file was based on an older
export, Kitguide says so and still lets you review the rows that match.

A draft holds one change per feature. If a file has several proposals for the
same feature, the first one that can be reviewed is used (if none can, the
first in the file, with its own reason). The others are listed as not applied;
importing the file again would not apply them, because the accepted row is
protected, so Waypoint should send them separately.

A `waypoint-suggestions` file, and any proposal that names an owner or
supporting addon you do not have installed, goes to **Suggested addons**. That
list shows the reason, the evidence links, and any overlap notes. **Open
install** is the only action. It opens the usual add-addon flow with the
publisher URL filled in. You still choose the release.

Importing proposals replaces the current unaccepted draft. Suggested addons
are merged, not replaced: a proposals file and a suggestions file add to the
same list, and the result is the same whichever file is imported first. Each
addon is listed once, matched by publisher URL (or by its folder names, in any
order, for an external addon). Distinct reasons are kept once each, in sorted
order. Evidence and overlap notes are combined without repeats. For a single
value such as `recommendation` or `version_seen`, a given value wins over a
missing one; if two files disagree, the same one is always chosen. The
strongest overlap rating is kept. The list is sorted by addon name. Rows are
not removed yet; that is a follow-up.

## Protection

Features stay protected unless you mark one open yourself in Kitguide.
Waypoint files cannot unprotect anything:

- `after.protected: false` in a proposal is ignored. Any Waypoint row you
  accept is saved as protected.
- `after.protected: true` and `after.hidden: true` are kept when you accept
  the row.
- `null` for `protected` or `hidden`, in `after` or in `expect_before`, is
  treated as if the field were left out.
- A feature that is already protected or hidden is skipped on import, so a
  second import cannot change a row you accepted earlier.

There is no separate "open to Waypoint" setting. Only a save made in
Kitguide itself can mark a feature open. A save from the feature editor
protects the feature.

## Limits

A file must be 256 KB or smaller and contain at most 30 proposals or
suggestions. `based_on_plan_revision` and `expect_before` may be null when
there is no earlier export and the feature is new. A null revision does not
show an "older export" note. Evidence of kind `files` or `savedvariables` does
not need a link. `page` and `community` evidence still needs an allowlisted
HTTPS link. Proposal and suggestion ids use Waypoint's pattern
`^[a-z0-9][a-z0-9._-]{1,79}$` (2 to 80 characters, dots allowed). Feature
keys, including `gap_feature`, use `^[a-z0-9_-]{1,80}$` (no dots).
Surrounding spaces are not trimmed, so `" pp_1"` is rejected. An
`add_feature` proposal may leave out `after.name` (or leave it blank); the name
then comes from the feature key, with underscores as spaces (`bag_sorting`
becomes "bag sorting"). If that leaves no name, only that row is listed as
not applied.

Publisher links must use HTTPS, with no query string, and a host of
`curseforge.com`, `github.com`, `wowinterface.com`, or `wago.io` (`www.` is
accepted). The current install flow still resolves GitHub and CurseForge
links. A Wago or WoWInterface suggestion can be opened in that flow, but those
publishers are not resolved there yet. Lines named `settings_to_change` are
ignored. See **Protection** above for how `protected` and `hidden` are used.

Kitguide does not add limits of its own to Waypoint's schema. Evidence,
sources, overlap notes and `settings_to_change` have no item limit (each
settings line can be up to 300 characters). `overlap.rating` and
`overlap.with[].detail` are optional. `generated_at` may end in `Z`,
`+00:00` or `-00:00`. `based_on_plan_revision` is compared as written. A
publisher link that the install flow cannot resolve, such as a GitHub user
page, is kept as written instead of failing the file. Kitguide still
rejects folder names that contain a path, links with a backslash, and text
with control characters.

## Contract

The contract is vendored unaltered in `contract/waypoint-v1/`: the official
kitguide-data vendor-set (exchange schemas, their examples, and the companion
v2 and v3 schemas, and the profession cooldowns, profession skills and raid readiness schemas and examples) plus the README, seed and
schemas this repo already carried, copied from kitguide-data bd34e44 (see
`contract/waypoint-v1.SOURCE.md`). It is the only schema copy in this
repository. Do not edit it here; copy a newer kitguide-data vendor-set over it
instead. `tests/test_feature_exchange.py` checks the files' sha256 values and
the official vendor-set digest, validates the vendored examples and Kitguide's
exports against those schemas, and checks that the importer accepts the
vendored examples. `tests/test_contract_no_owner_name.py` checks that no word
in `contract/` is the owner's first name, by hash only. Kitguide's own small
test files are in `tests/fixtures/exchange/`.
