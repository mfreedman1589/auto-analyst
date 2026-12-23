# auto_analyst_engine

The Auto-Sales Analyst scan engine as an importable package: URL categorizing,
VIN / page-ID extraction, the page checker, MarketCheck resolution and its call
governor, the valuation estimate, and the facts JSON (schema v2) builder.

It does not import Streamlit, read secrets or session state, talk to Google
Sheets, or draw charts. Nothing touches the network or reads configuration at
import time. Dependencies: `requests`, `beautifulsoup4`, `pandas`, `pytz`.

The Streamlit app (`app.py`, repo root) imports the engine and calls
`run_scan`. The Dealer Inspire / Algolia credential vault is not part of the
engine; it stays in `app.py`, which hands its results in (see `vin_status` and
`page_checker` below).

## Install

```
pip install -e C:\projects\auto-analyst
pip install "git+https://github.com/<owner>/<repo>@<commit>"
```

Both install the `auto_analyst_engine` package only (not `app.py`).

## Use

```python
import pandas as pd
import auto_analyst_engine as eng

eng.new_state()                                   # fresh per-scan state for this thread
prep = eng.prepare_page_visits(pd.read_csv("unique_page_visits.csv"))
config = eng.EngineConfig(marketcheck_key=None)   # None = MarketCheck off
store = eng.InMemoryStore()                       # or PostgrestStore(url, service_key), or your own

# 1. Scan the pages; spend nothing on MarketCheck yet.
cache = {}                                        # url -> status; lets a later call skip the fetch
first = eng.run_scan(prep.rows, config=config, store=store, page_cache=cache,
                     marketcheck_domains=set())

# 2. What would the blocked stores cost?
est = eng.estimate_marketcheck(first.summary.blocked_vehicles, config, store,
                               listing_counts=None)

# 3. Run again for the stores you accept. No page is fetched twice.
eng.new_state()
final = eng.run_scan(prep.rows, config=config, store=store, page_cache=cache,
                     marketcheck_domains=set(est["routes"]), marketcheck_routes=est["routes"])

df = eng.normalize_report_frame(final.df)
vdp_df = df[df["Category"].str.contains("VDP", na=False)]
sold_df = vdp_df[vdp_df["Is Sold"]]
facts = eng.build_facts_json(df, vdp_df, sold_df, None,
                             {"min_visitors": 1, "vdp_mode": "highlight", "he_threshold": 5},
                             "Report name", report_month=(2026, 11))
```

## Public API

### EngineConfig

```python
@dataclass
class EngineConfig:
    marketcheck_key: Optional[str] = None      # None = MarketCheck off
    marketcheck_endpoint: str = "https://api.marketcheck.com/v2/dealerships/inventory"
    page_size: int = 10                        # listings per call
    page_cap: int = 500                        # pagination ceiling per inventory slice
    budget: int = 75                           # calls per budget pass
    monthly_cap: int = 450                     # all runs, all apps sharing the ledger; 0 = off
    cache_days: int = 7                        # ACTIVE answers / complete pulls; 0 = cache off
    auto_continue: int = 1                     # 1 = up to 4 budget passes per run
    min_unresolved: int = 10                   # unchecked pages before a domain counts as blocked
    vehicle_lookup_endpoint: Optional[str] = None   # per-vehicle route; None = marketcheck_endpoint
    max_workers: int = 30
    per_domain_concurrency: Optional[int] = 4  # None = unlimited (and no gap)
    per_domain_min_gap_seconds: float = 0.15
    blocked_domain_breaker: Optional[int] = 8  # None = off
```

`per_domain_concurrency=None, blocked_domain_breaker=None` is the script's
original unlimited behaviour. With the breaker on, a domain that returns that
many firewall blocks in a row is not requested again in that scan; its
remaining pages get the same firewall-block status (so they stay eligible for
MarketCheck) and are counted in `summary.pages_skipped`.

Requests to the Inventory Search endpoint
(`https://api.marketcheck.com/v2/search/car/active`, `eng.SEARCH_ENDPOINT`) are
shaped differently, as in the original script: rows are capped at 50 and a
store pull that comes back partial is finished per vehicle.

