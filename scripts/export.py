#!/usr/bin/env python3
"""Regenerate the PeptiAI Peptide Price Index open dataset from a PeptiAI site checkout (read-only).

Sources (inside the site checkout):
  open-data/prices/<compound-slug>.json   published open price feed, one file per compound. Its `source_url` is the
                                          vendor's own product page with no PeptiAI or affiliate tracking added.
                                          (The site's /prices.json carries affiliate parameters on some links, so it
                                          is not used for URLs.)
  data/history/YYYY-MM-DD.json            daily snapshots: in-stock single-vial listings [vendor, compound, size_mg, price],
                                          written by scripts/price_history.py after the daily price refresh.
  data/prices.json                        compound slug -> display name (for compounds only seen in older snapshots).

Outputs (in <out>/data):
  listings.csv, listings.parquet (if pyarrow is installed)
  daily_median_usd_per_mg.csv
  manifest.json                           source timestamps and row counts

Usage:
  python3 scripts/export.py --site /path/to/site-checkout [--out .]
"""
import argparse, csv, datetime, glob, json, os, statistics, sys
from collections import defaultdict
from urllib.parse import urlparse, parse_qs, parse_qsl, urlencode, urlunparse
from zoneinfo import ZoneInfo

CT = ZoneInfo("America/Chicago")
HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_OUT = os.path.dirname(HERE)

# Query parameters that carry affiliate / referral / campaign tracking. Variant selectors such as
# `variant`, `attribute_size` or `sku` pick the product size and are kept.
TRACKING_PARAMS = {
    "ref", "aff", "af", "aff_id", "aff_sub", "afref", "affiliate", "affiliate_id", "via", "sca_ref", "biops_ref",
    "partner", "partner_id", "sld", "coupon", "coupon_code", "discount", "referral", "referral_code", "irclickid",
    "fbclid", "gclid", "msclkid", "tw_source", "_gl", "subid", "clickid", "ranmid", "tag",
}

LISTING_COLS = [
    "vendor", "vendor_slug", "compound", "compound_slug", "size_label", "size_mg", "format",
    "price_usd", "usd_per_mg", "in_stock", "url", "last_seen", "last_checked_utc", "peptiai_page",
]
DAILY_COLS = [
    "date", "compound_slug", "compound", "vial_size_mg", "vendors_in_stock", "listings",
    "lowest_usd_per_mg", "p25_usd_per_mg", "median_usd_per_mg", "p75_usd_per_mg",
]


def is_tracking(key):
    k = key.lower()
    return k in TRACKING_PARAMS or k.startswith("utm_")


def clean_url(url):
    """Drop affiliate/tracking query parameters; keep everything that identifies the product or variant."""
    p = urlparse(url)
    if not any(is_tracking(k) for k, _ in parse_qsl(p.query, keep_blank_values=True)):
        return url  # nothing to strip: keep the vendor URL byte-for-byte
    kept = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if not is_tracking(k)]
    return urlunparse((p.scheme, p.netloc, p.path, p.params, urlencode(kept, safe="+:/"), ""))


def ct_date(iso_utc):
    t = datetime.datetime.fromisoformat(str(iso_utc).replace("Z", "+00:00"))
    if t.tzinfo is None:
        t = t.replace(tzinfo=datetime.timezone.utc)
    return t.astimezone(CT).date().isoformat()


def fmt_num(x, nd=4):
    if x is None:
        return ""
    s = f"{x:.{nd}f}".rstrip("0").rstrip(".")
    return s if s else "0"


def load_open_feed(site):
    rows, gens = [], set()
    for p in sorted(glob.glob(os.path.join(site, "open-data", "prices", "*.json"))):
        if os.path.basename(p) == "index.json":
            continue
        d = json.load(open(p, encoding="utf-8"))
        if "rows" not in d:
            continue
        gens.add(d.get("generated_at"))
        rows.extend(d["rows"])
    if not rows:
        sys.exit(f"no open-data/prices/<compound>.json rows found under {site}")
    return rows, sorted(g for g in gens if g)


def _host(url):
    try:
        u = url if "//" in (url or "") else "//" + (url or "")
        return (urlparse(u).hostname or "").lower().removeprefix("www.")
    except ValueError:
        return ""


