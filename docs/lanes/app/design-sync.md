# Design tokens sync

The App's design tokens come from the front door, runeops/kitguide, pinned at `7d47f4d17793bb751fb6d31d7019707ad4e6fa68`.

- `tools/desktop/src/tokens.css` and `design/vendor/tokens.css` are the generated front-door tokens. `design/vendor/check-consumer` is the front door's checker. `design.lock.json` pins the ref and each file's sha256.
- Never edit these files by hand. To change a token, change `design/tokens.json` in the front door first.
- `tests/test_design_vendor.py` runs the vendored checker's pin check in the python suite, so every run fails if a vendored file drifts from the lock.
- `design/PATTERNS.md` and `design/COPY.md` in the front door at the pinned SHA are the reference for every App UI slice.

To bump the pin:

1. From a clean checkout of the front door at the new SHA, run `python3 design/scripts/sync-design --to <app checkout> --css-dir tools/desktop/src`.
2. Update `DESIGN_REF`, `TOKENS_SHA256` and `CHECKER_SHA256` in `tests/test_design_vendor.py` to match the new `design.lock.json`, and the SHA in this note.