### Scan

```python
prepare_page_visits(df_raw) -> PreparedRows
    # .rows (DataFrame: Page Url, Attributed Unique Visitors, Category, Dealer)
    # .is_multi_dealer, .domains, .visit_column, .ad_rows_dropped
    # raises VisitsColumnNotFound (.columns) when no visits column is found

run_scan(rows, config=None, store=None, session_factory=None, vin_status=None,
         progress=None, should_stop=None, page_cache=None, marketcheck_domains=None,
         marketcheck_routes=None, page_checker=None, state=None, app=None, job_id=None,
         clock=None) -> ScanResult
```

| argument | meaning |
| --- | --- |
| `rows` | `prepare_page_visits(...).rows`. Not modified. |
| `config` | `EngineConfig`. Default: `EngineConfig()` (MarketCheck off). |
| `store` | the store (below). `None` = a throwaway `InMemoryStore`. |
| `session_factory` | `() -> requests.Session`. Default `eng.default_session` (3 retries on 429/5xx, as the script). |
| `vin_status` | optional pre-pass answers `{domain: {vin_or_page_id: status}}`. The engine never builds this. |
| `progress` | `progress(done, total, message)`. Page scan: counts, `message is None`. Start of each MarketCheck pass: `done`/`total` are `None`, `message` is a sentence. An exception raised from it ends the scan; finished pages are still put in `page_cache`. |
| `should_stop` | `() -> bool`. `True` ends the scan early: `result.df is None`, `summary.stopped`, no MarketCheck. |
| `page_cache` | `get(url) -> status or None`, `put(url, status)`; a plain dict also works. A page found there is never fetched. Only fetched results are put (not breaker skips, not MarketCheck answers). |
| `marketcheck_domains` | `None` = automatic (every domain with `min_unresolved`+ unchecked pages). A set = only those of the blocked domains. Empty set = never spend. |
| `marketcheck_routes` | `{domain: "pull" or "vehicles"}` from `estimate_marketcheck`. `"vehicles"` = one lookup per viewed vehicle; anything else = the store pull. |
| `page_checker` | `(url, session, ignored_domains, ignore_lock, vin_status) -> status`. Default `eng.scan_url`. |
| `state` | a `ScanState`; default the current one. |
| `app`, `job_id` | written to the ledger with each spend. |
| `clock` | `() -> aware datetime` used for cache expiry (tests). |

```python
ScanResult.df            # rows + Sold_Status, Is Sold, Vehicle Name, VIN, Type, Est. Value, Price Tier
                         # (Category becomes "New VDP" / "Used VDP"); None if stopped
ScanResult.page_results  # {url: status}
ScanResult.summary       # ScanSummary (.as_dict() for JSON)

ScanSummary: total_pages, pages_from_cache, pages_fetched, pages_skipped,
    skipped_by_domain {domain: n}, breaker_tripped [domain], stopped,
    blocked_domains {domain: unchecked vehicle pages},
    blocked_vehicles {domain: [VIN or "id:<page id>", ...]}, skipped_stragglers,
    withheld_domains [{"domain", "sold_rate"}], scan_seconds, marketcheck_seconds,
    marketcheck: MarketCheckSummary

MarketCheckSummary: status ("not_needed" | "not_selected" | "no_key" |
    "ledger_unavailable" | "ran"), domains, total_unresolved, resolved, leftover,
    cache_hits, calls_used, calls_by_domain, passes,
    stop_reason (None | "budget" | "monthly" | "limit" | "errors"),
    budget_stop, monthly_stop, last_error, calls_this_month_before,
    calls_this_month_after, store_errors
```

Status strings are the script's: `Available`, `SOLD (...)`, `ERROR (...)`, `N/A`.

Spending rules: every MarketCheck call goes through the governor. A run never
uses more than `budget` calls per pass (at most 4 passes), and never spends
once `store.calls_this_month()` plus this run's calls reaches `monthly_cap`.
If the ledger cannot be read, nothing is spent (`status ==
"ledger_unavailable"`). Each dealer's spend is written to the ledger, and what
its lookups found is written to the cache, as soon as that dealer finishes or
is interrupted.

