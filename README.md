# Kitguide for Windows

Part of **[Kitguide](https://github.com/runeops/kitguide)**.

Kitguide is a Windows addon manager for WoW Forever. Review exact versions and
publisher notes, apply updates, and launch the game through Battle.net. Start with
your own collection using GitHub and CurseForge releases.

**Release status:** Windows preview. The preview installer targets
Windows x64, and ordinary use requires no Python, Node, or Codex setup.

## Get the preview

1. Sign in to GitHub. On this repository's **Actions** tab,
   open **Windows preview** and select a successful run for the commit you want.
2. Download **Kitguide-Windows-preview** from the run's **Artifacts** section.
   Extract the download. It contains the setup executable and
   `windows-acceptance.json`, the packaged-engine test record for that build.
3. Where your Windows policy permits unsigned preview installers, run
   `Kitguide-*-Windows-Preview-setup.exe` and open Kitguide from the Start menu.
   The installer bundles the engine and a WebView2 bootstrapper. If WebView2 is
   missing, its installation requires internet access.

Artifacts are kept for 14 days. Use a newer successful run if an artifact has
expired. See the [Windows preview workflow](.github/workflows/windows.yml).

## Get started

1. **Choose your game.** Select your WoW Forever installation. A fresh setup has
   no selected game or addons and ships with zero addon files.
2. **Build your collection.** Add a GitHub or CurseForge project link, import a
   collection and select the additions you want, or review existing addons
   through the discovery flow.
3. **Review updates.** Open **Updates** to check installed and proposed versions,
   publisher notes, and the public release link when available. Choose
   **Update Selected** or **Update All**. Browse the saved collection while a
   check runs and return to the update results to see progress for each addon.
   If an update needs attention, its result explains the next action.
4. **Play.** Choose **Update All & Play** to apply the displayed updates and
   launch through Battle.net after they succeed. If Battle.net needs you to sign
   in, update the game, or confirm an action, Kitguide leaves that step visible.

Close WoW and other addon managers normally before installing, updating,
removing, or recovering addon files. Review any unfinished releases in the update
results and retry them when ready. For an interrupted file change, open **Review
recovery** in **Tools & settings**. Kitguide compares the affected folders with
the recorded versions and explains if any folder needs attention. When the
evidence matches, you can restore the previous folders and ownership, then see
the dated recovery receipt. **Update All & Play** reports installation and
Battle.net launch separately. The optional AI brief has its own result.

**Tools & settings → Undo a completed change** shows recent verified updates and
removals. Review the previous versions and exact folder changes before choosing
Undo. Kitguide rechecks the installed files, retained copies, and dependencies
before restoring addon files and ownership. Your saved settings are kept and
the restored addons can receive future updates normally.

Open **Installed change history** from Updates or Collection to read the last 50
recorded updates for the selected installation offline. Each entry shows the
installed version change and whether the saved notes cover the release, an
interval of published versions, or a publisher link for further reading.

**Tools & settings → Kitguide storage** shows how much room Kitguide's saved downloads
and recovery copies use. Kitguide checks space before downloading, reviewing,
and placing addon files. It can reuse an exact GitHub ZIP when the publisher
provides a SHA-256 checksum and the saved copy passes review.

## Characters and guild

Today, Professions, Raid readiness, and Alt roster read files Waypoint saves in
your **Waypoint inbox** folder (shown in **Tools & settings**). Kitguide only
reads them and never acts in the game.

- **Today** builds a coach prompt for the character you choose from those files,
  your loaded collection, and, if you include guild data, your guild sharing
  status. Copy it into ChatGPT or another chatbot. With the optional **ChatGPT
  sign-in** on Today, you can also ask the coach in the app. Each copied prompt
  and in-app ask is recorded in **What Kitguide shared**, on this PC only, and an
  in-app ask is sent only after it is recorded. Answers show which facts they
  cite, and checked citations expand to each fact's source and when it was
  observed. The coach only gives advice and never acts in the game.
- **Professions** lists each character's profession cooldowns with the time
  each is ready, and their profession skills with the saved daily history. The
  Professions button counts the cooldowns that are ready now, from the saved
  cooldowns file.
- **Raid readiness** shows, for each character, the lowest equipped durability,
  free bag space, the saved Polestar to-do list (unverified), instance runs, and
  profession cooldowns. It names characters with low durability or bag space.
- **Alt roster** lists your characters from the profession skills file with
  their newest saved gold, when each was last saved, and their professions, then
  what changed since the previous saved day and a gold trend.
- **Guild** shows your guild's addons side by side. The You column comes from
  your loaded collection, and its cells show "On this PC" with no age. Pair
  this PC with a guild hub using your guild id and invite code to see
  guildmates who share their addons, as Member A, Member B, and so on. Their
  readable cells show the source and how old it is; unreadable ones show
  neither. **Turn on sharing** adds your own addon list after you review
  exactly what will be shared. **Leave and forget me** asks the guild hub to
  forget you and clears your guild data on this PC. **Clear this PC only**
  clears it without contacting the guild hub. Its **Guild sharing** panel, also
  in **Tools & settings**, shows Kitguide's saved sharing status. If that status
  can't be read, the panel says so, what to try, and the details.

## Publisher downloads and existing addons

- **GitHub and CurseForge.** Kitguide uses publisher releases. In **Tools &
  settings**, choose Automatic or an installed Firefox, Edge, or Chrome for
  supported browser-assisted downloads. The helper runs with a temporary
  browser profile.
- **Manual download.** If the publisher requires verification or interaction,
  open the exact release page from the update results. When the publisher provides
  a SHA-256 checksum, import the matching ZIP to resume the selection. For files
  without a publisher checksum, retry the exact release or review the ZIP using
  the separate import flow. Both options work without a browser extension.
- **Switching managers.** Review discovered folders and their publisher evidence
  before choosing **Manage selected addons**. Adoption records the chosen
  ownership without rewriting addon files. **Change update publisher** sets the
  source for the next update. Kitguide keeps other managers' records intact.
- **Collection sharing.** A recipe shares public publisher identities, update
  channels, and any chosen release references. Separate GitHub ZIP families from
  the same repository stay separate, such as Spoken and its English audio packs.
  Recipients can require the exact shared versions, then preview and choose which
  missing addons to add. Ambiguous matches need review. Older recipe files and
  lists of publisher links still import. Recipe files omit addon ZIPs, local
  paths, settings, and character data.

## Settings, recovery, and optional AI

Kitguide keeps existing game settings during ordinary addon updates and records
its own transactions for recovery. Its collection and recovery data are scoped
to the selected installation. Feature owners are editable notes about which
addons lead or support a function. Editing the plan leaves game settings as they
are. You can export that plan, or import a Waypoint proposals file you moved
yourself. See [Waypoint file exchange](docs/waypoint-exchange.md).

Optional AI release briefs and feature drafts use your existing ChatGPT sign-in
through the Codex CLI. Release briefs summarize public publisher notes and
feature drafts are available for review. Today's Coach chat uses its own
optional ChatGPT sign-in in the app and records each ask before sending it.
Installation, updates, and recovery work with AI disabled.

## Kitguide Data and Waypoint proposals

- **[Kitguide Data](https://github.com/runeops/kitguide-data)** is Kitguide's
  read-only data layer. Its coach, Waypoint, tracks character progress, reports
  daily, and researches addon trends and capabilities.
- **Kitguide** manages the feature plan. Addon changes require you to start
  them through the usual install, update, or removal controls.
- **Bundled parser (planned).** The App will ship the exact same pinned Kitguide
  Data parser and run it locally. There is never a second parser.

The App and Kitguide Data exchange versioned files, not a live API. Export a
feature plan without private notes and import Waypoint proposals into the
existing draft review. The review identifies unresolved addon matches and edits
that conflict with your current plan. Protected and hidden features are skipped.
A manual import replaces the current unaccepted draft. **Waypoint inbox** review
keeps a draft that still has rows to accept open instead of loading another file
(details in [Waypoint file exchange](docs/waypoint-exchange.md)). You choose
which proposals to accept and whether to undo accepted changes. Suggested
addons from supported publishers open the normal Install flow. The handoff needs
only local files, with no service, shared Git sync, or keys.

## Build and verify

The desktop uses React, Tauri, and Rust with a bundled engine for the shared
addon workflow. To build from source, use Windows x64, Microsoft C++ Build Tools
with the Windows SDK, Node 24, Python 3.12, and stable Rust targeting MSVC.
Follow the workflow's build environment setup before running
`tools/build_windows.ps1`. The same workflow runs the interface, workflow, and
native command tests. See the [build script](tools/build_windows.ps1) and
[test directory](tests/).

The [packaged-engine acceptance test](tests/desktop_packaged_acceptance.py)
checks the bundled engine with Python, Node, and Codex absent from its PATH. It
installs, updates, and removes a disposable local ZIP addon. It reviews and
restores an interrupted journal, undoes a completed update and removal, and
checks that saved settings are preserved.
CI artifacts document that check. Before a stable release, the project
still needs a signed installer and acceptance on a clean Windows account using
a chosen WoW installation, with real addon installation, updates, and the
manual publisher route. CI fixtures do not certify in-game compatibility or
publisher access.

## Feedback and third-party software

Report preview feedback through this repository's issues. Include the
build or run, steps to reproduce, and the exact message you saw. Keep personal
paths, credentials, SavedVariables, and raw logs out of reports.

Addons are fetched from their publishers and remain subject to their terms.
The preview bundles no third-party addon files. See the
[browser helper notices](tools/firefox-runner/THIRD-PARTY.md).