def load_denylist(site):
    """The site's vendor denylist (data/vendor_denylist.json): vendors removed from the catalog on purpose.
    Same rule as the site's scripts/vendor_denylist.py: a vendor is denied if its slug or its domain is listed."""
    p = os.path.join(site, "data", "vendor_denylist.json")
    entries = json.load(open(p, encoding="utf-8")).get("vendors", []) if os.path.exists(p) else []
    slugs = {d["slug"] for d in entries if d.get("slug")}
    domains = {d["domain"].lower().removeprefix("www.") for d in entries if d.get("domain")}
    # History snapshots store only vendor slugs, so map slug -> domains from the site's vendor records.
    slug_domains = defaultdict(set)
    p = os.path.join(site, "data", "prices.json")
    if os.path.exists(p):
        for s, v in (json.load(open(p, encoding="utf-8")).get("vendors") or {}).items():
            slug_domains[s].add(_host(v.get("url")))
    p = os.path.join(site, "data", "vendors.json")
    if os.path.exists(p):
        for x in json.load(open(p, encoding="utf-8")):
            if isinstance(x, dict) and x.get("slug"):
                slug_domains[x["slug"]].add(_host(x.get("url") or x.get("site")))
    p = os.path.join(site, "data", "links.json")
    if os.path.exists(p):
        for s, m in (json.load(open(p, encoding="utf-8")).get("vendors") or {}).items():
            if isinstance(m, dict):
                slug_domains[s].add(_host(m.get("site")))
    slug_domains = {s: d - {""} for s, d in slug_domains.items()}

    def denied(slug=None, url=None):
        if slug and slug in slugs:
            return True
        if url and _host(url) in domains:
            return True
        return bool(slug and slug_domains.get(slug, set()) & domains)

    return denied, len(entries)


def build_listings(site, denied=lambda slug=None, url=None: False):
    rows, gens = load_open_feed(site)
    out, stripped, dropped, denied_dropped = [], 0, 0, 0
    for r in rows:
        url = r.get("source_url") or ""
        u = urlparse(url)
        if u.scheme not in ("http", "https") or not u.netloc or u.netloc.endswith("peptiai.io"):
            dropped += 1
            continue
        if denied(r.get("vendor_slug"), url):
            denied_dropped += 1
            continue
        cu = clean_url(url)
        if cu != url:
            stripped += 1
        out.append({
            "vendor": r["vendor"], "vendor_slug": r["vendor_slug"],
            "compound": r["compound"], "compound_slug": r["compound_slug"],
            "size_label": r.get("size") or "", "size_mg": r["size_mg"], "format": r.get("format") or "vial",
            "price_usd": r["price_usd"],
            "usd_per_mg": round(r["price_usd"] / r["size_mg"], 4) if r.get("size_mg") else None,
            "in_stock": bool(r.get("in_stock")),
            "url": cu,
            "last_seen": ct_date(r["last_checked"]),
            "last_checked_utc": r["last_checked"],
            "peptiai_page": r.get("peptiai_page") or f"https://peptiai.io/compounds/{r['compound_slug']}/",
        })
    out.sort(key=lambda x: (x["compound_slug"], x["vendor_slug"], x["size_mg"], x["price_usd"], x["url"]))
    return out, {"feed_generated_at": gens, "tracking_params_stripped": stripped, "non_vendor_urls_dropped": dropped,
            "denylisted_vendor_rows_dropped": denied_dropped}


def compound_names(site, listings):
    names = {r["compound_slug"]: r["compound"] for r in listings}
    p = os.path.join(site, "data", "prices.json")
    if os.path.exists(p):
        for slug, c in (json.load(open(p, encoding="utf-8")).get("compounds") or {}).items():
            names.setdefault(slug, c.get("name") if isinstance(c, dict) else None)
    return names


def quantile(xs, q):
    xs = sorted(xs)
    k = (len(xs) - 1) * q
    f = int(k)
    c = min(f + 1, len(xs) - 1)
    return xs[f] + (xs[c] - xs[f]) * (k - f)


def build_daily(site, names, denied=lambda slug=None, url=None: False):
    """Daily median listed $/mg by compound and vial size, same method as https://peptiai.io/price-index/:
    in-stock single vials only; each vendor counts once per compound and size (its cheapest listing);
    $/mg = listed price / labeled mg. No outlier trimming."""
    out = []
    days = []
    excluded_vendors = set()
    excluded_rows = 0
    for p in sorted(glob.glob(os.path.join(site, "data", "history", "????-??-??.json"))):
        snap = json.load(open(p, encoding="utf-8"))
        day = snap["date"]
        days.append(day)
        per_vendor = defaultdict(dict)
        listings = defaultdict(int)
        for v, c, mg, price in snap["rows"]:
            if denied(v):
                excluded_vendors.add(v)
                excluded_rows += 1
                continue
            if not mg or mg <= 0 or not price or price <= 0:
                continue
            k = (c, float(mg))
            listings[k] += 1
            ppm = price / mg
            if v not in per_vendor[k] or ppm < per_vendor[k][v]:
                per_vendor[k][v] = ppm
        for (c, mg), vm in per_vendor.items():
            vals = list(vm.values())
            out.append({
                "date": day, "compound_slug": c, "compound": names.get(c) or c, "vial_size_mg": mg,
                "vendors_in_stock": len(vals), "listings": listings[(c, mg)],
                "lowest_usd_per_mg": min(vals),
                "p25_usd_per_mg": quantile(vals, 0.25),
                "median_usd_per_mg": statistics.median(vals),
                "p75_usd_per_mg": quantile(vals, 0.75),
            })
    out.sort(key=lambda x: (x["date"], x["compound_slug"], x["vial_size_mg"]))
    return out, days, {"denylisted_vendors_excluded_from_history": len(excluded_vendors),
                       "denylisted_history_rows_excluded": excluded_rows}


