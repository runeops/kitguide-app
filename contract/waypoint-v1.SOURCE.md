# Source of contract/waypoint-v1

`contract/waypoint-v1/` is vendored from `runeops/kitguide-data` at commit
**cdc2eca** (`cdc2eca533e3d38d08d611d184395b08e7693964`, PR #79). Nothing in it is
edited here.

The official vendor-set is the twelve files listed in kitguide-data
`contract/vendor-set.json` at that commit: the four exchange schemas and their
examples from `contract/v1/`, the cooldowns/v1 schema and example
(`profession-cooldowns`), plus `companion/schema/v2.json` and
`companion/schema/v3.json`. Each is copied unaltered at its `vendor` path. The
official digest of that set is
`sha256:13c5b295ef674f00ce52ece20a4873bc8f5385ce63999ace44db835590fff77a`.
It is checked non-strict until C2: the extras below may sit beside the set.

The extras this folder already carried (`README.md`, `ah-prices.schema.json`,
`daily-snapshot.schema.json` and `seed/feature-catalog.json`) are refreshed from
`contract/v1/` at the same commit. No other extra is added. The schemas
kitguide-data lists as `not_vendored` stay out.

This copy replaces the earlier one taken from Waypoint main c51eb24. At
53f7627 the examples, the seed, the README and the suggestions schema use
neutral wording for the player, and the companion schemas are new here.

To verify, run kitguide-data `scripts/contract_digest.py check --rev <sha>
--vendor-root contract/waypoint-v1 --digest <digest>` (without `--strict`).

To update the copy, copy the vendor-set files and only the extras listed above
from a newer kitguide-data commit, unchanged, with `git cat-file blob`. Then
update this note, the `VENDORED_COMMIT`, `CONTRACT_DIGEST` and `VENDORED` pins
in `tests/test_feature_exchange.py`, the byte copies in
`tests/fixtures/waypoint-outbox/`, and the guildhub refuse-family copies with
their `SOURCE.txt` and `DIGESTS.txt` (see `tools/guildhub/vendor/v1.SOURCE.md`).