```python
estimate_marketcheck(blocked, config, store, listing_counts=None, clock=None) -> dict
```

`blocked` is `{domain: viewed_vehicle_count}` or `{domain: [vehicle key, ...]}`
(`summary.blocked_domains` / `summary.blocked_vehicles`; with keys, vehicles
already in the cache are not charged). `listing_counts` is `{domain: live
listings}`; without it a store's pull cost is unknown.

```python
{"stores": {domain: {
     "viewed": int, "cached": int, "to_look_up": int,
     "no_vin": int | None,          # uncached links with a page ID instead of a VIN (key lists only)
     "vehicle_calls": int,          # route "vehicles": one per uncached vehicle with a VIN
     "listing_count": int | None,
     "pull_calls": int | None,      # route "pull": ceil(listing_count / page_size)
     "pull_unknown": bool,          # True when pull_calls is None
     "pull_probe_calls": 0 | 1,     # 1 = one call would be needed to learn the listing count
     "pull_over_cap": bool,         # listing_count > page_cap: a sliced pull, cost not predictable
     "route": "cached" | "pull" | "vehicles",
     "calls": int | None}},         # None: only a pull works and its size is not known
 "routes": {domain: "pull" | "vehicles"},   # for run_scan(marketcheck_routes=...)
 "probe_calls": 0 | 1,                      # the run's single reachability call
 "total_calls": int,                        # known costs only
 "unknown_cost_stores": [domain],           # stores whose cost is not in total_calls
 "calls_this_month": int, "monthly_cap": int | None,
 "calls_left_this_month": int | None, "fits_this_month": bool | None,
 "run_budget": int, "fits_run_budget": bool | None}    # None while a cost is unknown
```

The cheaper known route is chosen; a tie goes to the pull. A store whose links
mostly carry page IDs can only be matched by a pull, so it gets the pull even
when that costs more, and `calls` is `None` when its listing count is unknown.

```python
probe_listing_counts(domains, config, store, session_factory=None, app=None, job_id=None) -> dict
```

One call per domain to learn how many listings each store has live (the
`listing_counts` above). The calls go through the governor and the ledger.
Returns `{"counts": {domain: n}, "calls_used", "status", "stop_reason", "last_error"}`.

### Facts JSON

```python
build_facts_json(df, vdp_df, sold_df, missed_df, metrics, report_id,
                 dealer_group=None, report_ctx=None, report_month=None,
                 store_vdp_df=None, store_sold_df=None, group_name=None) -> dict | None
facts_filename(report_id, facts) -> str
```

`report_month` is `(year, month)` and is always passed in; without it the
function returns `None` (no analysis period, no facts file). Schema version 2,
unchanged: `schema_version`, `meta`, `sites`, `totals`, and `by_site` for a
group.

- `store_vdp_df` / `store_sold_df`: the store frames (`store_frame`, filtered
  the way the deck filters them). When given, each `by_site` block is built
  from them, so a store's figures are the deck's own.
- `meta.group_name` is the `group_name` passed in (what a rep entered), else
  the name of the one real group site, else absent. It is never a store's name.
- `fallback_priced_vehicles` (totals and each site): viewed vehicles whose
  model and make have no reference price, valued from `FALLBACK_PRICE`. For
  the rep's notes, never client copy; the dollar figures include them.

### Vehicle keys, counts and the recheck

- **Joined rows.** `prepare_page_visits` splits a row that joins several
  addresses with encoded line breaks (`%0A`) into one row per address before
  categorizing; `PreparedRows.joined_rows_split` says how many rows it split.
- **Vehicle key.** `vehicle_keys(frame)`: a VIN, else the listing ID of a
  `/new/`, `/used/` or `/cpo/` page whose name starts with a model year and
  ends in a hyphen plus exactly 12 hex characters (`listing_id(url)`), or the
  32-character page ID a vehicle address ends in (`page_id(url)`): the same
  car under `/certified/` and `/used/`, or on two sister stores' sites, is one
  vehicle even after it has sold and no page shows a VIN. A VIN
  always wins; any other link has no key and is its own vehicle.
  `dedupe_vehicles_by_vin` counts by this key.
