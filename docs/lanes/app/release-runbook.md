# Release runbook (updater signing)

This is for you, the release owner. It lists the steps only you perform to sign and publish a Kitguide App release
for the Tauri updater. It documents steps; it creates no release, tag or branch.

## Status

- Spike only (unified rollout #1). The updater isn't wired into the App yet. Wiring it, with the real public key
  pinned in the App, is #2. The manifest builder and the in-app update notice are #3.
- No release exists yet. Until #2 ships, installed Apps don't check for updates, so nothing you sign is used.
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
- The updater also needs a manifest (the JSON the App reads to find the newest version and its signature). The
  manifest builder is #3. Until it lands, don't hand-write a manifest.
- Publish N first. Publish N+1 only after N3 has started with N installed.

## N3: Clean-account update check

Run this after #2 and #3 ship, on a standard (non-admin) Windows account that has never had Kitguide.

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
- No tracked file holds a secret key, and `tauri.conf.json` still has no `plugins` key and no
  `createUpdaterArtifacts`.

Unverified here, left to #2 and #3:

- Bundler signing with `createUpdaterArtifacts` during `tauri build` (this runbook signs by hand instead).
- tauri-plugin-updater's own check on a real install, including `requireSignedVersion`.
- The update endpoint, the manifest format and the host allowlist (CSP `connect-src`).
- Replay of an older signed release, and the downgrade refusal described under Rollback.
- SmartScreen behaviour for an updated install (N3).
