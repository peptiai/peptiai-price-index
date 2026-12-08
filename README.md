---
pretty_name: PeptiAI Peptide Price Index
license: cc-by-4.0
language:
- en
tags:
- prices
- price-comparison
- peptides
- tabular
size_categories:
- 10K<n<100K
task_categories:
- tabular-regression
configs:
- config_name: listings
  data_files: data/listings.csv
  default: true
- config_name: daily_median_usd_per_mg
  data_files: data/daily_median_usd_per_mg.csv
---

# PeptiAI Peptide Price Index (open data)

Listed prices for research peptides from public vendor storefronts, collected daily by
[PeptiAI](https://peptiai.io), a peptide price-comparison site. This is the same data behind the site's
[Peptide Price Index](https://peptiai.io/peptide-price-index/), the live [price index](https://peptiai.io/price-index/)
and the [open data feeds](https://peptiai.io/open-data/).

Snapshot in this release: 45,273 listings for 175 compounds from 1,315 vendors (feed generated
2026-12-07 08:44 UTC), plus daily median price per mg by compound and vial size from 2026-11-26 to 2026-12-07.

**Research use only. 21+. Not medical advice. Prices are not endorsements.** PeptiAI does not sell products.
These are vendors' listed prices for in vitro laboratory research products. No dosing, health or efficacy
information is included. A vendor's presence in the data is not a recommendation, and ranking on PeptiAI is never sold.

## Files

| File | Rows | What it is |
|---|---|---|
| `data/listings.csv` / `data/listings.parquet` | 45,273 | One row per vendor listing (compound + size) on the latest refresh |
| `data/daily_median_usd_per_mg.csv` | 10,116 | Daily lowest, quartile and median listed USD per mg by compound and vial size |
| `data/manifest.json` | – | Source timestamps and row counts for this export |
| `scripts/export.py` | – | Regenerates `data/` from the PeptiAI site build |

### `listings` columns

| Column | Type | Description |
|---|---|---|
| `vendor` | string | Vendor display name |
| `vendor_slug` | string | Stable vendor ID (matches `https://peptiai.io/vendors/<slug>/`) |
| `compound` | string | Compound display name |
| `compound_slug` | string | Stable compound ID (matches `https://peptiai.io/compounds/<slug>/`) |
| `size_label` | string | Size as the vendor labels it (e.g. `10mg`, `5mg / 5mg`, `1000mcg × 120`) |
| `size_mg` | float | Total labeled milligrams in the unit |
| `format` | string | `vial`, `oral`, `nasal`, `liquid` or `other` |
| `price_usd` | float | Listed price in USD before shipping, tax and coupons (non-USD prices converted at the daily FX rate) |
| `usd_per_mg` | float | `price_usd / size_mg` |
| `in_stock` | bool | Stock status shown on the vendor's site at check time |
| `url` | string | Vendor's own product page. No PeptiAI, affiliate, referral or coupon parameters |
| `last_seen` | date | Date of the last check (America/Chicago) |
| `last_checked_utc` | timestamp | Exact time of the last check (UTC, ISO 8601) |
| `peptiai_page` | string | The PeptiAI comparison page for the compound |

### `daily_median_usd_per_mg` columns

| Column | Type | Description |
|---|---|---|
| `date` | date | Snapshot date (America/Chicago) |
| `compound_slug`, `compound` | string | Compound ID and name |
| `vial_size_mg` | float | Vial size in mg |
| `vendors_in_stock` | int | Vendors with this size in stock that day |
| `listings` | int | In-stock listings at this size that day |
| `lowest_usd_per_mg`, `p25_usd_per_mg`, `median_usd_per_mg`, `p75_usd_per_mg` | float | Listed price per mg across vendors |

Method: in-stock single vials only. Each vendor counts once per compound and size (its cheapest listing).
Price per mg = listed price ÷ labeled mg. No outlier trimming, so check `vendors_in_stock` before reading small panels.
This matches the by-size table at https://peptiai.io/price-index/.
Vendors that PeptiAI has removed from its catalog (its vendor denylist) are excluded from the history and from the
listings. The denylist itself is not published. Coverage grew from 22 vendors (2026-11-26) to about
1,300 (from 2026-12-03), so early-day medians are not comparable to later ones. Full method:
https://peptiai.io/methodology/

## Update cadence

PeptiAI refreshes vendor prices once a day (evening, US Central time) and rebuilds the site feeds. This dataset is
regenerated from that build with `scripts/export.py`.

```
python3 scripts/export.py --site /path/to/peptiai-site-build
```

## License and attribution

[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) (see `LICENSE`). Attribution: **"PeptiAI.io"**, with a link to
https://peptiai.io where possible, e.g. *Source: PeptiAI.io (https://peptiai.io), CC BY 4.0.*

## Operator

PeptiAI is operated by Forseti Ventures, Inc. Corrections: partners@peptiai.io.
