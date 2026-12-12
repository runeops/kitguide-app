# Source of contract/waypoint-v1

`contract/waypoint-v1/` is vendored from `runeops/kitguide-data` at commit
**bd34e44** (`bd34e4486688981458ed70c6b7c722a1ca90e1d2`, PR #110). Nothing in it is
edited here.

The official vendor-set is the sixteen files listed in kitguide-data
`contract/vendor-set.json` at that commit: the four exchange schemas and their
examples from `contract/v1/`, the cooldowns/v1, skills/v1 and raid-readiness/v1 schemas and examples
(`profession-cooldowns`, `profession-skills`, `raid-readiness`; the last is
`contract/v1/raid-readiness-exchange.schema.json` and its example, vendored as
`raid-readiness.schema.json` and `examples/raid-readiness.json`), plus `companion/schema/v2.json` and
`companion/schema/v3.json`. Each is copied unaltered at its `vendor` path. The
official digest of that set is
`sha256:ffb1b91a20ecb078012c1df5cb997c9433faa4005c98431abfd184ba5c64bc8f`.
It is checked non-strict until C2: the extras below may sit beside the set.

The extras this folder already carried (`README.md`, `ah-prices.schema.json`,
`daily-snapshot.schema.json` and `seed/feature-catalog.json`) are refreshed from
`contract/v1/` at the same commit. No other extra is added. The schemas
kitguide-data lists as `not_vendored` stay out.

This copy replaces the earlier one taken from Waypoint main c51eb24. At
53f7627 the examples, the seed, the README and the suggestions schema use
neutral wording for the player, and the companion schemas are new here. At bd34e44 the addon-checks
schema, the waypoint-suggestions example and the seed carry a placeholder in place of a real
character name; the other thirteen vendor-set files are unchanged since 38d7685.

To verify, run kitguide-data `scripts/contract_digest.py check --rev <sha>
--vendor-root contract/waypoint-v1 --digest <digest>` (without `--strict`).

To update the copy, copy the vendor-set files and only the extras listed above
from a newer kitguide-data commit, unchanged, with `git cat-file blob`. Then
update this note, the `VENDORED_COMMIT`, `CONTRACT_DIGEST` and `VENDORED` pins
in `tests/test_feature_exchange.py`, the byte copies in
`tests/fixtures/waypoint-outbox/`, and the guildhub refuse-family copies with
their `SOURCE.txt` and `DIGESTS.txt` (see `tools/guildhub/vendor/v1.SOURCE.md`).
