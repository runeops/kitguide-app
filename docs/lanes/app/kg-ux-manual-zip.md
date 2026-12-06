# KG-UX-manual-zip (app lane)

Branch `lane/app/kg-ux-manual-zip-pub`, base 2c3a00f. From a live report on 2026-12-05: BugGrabber v12.1.3 (CurseForge, `!BugGrabber-v12.1.3.zip`).

- Root cause: the background download name check in `publisher_browser.validate` refused a leading `!`. It now allows exactly one. `..`, `/`, `\`, a second `!` and everything else the old rule refused are still refused. A refused name stays a manual-download step (`DownloadNameRefused`: state `manual_required`, kind `publisher_interaction`) with the Import downloaded ZIP route (**Import downloaded ZIP & resume** when the manual route accepts the exact name, for example `Bad#Name-2.0.zip`; otherwise **Import downloaded ZIP**), and its own neutral message without the "no publisher SHA-256" tail. The two tails in `desktop_updates.py` appear only for a real background publisher failure that is a missing-checksum case, never for a refused name or a hand-picked ZIP (review round 1 fix).
- UX: a direct **Import downloaded ZIP** button on the update result card (when the item has no import control today) and on the addon row (also when the row shows Update). Both reuse `importZip(source, packageId)` and the existing review-first plan; no new import path, bridge or Rust command. The existing **Import downloaded ZIP & resume** button is unchanged.
- Copy: `desktop_updates.py` (two tails), `addon_workflow.py` and `jobResults.ts` now name those exact labels. A vitest checks every quoted label is a real button in `App.tsx`.
- Not changed: Play and the AI brief still never run when any selected item is unfinished (see the slice's `play-gating-investigation.md`; a product decision for Lead).
- Tests: `tests/test_kg_ux_manual_zip.py`, `tools/desktop/src/manualImport.test.ts`.
- Record folder: the app lane's slice record for KG-UX-manual-zip (kept outside this repository).

## PC-GATE
Needed (UI and engine copy on the Windows app), run by the Lead's rails executor on the owner's Windows PC; the app lane does not touch that PC. Check, on a PC with a CurseForge addon that has no publisher SHA-256 and one named with a leading `!` (for example !BugGrabber):
1. Update it: the background download now works (no "Invalid ZIP selection").
2. Force a manual step: the result card shows **Import downloaded ZIP** (or **... & resume** when the file name is known); it opens the file picker, then the review plan; nothing installs before the plan's install click.
3. The addon row shows **Import downloaded ZIP** next to **Update**; it does the same.
4. The copy on the card and row names exactly those buttons.
5. WoW is not started; the AddOns folder is unchanged until the install click.
