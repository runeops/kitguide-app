# Source of contract/waypoint-v1

`contract/waypoint-v1/` is a byte-for-byte copy of Waypoint's `contract/v1/`
folder at Waypoint main commit **c51eb24**. Nothing in it is edited here.

This copy replaces the earlier one taken from Waypoint a21d0d4. Compared with
that copy, c51eb24:

- scrubs the Windows username from the README's local-folder path;
- marks accepted Waypoint-draft rows in `examples/feature-owner-map.json`
  as `protected: true`, matching what Addonwell exports;
- adds `ah-prices.schema.json` and `daily-snapshot.schema.json` and the README
  section that describes them. These are Waypoint-internal formats, and
  Addonwell does not read them.

To update the copy, copy a newer Waypoint `contract/v1/` over this folder
unchanged. Then update this note and the `VENDORED` and `VENDORED_COMMIT` pins
in `tests/test_feature_exchange.py`.
