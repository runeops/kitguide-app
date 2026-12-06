# Waypoint ↔ Addonwell ↔ Companion contract v1

Shared, versioned JSON formats used by Waypoint, Addonwell, and the future companion app. Addonwell should vendor a copy of this folder rather than invent a parallel schema. Companion may read the same files.

Every document is:

```json
{
  "format": "waypoint-suggestions | feature-owner-map | feature-plan-proposals | addon-checks",
  "schema_version": 1,
  "generated_by": "waypoint | addonwell",
  "generated_at": "2026-11-23T15:40:00Z"
}
```

Reject an unknown `schema_version` (anything other than `1`). Ignore unknown optional fields.

No PC paths, no secrets, no guildmate data, and no Addonwell private `notes` in any exchange file.

## Files

| Format | Schema | Direction | Purpose |
|---|---|---|---|
| `waypoint-suggestions` | `waypoint-suggestions.schema.json` | Waypoint → Addonwell | Install candidates. Shown on Addonwell's Suggested addons list. Nothing is installed on import. |
| `feature-owner-map` | `feature-owner-map.schema.json` | Addonwell → Waypoint (and companion) | Export of Addonwell's feature plan. Private notes are never exported. `alternatives` and `feeds_waypoint` are Waypoint annotations; Addonwell may display them and must not require them. |
| `feature-plan-proposals` | `feature-plan-proposals.schema.json` | Waypoint → Addonwell | Draft-lane changes. Land in Addonwell's existing review / accept-selected / undo flow with `source: "waypoint"`. |
| `addon-checks` | `addon-checks.schema.json` | Waypoint → all three | Deterministic checks (setting, presence, freshness, readiness, drift). `presence` checks are written by `scripts/addon_checks.py` (KGD-C8, `docs/addon-checks.md`); the other kinds are not generated yet. |

Examples live in `examples/`. The machine-readable seed of the player's plan (extracted from `addons.md`) is `seed/feature-catalog.json`.

## Addon identity

Addons are identified by **publisher URL plus folder names**, not Addonwell package ids. Addonwell maps URL → package id on import.

```json
{ "url": "https://www.curseforge.com/wow/addons/forevertotems", "name": "ForeverTotems",
  "folders": ["ForeverTotems"], "external": false }
```

- URL host allowlist: `curseforge.com`, `github.com`, `wowinterface.com`, `wago.io`. An optional `www.` prefix is allowed. No other subdomains (so not `raw.githubusercontent.com`). `https` only, with no query string or fragment.
- `external: true` marks an unmanaged addon. `url` may be omitted. Wayfarer / Emberkeep is the current case: `{ "name": "Wayfarer", "folders": ["Wayfarer"], "external": true }`.
- Feature keys match Addonwell: `[a-z0-9_-]{1,80}`. On a `feature-owner-map` row, `owner` may be omitted if Addonwell could not resolve a public addon identity.
- Item ids (`sg_…`, `pp_…`, check ids) are `[a-z0-9][a-z0-9._-]{1,79}` so dotted check ids like `sonah.buff_reminders_off` from the design doc are valid.

## Limits

These apply to **all four** formats, matching Addonwell's draft-lane caps:

- At most **30** items in the primary array (`suggestions`, `features`, `proposals`, or `checks`).
- At most **256 KiB** (262,144 bytes) per file, UTF-8.

If either cap would be exceeded, Waypoint splits the work into numbered batches: `feature-plan-proposals-01.json`, `feature-plan-proposals-02.json`, and so on. Addonwell should import each batch as its own draft.

Text caps reused from Addonwell's `text()` helper: feature `name` 100, `scope` 500, support `role` 300, `reason` 1000. Source `quote` is 300. No control characters.

## File exchange

1. The player clicks **Export plan** in Addonwell and drops the `feature-owner-map` file where Waypoint can read it (chat attachment, or a path Waypoint already has permission to read).
2. `python3 scripts/addonwell_export.py` writes proposals and suggestions under `exchange/outbox/<date>/` on the bot's box. That folder is gitignored.
3. The player imports the proposal file in Addonwell (**Import Waypoint proposals**). Protected and hidden features are skipped. A mismatched `expect_before` is shown as a conflict and not applied. Addons that are not installed go to Suggested addons; the only action there opens the normal Install flow.
4. Installs, updates, and removals stay the player's click. Waypoint never writes on the PC and never installs anything.

Optional later (already approved as a permission, not built as a watcher): Waypoint may read Addonwell's local folder read-only at `$env:LOCALAPPDATA\io.addonwell.desktop` (`C:\Users\<user>\AppData\Local\io.addonwell.desktop`) (the `libraries\*.features.json` and `changes\*.json` files). That is never the WoW folder, and credential or token files in that tree must not be opened. Until a plan export (or that read) exists, `based_on_plan_revision` and every `expect_before` are `null`, meaning "new feature". Real conflict checks start after the first export.

`based_on_collection` / `collection_digest` is the SHA-256 (lowercase hex) of the **exact bytes** of the `addonwell-collection` file Waypoint saw, not a re-serialized copy.

## Ambiguities resolved (Addonwell PR should match these)

These are places the design doc in `research/addonwell-connection-design.md` section 5 left a gap. Waypoint and the Addonwell import should treat them the same way.

