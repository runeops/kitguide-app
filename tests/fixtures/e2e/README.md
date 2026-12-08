# End-to-end gate scenarios

Each folder is one scenario of the real-data end-to-end gate (see docs/lanes/app/e2e-real-data-gate.md).
A folder holds `scenario.json` and, when it needs its own exchange files, an `inbox/` folder with them.

Synthetic or anonymised only. This repository is public.

- `provenance: "synthetic"`: made-up files. Display names are Goldfix or Test placeholders.
- `provenance: "real-anonymized"`: files exactly as the exporters write them, with every display name replaced
  by a name on the scenario's `names` list (Goldfix or Test placeholders), plus `anonymized_by` and
  `source_snapshot_date`. No SavedVariables, no Lua, no GUIDs, no paths, hosts or emails.

Exchange fixtures owned by the exporters live elsewhere; this folder belongs to the App lane.
tests/test_e2e_gate.py checks every rule above.