def write_csv(path, cols, rows, nd_cols):
    tmp = path + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(cols)
        for r in rows:
            vals = []
            for c in cols:
                v = r.get(c)
                if c in nd_cols and isinstance(v, (int, float)) and not isinstance(v, bool):
                    v = fmt_num(float(v), nd_cols[c])
                elif isinstance(v, bool):
                    v = "true" if v else "false"
                elif v is None:
                    v = ""
                vals.append(v)
            w.writerow(vals)
    os.replace(tmp, path)


def write_parquet(path, cols, rows):
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError:
        return False
    types = {
        "size_mg": pa.float64(), "price_usd": pa.float64(), "usd_per_mg": pa.float64(), "in_stock": pa.bool_(),
    }
    arrays = []
    for c in cols:
        vals = [r.get(c) for r in rows]
        arrays.append(pa.array(vals, type=types.get(c, pa.string())))
    table = pa.Table.from_arrays(arrays, names=cols)
    tmp = path + ".tmp"
    pq.write_table(table, tmp, compression="zstd")
    os.replace(tmp, path)
    return True


def scan_urls(rows):
    bad = []
    for r in rows:
        p = urlparse(r["url"])
        for k in parse_qs(p.query):
            if is_tracking(k):
                bad.append(r["url"])
    return bad


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--site", required=True, help="path to a PeptiAI site checkout (read only)")
    ap.add_argument("--out", default=DEFAULT_OUT, help="dataset repo root (default: this repo)")
    a = ap.parse_args()
    site = os.path.abspath(a.site)
    data = os.path.join(os.path.abspath(a.out), "data")
    os.makedirs(data, exist_ok=True)

    denied, denylist_entries = load_denylist(site)
    listings, info = build_listings(site, denied)
    names = compound_names(site, listings)
    daily, days, dinfo = build_daily(site, names, denied)

    bad = scan_urls(listings)
    if bad:
        sys.exit(f"tracking parameters still present in {len(bad)} URLs, e.g. {bad[0]}")

    write_csv(os.path.join(data, "listings.csv"), LISTING_COLS, listings,
              {"size_mg": 4, "price_usd": 2, "usd_per_mg": 4})
    pq_ok = write_parquet(os.path.join(data, "listings.parquet"), LISTING_COLS, listings)
    if not pq_ok and os.path.exists(os.path.join(data, "listings.parquet")):
        os.remove(os.path.join(data, "listings.parquet"))
    write_csv(os.path.join(data, "daily_median_usd_per_mg.csv"), DAILY_COLS, daily,
              {"vial_size_mg": 4, "lowest_usd_per_mg": 4, "p25_usd_per_mg": 4, "median_usd_per_mg": 4, "p75_usd_per_mg": 4})

    manifest = {
        "dataset": "PeptiAI Peptide Price Index",
        "source_site": "https://peptiai.io",
        "source_feed_generated_at_utc": info["feed_generated_at"],
        "listings_rows": len(listings),
        "listings_vendors": len({r["vendor_slug"] for r in listings}),
        "listings_compounds": len({r["compound_slug"] for r in listings}),
        "listings_in_stock": sum(1 for r in listings if r["in_stock"]),
        "tracking_params_stripped_from_urls": info["tracking_params_stripped"],
        "non_vendor_urls_dropped": info["non_vendor_urls_dropped"],
        "daily_median_rows": len(daily),
        "daily_snapshot_days": days,
        "listings_denylisted_vendor_rows_dropped": info["denylisted_vendor_rows_dropped"],
        "denylist_entries": denylist_entries,
        "denylisted_vendors_excluded_from_history": dinfo["denylisted_vendors_excluded_from_history"],
        "denylisted_history_rows_excluded": dinfo["denylisted_history_rows_excluded"],
        "parquet_written": pq_ok,
        "license": "CC BY 4.0",
        "attribution": "PeptiAI.io",
        "operator": "Forseti Ventures, Inc.",
    }
    with open(os.path.join(data, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=1)
        f.write("\n")
    print(json.dumps(manifest, indent=1))


if __name__ == "__main__":
    main()