1. **`expect_before` and `based_on_plan_revision` may be `null`.** Null means there was no plan export to compare against, so the proposal is a new feature (`op: "add_feature"`). Once a plan export (or a read of `libraries\*.features.json`) is available, Waypoint fills both in and Addonwell rejects a row that does not match `expect_before`.
2. **`url` is omitted when `external` is true** and there is no publisher page (Wayfarer). If a URL is present on an external addon, it must still be allowlisted.
3. **Evidence `url` is required for `kind: page` and `kind: community`**, and must be allowlisted. It is optional for `kind: files` and `kind: savedvariables` (those often exist only on disk).
4. **Seeding a protected feature is allowed; changing it is not.** The first pass may emit `op: "add_feature"` for `chronicle` (Wayfarer / Emberkeep) with `after.protected: true` and `expect_before: null`, so Addonwell can record it as protected. Any later `set_owner`, `add_support`, `remove_support`, `hide_feature`, or `edit_scope` against that feature (or an owner whose folder is `Wayfarer` / `Emberkeep`) is forbidden. Addonwell must also skip protected and hidden rows on import, as the design already says.
5. **`after.protected` and `after.hidden` are optional extensions** on a proposal, used only so a seed can mark Wayfarer protected. They are not an instruction to unprotect or reveal anything.
6. **The 30 / 256 KiB caps apply to all four formats**, not only `feature-plan-proposals`. Split into numbered batches rather than truncating.
7. **`www.` is allowed on the four allowlisted hosts.** Other subdomains are not. Consumers should normalize `www.` away when matching URLs to package ids.
8. **`plan_revision` is Addonwell's existing opaque revision hash.** Waypoint stores and returns it; it does not recompute it.
9. **`generated_at` is ISO-8601 UTC**, preferably with a trailing `Z`. A `+00:00` or `-00:00` offset is also accepted, with optional fractional seconds (Addonwell's exporter uses `datetime.isoformat()`).
10. **DBM is three publisher URLs**, even though the player talks about them as one planned add: [Deadly Boss Mods (core)](https://www.curseforge.com/wow/addons/deadly-boss-mods), [DBM Dungeons](https://www.curseforge.com/wow/addons/deadly-boss-mods-dbm-dungeons), and [DBM Forever and Vanilla](https://www.curseforge.com/wow/addons/dbm-vanilla) (the raid pack, folder `DBM-Raids-Vanilla`).
11. **Private notes:** a `notes` field on any `feature-owner-map` row is a validation error, not an ignored field.
12. **Supporting addons:** at most five, each with a distinct job (`role` ≤ 300 characters).

## Validation

```bash
python3 -m unittest tests/test_addonwell_export.py
python3 scripts/addonwell_export.py --generated-at 2026-11-23T15:40:00Z
```

`scripts/addonwell_export.py` has a built-in validator for the rules above. If the `jsonschema` package is installed, the tests also check documents against the `.schema.json` files (Draft 2020-12).

## Waypoint-internal formats (T-002)

| Format | Schema | Version | Purpose |
|---|---|---|---|
| `waypoint-daily-snapshot` | `../v4/daily-snapshot.schema.json` | 4 | One day's data for the daily report (`python3 -m waypoint.daily_snapshot`; T-007 added Wayscribe journals). `../v3/`, `../v2/` and `v1/daily-snapshot.schema.json` are superseded shapes, kept for reference. |
| `waypoint-tracked-items` | `tracked-items.schema.json` | 1 | Items counted per character (T-003; default `config/tracked_items.json`, `--tracked-items` overrides). |
| `waypoint-tracked-characters` | `tracked-characters.schema.json` | 1 | Characters the daily snapshot reports (T-003; WAYPOINT.md roster; default `config/tracked_characters.json`, `--tracked-characters` overrides). |
| `waypoint-ah-prices` | `ah-prices.schema.json` | 1 | Cached us-111 auction prices (`python3 -m waypoint.ah_prices`). |
| `waypoint-inventory` | `inventory.schema.json` | 1 | Full bags/bank/mail/auctions counts and equipped gear for the roster characters (`python3 -m waypoint.inventory`; PC zip `--inventory`). |
| `waypoint-addon-integrations` | `addon-integrations.schema.json` | 1 | Read-only addon integration report: FLB spec/off-specs/wish-list ids, Auctionator PvE Alliance prices, Questie, Wayscribe Legacy, Craftman's Helper writs, Polestar guides (`python3 -m waypoint.addon_integrations`; PC zip `--addons`). |
| `waypoint-raid-readiness` | `raid-readiness.schema.json` | 1 | T-008, box only: pace to 60 by the Dec 9 raid unlock, Onyxia attunement (`unknown` while Forever quest ids are unverified), Drakefire Amulet (16309) in bags/bank, and DBM presence with a dated, named source; raid-module coverage is always `unknown` (`python3 -m waypoint.raid_readiness`). |

**Version rule:** once a schema is merged to main, any change to it (a new
required field, a narrowed type, a renamed key, even a new optional field)
bumps that format's `schema_version` and adds the new schema under
`contract/v<N>/`; the old file stays for reference. Readers reject any version
they were not built for, with a message naming both versions, rather than
reading an older shape. "Ignore unknown optional fields" above applies to the
exchange formats only, not to these.
