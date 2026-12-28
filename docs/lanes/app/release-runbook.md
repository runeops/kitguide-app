# Release runbook (updater signing)

This is for you, the release owner. It lists the steps only you perform to sign and publish a Kitguide App release
for the Tauri updater. It documents steps; it creates no release, tag or branch.

## Status

- #1 was the spike (findings below). #2 part A pinned your updater public key and one https update address
  (this repo's GitHub Releases `latest.json`) in `tauri.conf.json`. #2 part B wired the updater plugin into the App
  with its default rule: it installs a release only when its version is newer than the installed one.
- #3 is wired: `tools/app_release/manifest_builder.py` builds the manifest, and the App
  checks once in the background each time it starts.
  While a stopped data move shows, the notice stays hidden.
  A newer release shows a notice the player can dismiss for the session; nothing downloads or installs until they
  click Install update, then the App restarts. A failed check stays silent. The manifest's notes are the notice's
  text: at most 400 characters (most emoji count as two), plain text and new lines only, and the builder refuses
  anything else.
- That flow is unproven live. N2 and N3 still wait for the first signed release.
- No release exists yet. The first signed release comes after the app ID flip (the App's identifier change). Don't
  sign or publish a release before then.
- The spike's own key was a throwaway made at test time and deleted. It is not the key described here.

## Key model

- There is one updater key pair. The App trusts updates signed by its private half, and nothing else.
- The private key file and its password never leave your offline storage. Never paste them into a chat, an issue,
  CI, an agent, an environment variable or the repo. Agents and CI never sign; you sign by hand.
- Only the public key (the `.pub` file's content) is ever shared. You send it once, for #2 to pin in the App.
- Keep two copies of the private key file on two offline drives, and the password in your password manager.
  Losing either the file or the password is the same as losing the key (see "Lost or leaked key").

## N1: Create the key

Do this once, on a Windows PC you trust, from a clone of the repo (PowerShell, repo root):

```powershell
npm ci --prefix tools/desktop
npx --prefix tools/desktop tauri signer generate -w <offline drive>\kitguide-updater.key
```

1. Set the password at the prompt. Never put it on the command line (no `-p`), in a file or in a chat.
2. The command writes `kitguide-updater.key` (private, encrypted with your password) and
   `kitguide-updater.key.pub` (public) to the offline drive.
3. Copy both files to your second offline drive. Unplug both drives.
4. Keep a copy of `kitguide-updater.key.pub` in `<public key folder>` on your PC; it is public.
5. Send the content of `kitguide-updater.key.pub` to the App lane for #2. Send nothing else.

## N2: Sign release N and N+1 offline

Sign exactly what CI built. N+1 must carry a higher version than N in `tools/desktop/src-tauri/tauri.conf.json`;
the version bump lands on trunk as its own change before you build N+1.

1. On GitHub, open the Windows workflow run for the exact trunk commit you are releasing. Download its artifact
   `Kitguide-Windows-preview` and unzip it to `<work folder>`. It holds `Kitguide-<version>-Windows-Preview-setup.exe`
   and `windows-acceptance.json`.
2. Plug in one offline drive. Sign the installer and bind the signature to its version:

   ```powershell
   npx --prefix tools/desktop tauri signer sign -f <offline drive>\kitguide-updater.key --app-version <version> <work folder>\Kitguide-<version>-Windows-Preview-setup.exe
   ```

   Enter the password at the prompt. The CLI writes `<installer>.sig` next to the installer.
   Make sure `TAURI_SIGNING_PRIVATE_KEY` and `TAURI_SIGNING_PRIVATE_KEY_PASSWORD` are not set in your shell.
3. Unplug the drive. Then check the signature with the public key only:

   ```powershell
   python tools/app_release/updater_signature.py verify --public-key-file <public key folder>\kitguide-updater.key.pub --signature-file <work folder>\Kitguide-<version>-Windows-Preview-setup.exe.sig <work folder>\Kitguide-<version>-Windows-Preview-setup.exe
   ```

   You see `OK: signature verifies with updater key <KEYID>.` and the key id matches the one #2 pinned.
   Anything starting with `FAILED:` means don't publish. Check that you signed the downloaded installer with the
   right key file, then sign it again.
4. Do the same for N+1 when its trunk commit is built.

## Publishing

- You create the tag and the GitHub release, and upload the installer and its `.sig`. Agents never create or touch
  releases, tags or `main`.
- The updater also needs a manifest (the JSON the App reads to find the newest version and its signature). Build it
  with `tools/app_release/manifest_builder.py` (run it with `--help` to see its inputs); don't hand-write a manifest.
- Publish N first. Publish N+1 only after N3 has started with N installed.

## N3: Clean-account update check

Run this after #2 and #3 ship, on a standard (non-admin) Windows account that has never had Kitguide. Its data home
is `%LOCALAPPDATA%\io.kitguide.desktop`; a leftover `io.addonwell.desktop` folder there is inherited state (not clean).

1. Download N's installer from the GitHub release and run it. Write down the SmartScreen text word for word
   (the window title, the publisher line and the buttons), and whether you had to choose "Run anyway".
2. Open Kitguide once and close it.
3. Publish N+1. Open Kitguide and accept the update.
4. Confirm the App reports N+1's version, and your data is still there.
5. Record the result (pass or fail, versions, SmartScreen text) in the release notes of N+1.

## Rollback

- The updater refuses to install an older version, so you can't roll back by republishing N. Roll forward instead.
- Rebuild the last good commit with a version higher than the bad one (one version-bump change on trunk), sign it
  as in N2, verify it, and publish it.
- If the bad release also affects guild sharing, the Hub has its own levers (`HUB_UPLOAD_FREEZE` and the per-guild
  freeze). They are owned by the Hub runbook, not this one.

## Lost or leaked key

- Lost (both copies of the file, or the password): installed Apps will reject every update you can sign from now
  on. Make a new key (N1), have the new public key pinned in a new release, and ask every player to download and
  install that release by hand from GitHub once. After that, updates work again.
- Leaked (someone else may have the file and the password): treat the key as burned. If you still hold it, publish
  one release signed with the old key that pins a new public key, so installed Apps move to the new key. Then stop
  using the old key. Players who skip that release need the manual reinstall above. A leaked key alone can't push
  an update; it also needs your GitHub release, so secure your GitHub account too.

## Spike findings

Proved by `tests/test_updater_spike.py` (with the repo's pinned Tauri CLI 2.12.4 and throwaway keys):

- Offline signing fits the updater. `tauri signer generate` and `tauri signer sign` work with a key file and a
  password and nothing else; no CI secret is needed. The real private key never has to be in CI.
- The CLI signs with algorithm `ED` (Ed25519 over BLAKE2b-512 of the file). With `--app-version`, the version is in
  the signed trusted comment.
- `tools/app_release/updater_signature.py` accepts those signatures with the matching `.pub`, and names each failure:
  a changed file, another key, an edited trusted comment, an unknown algorithm or a malformed file.
- No tracked file holds a secret key. At spike time `tauri.conf.json` had no `plugins` key; it still has no
  `createUpdaterArtifacts`.

Done in #2 (proved by `tests/test_updater_pin.py` and `tests/test_updater_plugin.py`, offline):

- Part A: the App pins your public key and one https endpoint; any other key, host or plain-http address fails
  the tests.
- Part B: the App links `tauri-plugin-updater` with the default builder and the window gets `updater:default`.
  No custom version comparator and no `allowDowngrades`, so the plugin's own rule refuses a replayed or older
  release. The webview CSP `connect-src` is unchanged: the plugin fetches from the App's Rust side, not the page.

Still unverified, left to N2 and N3:

- Bundler signing with `createUpdaterArtifacts` during `tauri build` (this runbook signs by hand instead).
- tauri-plugin-updater's own check on a real install, including `requireSignedVersion`, and the notice's
  Install update.
- That a published manifest's download address points only at the GitHub release.
- Replay of an older signed release and the downgrade refusal on a real install (N3).
- SmartScreen behaviour for an updated install (N3).