- **Group and store counts.** `count_vehicles(vehicle_pages(frame), {domain:
  store key}, group_sites=())`: a store counts every vehicle viewed on its own
  site, the group counts each vehicle once, and `stores_exceed_group` is true
  when store rows add up to more than the group. `failed_min_pages` and
  `skip_model` are the caller's options.
- **Recheck.** A listing-ID page that is not found is looked for once under the
  other pre-owned prefix (`/used` <-> `/cpo`) on the same site before it reads
  as sold: at most `EngineConfig.recheck_limit` (300; 0 = off) per report, one
  try, `recheck_timeout` (4s), no retries. Past the limit the page stays sold.
  `ScanSummary.recheck` = `{used, flipped, refused, over_limit, limit}`;
  `over_limit` is how many were not rechecked. Pass one `recheck={}` dict to
  every `run_scan` of a report so the limit is per report.
- **Spot-check flag.** `unconfirmed_404_sites(sold_rows)` names stores where
  most sold vehicles are listing-ID pages that were not found and showed no
  VIN. It changes no figure; each app decides how to show it.

### New or used, names, rooftops and prices

- **New or used.** `extract_type(url)` reads the path first
  (`path_condition`): a `/new/` segment is new; `/used/`, `/certified/`,
  `/cpo/`, `/exotic-used/`, `/wholesale-used/` are used. The model year only
  decides when the path says nothing. `categorize` reads
  `certified-inventory`, `bargain-inventory` and `wholesale-used-inventory`
  as used searches.
- **Names.** `place_tokens(urls)` finds a site's own city/state words (the
  words every page-ID vehicle address on the domain ends with);
  `clean_name_universal(url, places)` drops them, drops a make written twice,
  and writes the `NAME_CASE` spellings (RAV4, CR-V, CX-30, WRX, INEOS, ...).
  `run_scan` does both. Model tables already count a hybrid or plug-in with
  its base model; `has_hybrid_versions(frame)` says when to print
  `HYBRID_NOTE`.
- **Rooftops.** `single_make_sites(frame)`: domains whose new vehicle pages
  are one make. Pass it as `rooftops` to `is_group_site_url`; with no sheet
  flag and no name to go on, such a site is a store, not the group site.
- **Prices.** A vehicle whose model and make have no reference price is
  still valued from the flat `FALLBACK_PRICE` ($35,000 new, depreciated by age
  when used). `fallback_priced(frame)` says which rows those are. The strict
  rule (no value at all for them) waits for reference prices: `get_price_tier`
  already gives `UNPRICED_TIER` for a missing value and
  `priced_tier_counts(frame)` leaves such rows out of tier charts.

### Other functions

`categorize`, `extract_vin`, `is_plausible_vin`, `url_key`, `get_year`,
`extract_type`, `estimate_value`, `get_price_tier`, `clean_name_universal`,
`normalize_model`, `split_make_model`, `display_model_name`,
`dealer_display_name`, `is_group_site_url`, `resolve_dealer_names`,
`normalize_report_frame`, `dedupe_vehicles_by_vin`, `traffic_category`,
`scan_url`, `check_universal_status`, `resolve_dealer_marketcheck`,
`high_engagement_stats`. They are the script's functions, moved.

## Per-scan state

Dealer names and VINs read off pages during a scan, and the caller's dealer-name
overrides, live in a `ScanState` (`eng.state`). The script kept them in module
globals that were fresh on every Streamlit run; call `eng.new_state(...)` to get
the same:

```python
eng.new_state(dealer_display_names={domain: "Name"},      # optional overrides
              dealer_group_flags={domain: True},          # optional is-group-site overrides
              config=config)
```

`dealer_display_name`, `is_group_site_url` and `build_facts_json` read the
current state, so build the facts JSON in the state the scan ran in (or pass
`state=` to `run_scan` and wrap later calls in `with eng.use_state(state):`).
State is per thread/context; `run_scan` hands it to its worker threads.

## The store

The engine is given a store; it never builds one from settings. Four methods:

