# End-to-end gate scenarios

Each folder is one scenario of the real-data end-to-end gate (see docs/lanes/app/e2e-real-data-gate.md).
A folder holds `scenario.json` and, when it needs its own exchange files, an `inbox/` folder with them.

Synthetic or anonymised only. This repository is public.

- `provenance: "synthetic"`: made-up files. Display names are Goldfix or Test placeholders.
- `provenance: "real-anonymized"`: files exactly as the exporters write them, with every display name replaced
  by a name on the scenario's `names` list (Goldfix or Test placeholders), plus `anonymized_by` and
  `source_snapshot_date`. No SavedVariables, no Lua, no GUIDs, no paths, hosts or emails.

Each inbox file must be accepted on its own, alone in an empty folder, by the real reader of its JSON `format`
(found, no error). In an `expect` entry, `absent` (lower-cased substrings) and `absent_regex` (patterns, `i` flag) are
wording its block must not show, case-insensitive; the baseline uses them on the Polestar block.

`goldens` is real-anonymized: kitguide-data's golden exchange files, byte for byte (sha256 in its `SOURCE.json`).

Exchange fixtures owned by the exporters live elsewhere; this folder belongs to the App lane.
tests/test_e2e_gate.py checks every rule above.