```python
calls_this_month() -> int
    # MarketCheck calls recorded since 00:00 UTC on the 1st of the current month,
    # across every app and job sharing the ledger. May raise; then nothing is spent.

record_calls(n, domain=None, app=None, job_id=None) -> None
    # Append one ledger row for n calls just spent. n <= 0: do nothing.

get_inventory(domain) -> dict | None
    # The stored record for a dealer domain (lowercase, no "www."), or None.

put_inventory(domain, record) -> None
    # Replace the stored record for the domain.
```

A record is plain JSON:

```python
{"active": {"<KEY>": "<ISO-8601 UTC timestamp last seen listed>", ...},
 "sold":   {"<KEY>": "<ISO-8601 UTC timestamp confirmed absent>", ...},
 "complete_at": "<ISO-8601 UTC timestamp of the last complete store pull>" or None,
 "vins":   {"id:<page id>": "<VIN>", ...}}
```

`KEY` identifies a vehicle: its VIN, or `id:<page id>` for a dealer whose
vehicle links carry a page ID instead of a VIN (`store.vehicle_key`). Such
dealers are matched against MarketCheck by link, and `vins` keeps the VIN each
matched listing carried so a cached answer reports the same VIN a live one does.

A store only keeps and returns records. The engine decides what they mean, in
`store.merge_inventory` and `store.inventory_view`, so every implementation
behaves the same:

- A vehicle confirmed **sold/absent** is kept with **no expiry**.
- A vehicle last seen **active** is trusted for `cache_days`, then looked up again.
- A **complete pull** marker is trusted for `cache_days`. While it is fresh,
  any vehicle of that dealer not in `active` is sold.
- The newest answer wins: a key is in `active` or `sold`, never both. A complete
  pull moves every previously-active key it no longer lists to `sold`.
- Both complete pulls and single-vehicle answers are remembered, and so are the
  listings seen by a pull that a budget stop interrupted.

The engine reads a record once per blocked domain per scan and writes it back
after each dealer's lookups (read, merge, write: last writer wins if two scans
update one dealer at the same moment).

Shipped: `InMemoryStore(clock=None)` and `PostgrestStore(url, service_key,
timeout=15, session=None)`, which uses Supabase's REST API with plain
`requests`. `shared_memory_store()` returns one process-wide `InMemoryStore`.
`PostgrestStore` raises `StoreError` on any failure.

### Tables (paste into the Supabase SQL editor; safe to run twice)

```sql
-- MarketCheck call ledger: one row per spend.
create table if not exists public.marketcheck_calls (
    id        uuid        primary key default gen_random_uuid(),
    called_at timestamptz not null default now(),
    app       text,
    domain    text,
    calls     integer     not null check (calls > 0),
    job_id    text
);
create index if not exists marketcheck_calls_called_at_idx
    on public.marketcheck_calls (called_at);
alter table public.marketcheck_calls enable row level security;
grant select, insert, update, delete on public.marketcheck_calls to service_role;

-- Dealer-inventory cache: one row per dealer domain.
--   active / sold: {"<VIN or id:page-id>": "<ISO-8601 UTC timestamp>"}
--   vins:          {"id:<page id>": "<VIN>"}
create table if not exists public.marketcheck_inventory_cache (
    domain      text        primary key,
    active      jsonb       not null default '{}'::jsonb,
    sold        jsonb       not null default '{}'::jsonb,
    complete_at timestamptz,
    vins        jsonb       not null default '{}'::jsonb,
    updated_at  timestamptz not null default now()
);
alter table public.marketcheck_inventory_cache enable row level security;
grant select, insert, update, delete on public.marketcheck_inventory_cache to service_role;
```

No policies are created: only the service-role key can read or write.

## Tests and the before/after proof

`python -m pytest` runs `tests/` with no network: synthetic HTML for the page
checker, the per-domain limiter and breaker, the governor and monthly cap, the
cache rules above, `estimate_marketcheck`, and `run_scan` to `build_facts_json`
on a synthetic two-site group.

`proof/` holds the harness that runs the original script and this one on the
same recorded responses and compares their facts JSON and deck text. It takes
the paths to the real export and the recorded responses as arguments; neither
is in the repo.
