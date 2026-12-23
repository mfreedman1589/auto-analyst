"""run_scan: the scan that used to be inline in the Streamlit script's
`if run_analysis_clicked:` block, as a plain function. Also the upload
normalizer (prepare_page_visits) and the MarketCheck cost estimate.

The page loop, the MarketCheck passes and the post-scan frame building follow
the original line for line; what is new is marked "Engine:".
"""
import concurrent.futures
import math
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field, asdict
from typing import Optional
from urllib.parse import urlparse

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .config import EngineConfig
from .state import current_state, set_state, use_state, new_recheck_counts, HARVESTED_VINS
from .store import (InMemoryStore, PAGE_ID_PREFIX, inventory_view, merge_inventory, utcnow,
                    vehicle_key)
from .vehicles import (extract_vin, extract_type, get_year, is_plausible_vin,
                       clean_name_universal, estimate_value, get_price_tier, place_tokens)
from .dealers import (_dealer_domain, dealer_display_name, harvest_names_for_unnamed,
                      resolve_dealer_names)
from .pages import (categorize, is_ad_tracker_url, model_landing_mask, split_joined_urls,
                    _vin_key, url_key)
from .checker import scan_url
from .marketcheck import (_MCGovernor, _MCStop, _mc_resolve_vins, redact_secrets,
                          resolve_dealer_marketcheck)

MC_PROBE_URL = "https://api.marketcheck.com/v2/search/car/active"
_FIREWALL_PREFIXES = ("ERROR (Website Firewall Blocked Scan", "ERROR (Cloudflare Bot Block")


# ----------------------------------------------------------------------
# Upload -> page-visit rows
# ----------------------------------------------------------------------
class VisitsColumnNotFound(ValueError):
    def __init__(self, columns):
        super().__init__("no visits column found")
        self.columns = [str(c) for c in columns]


@dataclass
class PreparedRows:
    rows: pd.DataFrame            # Page Url, Attributed Unique Visitors, Category, Dealer (+ any others)
    is_multi_dealer: bool
    domains: list
    visit_column: Optional[str]   # the header used for visits when it wasn't the standard one
    ad_rows_dropped: int
    joined_rows_split: int = 0    # rows that held several addresses (engine change)


def prepare_page_visits(df_raw):
    """
    The uploaded "Unique Page Visits by URL" export -> the rows run_scan takes.
    Finds the URL and visits columns, cleans the numbers, drops blank and
    ad-tracker rows, and adds Category and Dealer. Raises VisitsColumnNotFound
    when no visits column can be identified.
    """
    df_raw = df_raw.copy()
    url_col = 'Page Url' if 'Page Url' in df_raw.columns else 'Page URL' if 'Page URL' in df_raw.columns else df_raw.columns[0]
    df_raw.rename(columns={url_col: 'Page Url'}, inplace=True)

    # Visits column: the Unified Dashboard exports "Attributed Unique Visitors",
    # but merged/rebuilt files often use another header ("Unique Visits" etc.).
    # Detect it by name, then fall back to the first numeric column.
    used_col = None
    if 'Attributed Unique Visitors' not in df_raw.columns:
        _visit_col = None
        _aliases = ['unique visits', 'unique visitors', 'attributed unique visits',
                    'attributed visitors', 'attributed visits', 'visits', 'visitors',
                    'total visits', 'sessions', 'unique page visits', 'page views']
        _lookup = {str(c).strip().lower(): c for c in df_raw.columns}
        for _a in _aliases:
            if _a in _lookup:
                _visit_col = _lookup[_a]
                break
        if _visit_col is None:
            for _c in df_raw.columns:
                if _c == 'Page Url':
                    continue
                _test = pd.to_numeric(
                    df_raw[_c].astype(str).str.replace(r'[,\s]', '', regex=True),
                    errors='coerce')
                if _test.notna().sum() >= max(1, int(len(df_raw) * 0.8)):
                    _visit_col = _c
                    break
        if _visit_col is None:
            raise VisitsColumnNotFound(df_raw.columns)
        df_raw.rename(columns={_visit_col: 'Attributed Unique Visitors'}, inplace=True)
        if str(_visit_col) != 'Attributed Unique Visitors':
            used_col = str(_visit_col)

    # Numbers may carry thousands separators or come from projected/merged data.
    df_raw['Attributed Unique Visitors'] = pd.to_numeric(
        df_raw['Attributed Unique Visitors'].astype(str).str.replace(r'[,\s]', '', regex=True),
        errors='coerce').fillna(0).round().astype(int)

    df_raw = df_raw.dropna(subset=['Page Url'])
    df_raw = df_raw[df_raw['Page Url'].astype(str).str.strip() != '']
    df_raw, joined_split = split_joined_urls(df_raw)   # engine change: before categorizing
    _ads = df_raw['Page Url'].map(is_ad_tracker_url)
    ads_dropped = int(_ads.sum())
    if _ads.any():
        df_raw = df_raw[~_ads]

    df_raw['Category'] = df_raw['Page Url'].apply(categorize)
    _landing = model_landing_mask(df_raw)          # model brochure pages aren't vehicles
    if _landing.any():
        df_raw.loc[_landing, 'Category'] = 'Other'

    unique_domains_list = df_raw['Page Url'].apply(lambda x: urlparse(str(x)).netloc.replace('www.', '').lower()).unique()
    unique_domains_list = [d for d in unique_domains_list if d]
    is_multi_dealer = len(unique_domains_list) > 1

    df_raw['Dealer'] = df_raw['Page Url'].apply(lambda x: dealer_display_name(x, is_multi_dealer))
    return PreparedRows(rows=df_raw, is_multi_dealer=is_multi_dealer, domains=list(unique_domains_list),
                        visit_column=used_col, ad_rows_dropped=ads_dropped,
                        joined_rows_split=joined_split)


# ----------------------------------------------------------------------
# Results
# ----------------------------------------------------------------------
@dataclass
class MarketCheckSummary:
    # "not_needed" | "not_selected" | "no_key" | "ledger_unavailable" | "ran"
    status: str = "not_needed"
    domains: list = field(default_factory=list)       # domains routed to MarketCheck this run
    total_unresolved: int = 0                         # vehicles on those domains
    resolved: int = 0                                 # of them, answered (cache or live)
    leftover: int = 0
    cache_hits: int = 0                               # answered from the store, 0 calls
    calls_used: int = 0                               # live calls spent this run
    calls_by_domain: dict = field(default_factory=dict)
    passes: int = 0                                   # budget passes run
    stop_reason: Optional[str] = None                 # None | "budget" | "monthly" | "limit" | "errors"
    budget_stop: bool = False
    monthly_stop: bool = False
    last_error: Optional[str] = None                  # redacted
    calls_this_month_before: Optional[int] = None
    calls_this_month_after: Optional[int] = None
    store_errors: list = field(default_factory=list)


@dataclass
class ScanSummary:
    total_pages: int = 0                # vehicle pages in the rows (duplicates included)
    pages_from_cache: int = 0           # served by the page cache, not fetched
    pages_fetched: int = 0
    pages_skipped: int = 0              # not fetched: their domain's breaker had tripped
    skipped_by_domain: dict = field(default_factory=dict)
    breaker_tripped: list = field(default_factory=list)
    stopped: bool = False               # should_stop() ended the scan early (df is None)
    blocked_domains: dict = field(default_factory=dict)    # domain -> unchecked vehicle pages (>= min_unresolved)
    blocked_vehicles: dict = field(default_factory=dict)   # domain -> [VIN or "id:<page id>", ...]
    skipped_stragglers: int = 0         # unchecked pages on domains below min_unresolved
    marketcheck: MarketCheckSummary = field(default_factory=MarketCheckSummary)
    withheld_domains: list = field(default_factory=list)   # [{"domain", "sold_rate"}] sanity guard
    scan_seconds: float = 0.0
    marketcheck_seconds: float = 0.0
    # /used <-> /cpo rechecks: used, flipped, refused, over_limit (not rechecked), limit
    recheck: dict = field(default_factory=dict)

    def as_dict(self):
        return asdict(self)


@dataclass
class ScanResult:
    df: Optional[pd.DataFrame]   # the rows + Sold_Status, Is Sold, Vehicle Name, VIN, Type, Est. Value, Price Tier
    page_results: dict           # url -> status string
    summary: ScanSummary


# ----------------------------------------------------------------------
# Engine: per-domain politeness
# ----------------------------------------------------------------------
class DomainGate:
    """
    Limits how hard one dealer domain is hit, however many workers there are:
      - at most `concurrency` requests in flight per domain,
      - at least `min_gap` seconds between request starts on a domain,
      - after `breaker` consecutive firewall blocks the domain is not
        requested again this scan; its remaining pages get the same
        firewall-block status without a fetch.
    concurrency=None switches the first two off; breaker=None the third.
    """

    class _Dom:
        def __init__(self, concurrency):
            self.sem = threading.BoundedSemaphore(concurrency) if concurrency else None
            self.gap_lock = threading.Lock()
            self.next_start = 0.0
            self.streak = 0
            self.tripped = None       # the status string to hand out once tripped
            self.skipped = 0

    def __init__(self, concurrency=None, min_gap=0.0, breaker=None, sleep=time.sleep,
                 monotonic=time.monotonic):
        self.concurrency = int(concurrency) if concurrency else None
        self.min_gap = float(min_gap or 0.0) if self.concurrency else 0.0
        self.breaker = int(breaker) if breaker else None
        self._sleep, self._monotonic = sleep, monotonic
        self._lock = threading.Lock()
        self._doms = {}

    def _dom(self, domain):
        with self._lock:
            d = self._doms.get(domain)
            if d is None:
                d = self._doms[domain] = self._Dom(self.concurrency)
            return d

    def run(self, domain, fn):
        """Returns (status, fetched)."""
        d = self._dom(domain)
        if d.tripped is not None:
            return self._skip(d)
        if d.sem is not None:
            d.sem.acquire()
        try:
            if d.tripped is not None:
                return self._skip(d)
            if self.min_gap:
                with d.gap_lock:
                    wait = d.next_start - self._monotonic()
                    if wait > 0:
                        self._sleep(wait)
                    d.next_start = self._monotonic() + self.min_gap
            status = fn()
        finally:
            if d.sem is not None:
                d.sem.release()
        if self.breaker:
            with self._lock:
                if str(status).startswith(_FIREWALL_PREFIXES):
                    d.streak += 1
                    if d.streak >= self.breaker and d.tripped is None:
                        d.tripped = status
                else:
                    d.streak = 0
        return status, True

    def _skip(self, d):
        with self._lock:
            d.skipped += 1
        return d.tripped, False

    def tripped(self):
        with self._lock:
            return sorted(k for k, d in self._doms.items() if d.tripped is not None)

    def skipped(self):
        with self._lock:
            return {k: d.skipped for k, d in self._doms.items() if d.skipped}


class _Stopped(Exception):
    """should_stop() said stop while a page was queued."""


class DictPageCache:
    """The page-result cache hook over a plain dict (get(url) / put(url, result))."""
    def __init__(self, d=None):
        self.d = {} if d is None else d

    def get(self, url):
        return self.d.get(url)

    def put(self, url, result):
        self.d[url] = result


def default_session():
    """The session the script built for a scan."""
    session = requests.Session()
    retry_strategy = Retry(total=3, backoff_factor=1, status_forcelist=[429, 500, 502, 503, 504])
    adapter = HTTPAdapter(max_retries=retry_strategy, pool_connections=60, pool_maxsize=60)
    session.mount('https://', adapter)
    session.mount('http://', adapter)
    return session


def _domain_of(url):
    return urlparse(str(url)).netloc.replace('www.', '').lower()


# ----------------------------------------------------------------------
# The scan
# ----------------------------------------------------------------------
def run_scan(rows, config=None, store=None, session_factory=None, vin_status=None,
             progress=None, should_stop=None, page_cache=None, marketcheck_domains=None,
             marketcheck_routes=None, page_checker=None, state=None, app=None, job_id=None,
             clock=None, recheck=None, recheck_session_factory=None):
    """
    Check every vehicle page in `rows`, resolve blocked dealers through
    MarketCheck, and build the analysed frame.

    rows                 DataFrame from prepare_page_visits().rows (needs Page Url,
                         Attributed Unique Visitors, Category, Dealer). Not modified.
    config               EngineConfig (default: EngineConfig(), MarketCheck off).
    store                MarketCheckStore: the monthly ledger and inventory cache.
                         None = a throwaway InMemoryStore.
    session_factory      () -> requests.Session; default_session when None.
    vin_status           optional pre-pass answers {domain: {vin or page id: status}}.
                         The engine never builds this.
    progress             progress(done, total, message). During the page scan message
                         is None; at the start of each MarketCheck pass done and total
                         are None and message is a short sentence.
                         An exception raised from it ends the scan cleanly: finished
                         pages are still put in page_cache, queued ones are dropped.
    should_stop          () -> bool, polled between pages; True ends the scan early
                         (result.df is None, summary.stopped is True, no MarketCheck).
    page_cache           get(url) -> status | None, put(url, status); a plain dict also
                         works. A page found here is never fetched again. Only fetched
                         results are put (not breaker skips, not MarketCheck answers).
    marketcheck_domains  None = automatic routing (every domain with at least
                         config.min_unresolved unchecked pages). A set = only those of
                         the automatically-eligible domains. Empty set = never spend.
    marketcheck_routes   optional {domain: "pull" | "vehicles"} from
                         estimate_marketcheck. "vehicles" = one lookup per viewed
                         vehicle; anything else = the store pull (today's route).
    page_checker         (url, session, ignored_domains, ignore_lock, vin_status) ->
                         status; default checker.scan_url. The Streamlit app passes its
                         vault-aware checker here.
    state                ScanState to use (default: the current one).
    app, job_id          written to the ledger with each spend.
    clock                () -> aware datetime, for cache expiry (tests).
    recheck              dict of this report's /used <-> /cpo recheck counts. Pass the
                         same dict to every run_scan of one report (like page_cache)
                         so the limit is per report; default: a fresh one.
    recheck_session_factory  () -> session for rechecks (tests); default a plain
                         requests.Session, one try and no retries.

    Returns ScanResult(df, page_results, summary).
    """
    config = config or EngineConfig()
    state = state or current_state()
    state.config = config
    state.recheck = recheck if recheck is not None else new_recheck_counts()
    for _k, _v in new_recheck_counts().items():
        state.recheck.setdefault(_k, _v)
    state.recheck_session = recheck_session_factory() if recheck_session_factory else None
    with use_state(state):
        return _run_scan(rows, config, store, session_factory, vin_status, progress,
                         should_stop, page_cache, marketcheck_domains, marketcheck_routes,
                         page_checker or scan_url, state, app, job_id, clock or utcnow)


def _in_state(state, fn, *args):
    set_state(state)          # worker threads do not inherit the caller's context
    return fn(*args)


def _run_scan(rows, config, store, session_factory, vin_status, progress, should_stop,
              page_cache, marketcheck_domains, marketcheck_routes, page_checker, state,
              app, job_id, clock):
    summary = ScanSummary()
    if store is None:
        store = InMemoryStore()
    if isinstance(page_cache, dict):
        page_cache = DictPageCache(page_cache)

    df_raw = rows.copy()
    unique_domains_list = df_raw['Page Url'].apply(_domain_of).unique()
    is_multi_dealer = len([d for d in unique_domains_list if d]) > 1
    vdp_urls = df_raw[df_raw['Category'] == 'VDP']['Page Url'].tolist()
    summary.total_pages = len(vdp_urls)

    vdp_results = {}
    if page_cache is not None:
        for u in dict.fromkeys(vdp_urls):
            hit = page_cache.get(u)
            if hit is not None:
                vdp_results[u] = hit
    _done = sum(1 for u in vdp_urls if u in vdp_results)
    summary.pages_from_cache = len(vdp_results)

    session = (session_factory or default_session)()

    # Per-run blacklist of domains whose API blocked us (403/401/429). Once a
    # domain lands here, every remaining VDP for it skips the API entirely.
    ignored_domains = set()
    ignore_lock = threading.Lock()

    gate = DomainGate(config.per_domain_concurrency, config.per_domain_min_gap_seconds,
                      config.blocked_domain_breaker)
    fetched = set()
    fetched_lock = threading.Lock()

    def _check(url):
        if should_stop is not None and should_stop():
            raise _Stopped()
        status, was_fetched = gate.run(
            _domain_of(url),
            lambda: page_checker(url, session, ignored_domains, ignore_lock, vin_status))
        if was_fetched:
            with fetched_lock:
                fetched.add(url)
        return status

    def _keep(url, status):
        vdp_results[url] = status
        if page_cache is not None and url in fetched:
            page_cache.put(url, status)

    t0 = time.monotonic()
    _todo = [u for u in dict.fromkeys(vdp_urls) if u not in vdp_results]
    total_urls = len(vdp_urls)
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=int(config.max_workers or 30))
    future_to_url = {}
    # Engine: with a per-domain limit, only that many of a domain's pages are
    # handed to the pool at a time, so workers are never parked waiting on one
    # busy site while other sites sit idle. Without a limit everything is
    # queued at once, as the script did.
    per_dom = int(config.per_domain_concurrency) if config.per_domain_concurrency else None
    waiting = defaultdict(deque)      # domain -> urls not yet handed to the pool
    in_flight = defaultdict(int)
    for url in _todo:
        waiting[_domain_of(url)].append(url)

    def _submit(dom):
        started = []
        while waiting[dom] and in_flight[dom] < per_dom:
            url = waiting[dom].popleft()
            in_flight[dom] += 1
            started.append(executor.submit(_in_state, state, _check, url))
            future_to_url[started[-1]] = url
        return started

    if per_dom is None:
        for url in _todo:             # original order
            future_to_url[executor.submit(_in_state, state, _check, url)] = url
        waiting.clear()
    else:
        for dom in list(waiting):
            _submit(dom)
    # Update the progress bar at most ~100 times, not once per URL — on a
    # 1,000+ car report, per-URL updates flood the UI and slow the run.
    progress_step = max(1, total_urls // 100)
    stopped = False
    i = -1
    not_done = set(future_to_url)
    try:
        while not_done and not stopped:
            done_now, not_done = concurrent.futures.wait(
                not_done, return_when=concurrent.futures.FIRST_COMPLETED)
            for future in done_now:
                i += 1
                url = future_to_url[future]
                try:
                    _keep(url, future.result())
                except _Stopped:
                    stopped = True
                except Exception:
                    # A single malformed URL must never abort a large report.
                    with fetched_lock:
                        fetched.add(url)
                    _keep(url, "ERROR (Scan Failed)")
                if stopped or (should_stop is not None and should_stop()):
                    stopped = True
                    break
                if per_dom is not None:
                    dom = _domain_of(url)
                    in_flight[dom] -= 1
                    not_done.update(_submit(dom))
                n_done = _done + i + 1
                if progress is not None and (n_done % progress_step == 0 or n_done == total_urls):
                    progress(n_done, total_urls, None)
    finally:
        # If the caller stops mid-scan, keep whatever already finished and drop
        # the queued work so the stop is immediate.
        for _f, _u in future_to_url.items():
            if _u not in vdp_results and _f.done() and not _f.cancelled():
                try:
                    _keep(_u, _f.result())
                except BaseException:
                    pass
        executor.shutdown(wait=False, cancel_futures=True)
    summary.scan_seconds = round(time.monotonic() - t0, 2)
    summary.recheck = dict(state.recheck, limit=int(config.recheck_limit or 0))
    summary.pages_fetched = len(fetched)
    summary.skipped_by_domain = gate.skipped()
    summary.pages_skipped = sum(summary.skipped_by_domain.values())
    summary.breaker_tripped = gate.tripped()
    if stopped:
        summary.stopped = True
        return ScanResult(df=None, page_results=vdp_results, summary=summary)

    # --- EXTERNAL FALLBACK: resolve anything the normal scan couldn't ------
    # Locked dealers (API rejected + firewall-blocked) leave "ERROR" results.
    # If a MarketCheck key is set, resolve those via MarketCheck's daily inventory.
    t1 = time.monotonic()
    _marketcheck_phase(vdp_urls, vdp_results, config, store, session, marketcheck_domains,
                       marketcheck_routes, progress, state, app, job_id, clock, summary)
    summary.marketcheck_seconds = round(time.monotonic() - t1, 2)

    # Names read off the dealers' own pages are only known after the scan.
    try:
        harvest_names_for_unnamed(df_raw['Page Url'].tolist(), session)
    except Exception:
        pass
    try:
        _name_map = resolve_dealer_names(df_raw['Page Url'].tolist(), is_multi_dealer)
        df_raw['Dealer'] = df_raw['Page Url'].apply(
            lambda u: _name_map.get(_dealer_domain(u)) or dealer_display_name(u, is_multi_dealer))
    except Exception:
        pass
    df_raw['Sold_Status'] = df_raw['Page Url'].map(vdp_results).fillna('N/A')
    df = df_raw.copy()

    df['Is Sold'] = df['Sold_Status'].str.startswith('SOLD')
    _places = place_tokens(df['Page Url'].tolist())
    df['Vehicle Name'] = df['Page Url'].apply(
        lambda u: clean_name_universal(u, _places.get(_dealer_domain(u), ())))
    df['VIN'] = df['Page Url'].apply(
        lambda u: extract_vin(u) if extract_vin(u) != 'N/A'
        else HARVESTED_VINS.get(_vin_key(u), 'N/A'))
    df['Type'] = df['Page Url'].apply(extract_type)

    # --- SANITY GUARD (data quality only): if nearly everything reads SOLD AND
    # we couldn't read real VINs off this dealer's pages, the matching itself
    # failed (e.g. a site whose VDP URLs carry page IDs rather than VINs) and
    # the "sales" are false. Withhold those.
    # NOTE: a high sold rate on its own is NOT an error — an older report
    # naturally shows most cars sold. That case is handled by a dismissible
    # advisory in the results view, and the data is left intact.
    try:
        _checked = df[df['Sold_Status'].astype(str).str.match(r'SOLD|Available')]
        _dom_of = lambda u: urlparse(str(u)).netloc.replace('www.', '').lower()
        for _dom, _grp in _checked.groupby(df['Page Url'].apply(_dom_of)):
            if len(_grp) < 10:
                continue
            _sold_rate = _grp['Sold_Status'].astype(str).str.startswith('SOLD').mean()
            _bad_vins = (_grp['Page Url'].apply(extract_vin) == 'N/A').mean()
            if _sold_rate >= 0.9 and _bad_vins > 0.5:
                _idx = df['Page Url'].apply(_dom_of) == _dom
                df.loc[_idx & df['Is Sold'], 'Sold_Status'] = 'ERROR (Verification Failed)'
                df.loc[_idx, 'Is Sold'] = False
                summary.withheld_domains.append({'domain': _dom, 'sold_rate': float(_sold_rate)})
    except Exception:
        pass

    vdp_mask = df['Category'] == 'VDP'
    df.loc[vdp_mask, 'Category'] = df.loc[vdp_mask, 'Type'] + ' VDP'

    df['Est. Value'] = df.apply(estimate_value, axis=1)
    df['Price Tier'] = df['Est. Value'].apply(get_price_tier)

    return ScanResult(df=df, page_results=vdp_results, summary=summary)


def _marketcheck_phase(vdp_urls, vdp_results, config, store, session, marketcheck_domains,
                       marketcheck_routes, progress, state, app, job_id, clock, summary):
    mc = summary.marketcheck
    mc_key = config.marketcheck_key
    MC_MIN_UNRESOLVED = int(config.min_unresolved or 0)
    MC_BUDGET = int(config.budget or 0)
    MC_MONTH_CAP = int(config.monthly_cap or 0)
    MC_CACHE_DAYS = int(config.cache_days or 0)

    mc_by_domain = defaultdict(list)   # domain -> [(url, vin)]
    # Engine: walk the pages in upload order. (The script walked them in the
    # order their checks happened to finish, which changed run to run.)
    for url in dict.fromkeys(vdp_urls):
        res = vdp_results.get(url)
        if str(res).startswith("ERROR") and "No VIN" not in str(res):
            v = extract_vin(url)
            # Vehicles without a readable VIN are still included: dealers whose
            # VDP links carry page IDs instead of VINs are resolved by matching
            # those links against the live listings (see _mc_apply_by_url).
            dom = urlparse(str(url)).netloc.replace('www.', '').lower()
            mc_by_domain[dom].append((url, v))

    # Blocked-site signature check: only dealers with MC_MIN_UNRESOLVED or more
    # unchecked vehicles qualify — a handful of stragglers on an otherwise
    # healthy site is scan noise, not a blocked website.
    summary.skipped_stragglers = sum(len(its) for d, its in mc_by_domain.items()
                                     if len(its) < MC_MIN_UNRESOLVED)
    mc_by_domain = defaultdict(list, {d: its for d, its in mc_by_domain.items()
                                      if len(its) >= MC_MIN_UNRESOLVED})
    summary.blocked_domains = {d: len(its) for d, its in mc_by_domain.items()}
    summary.blocked_vehicles = {d: [vehicle_key(v, url_key(u)) for u, v in its]
                                for d, its in mc_by_domain.items()}
    if not mc_by_domain:
        return
    # Engine: the caller may limit which blocked domains use MarketCheck.
    if marketcheck_domains is not None:
        allowed = {str(d).replace('www.', '').lower() for d in marketcheck_domains}
        mc_by_domain = defaultdict(list, {d: its for d, its in mc_by_domain.items() if d in allowed})
        if not mc_by_domain:
            mc.status = "not_selected"
            return
    mc.domains = list(mc_by_domain)
    total_unres = sum(len(v) for v in mc_by_domain.values())
    mc.total_unresolved = total_unres
    mc.leftover = total_unres
    if not mc_key:
        mc.status = "no_key"
        return
    # Engine: the month's spend comes from the store's ledger. If it cannot be
    # read, nothing is spent.
    try:
        month_base = int(store.calls_this_month() or 0)
    except Exception as e:
        mc.status = "ledger_unavailable"
        mc.store_errors.append(redact_secrets(f"calls_this_month: {e}"))
        return
    mc.status = "ran"
    mc.calls_this_month_before = month_base

    MC_AUTO_PASSES = config.auto_passes()
    routes = {str(d).replace('www.', '').lower(): r for d, r in (marketcheck_routes or {}).items()}
    resolved = 0
    stop_reason = None
    cache_hits = 0
    records = {}          # domain -> raw store record (kept current as this run learns)
    mc_cache = {}
    if MC_CACHE_DAYS > 0:
        for dom in mc_by_domain:
            try:
                records[dom] = store.get_inventory(dom)
            except Exception as e:
                mc.store_errors.append(redact_secrets(f"get_inventory: {e}"))
                continue
            view = inventory_view(records[dom], MC_CACHE_DAYS, clock())
            if view is not None:
                mc_cache[dom] = view

    def _remember(dom, cache_out, dom_out, items):
        """Engine: save what this dealer's lookups taught us, straight away, so
        a later stop (budget, monthly cap, a crash) cannot lose it."""
        if MC_CACHE_DAYS <= 0:
            return
        entry = cache_out.get(dom) or {}
        active = set(entry.get("active") or set())
        absent = set(entry.get("absent") or set())
        complete = bool(entry.get("complete"))
        page_vins = {}
        # A pull matched by link (page-ID dealer): every listing's page ID, and its VIN.
        for pid, pvin in (entry.get("page_ids") or {}).items():
            key = vehicle_key(None, pid)
            active.add(key)
            if pvin:
                page_vins[key] = pvin
        active |= state.partial_pulls.pop(dom, set())     # an interrupted pull's pages
        key_of = {u: vehicle_key(v, url_key(u)) for u, v in items}
        linked = "page_ids" in entry                      # this pull was matched by link
        for u, status in dom_out.items():                 # each vehicle's own answer
            key = key_of.get(u)
            if not key:
                continue
            if key.startswith(PAGE_ID_PREFIX) and not linked:
                continue      # a page-ID vehicle answered by VIN matching: not worth keeping
            if status == "Available":
                active.add(key)
                if key.startswith(PAGE_ID_PREFIX):
                    pvin = state.harvested_vins.get(_vin_key(u))
                    if pvin:
                        page_vins[key] = pvin
            elif str(status).startswith("SOLD"):
                absent.add(key)
        active = {k for k in active if k.startswith(PAGE_ID_PREFIX) or is_plausible_vin(k)}
        if not active and not absent and not complete:
            return
        records[dom] = merge_inventory(records.get(dom), active=active, sold=absent - active,
                                       complete=complete, now=clock(), page_vins=page_vins)
        try:
            store.put_inventory(dom, records[dom])
        except Exception as e:
            mc.store_errors.append(redact_secrets(f"put_inventory: {e}"))

    def _spent(n, dom):
        if n <= 0:
            return
        mc.calls_by_domain[dom] = mc.calls_by_domain.get(dom, 0) + n
        try:
            store.record_calls(n, domain=dom, app=app, job_id=job_id)
        except Exception as e:
            mc.store_errors.append(redact_secrets(f"record_calls: {e}"))

    total_calls = 0
    pending = {dom: list(its) for dom, its in mc_by_domain.items()}
    gov = None
    mc_pass = 0
    for mc_pass in range(MC_AUTO_PASSES):
        gov = _MCGovernor(session, MC_BUDGET,
                          month_used=month_base + total_calls,
                          month_cap=MC_MONTH_CAP)
        stop_reason = None
        pass_start_resolved = resolved
        # Cheap reachability probe (1 call): a bad key or exhausted plan halts
        # with a clear reason instead of failing silently. Engine: it is sent
        # just before the first live lookup rather than before the cache is
        # read, so a fully-cached repeat costs ZERO lookups and cached answers
        # are still served when the monthly cap is already reached.
        probed = mc_pass != 0
        try:
            if progress is not None:
                progress(None, None,
                         "Checking remaining vehicles against live market inventory..."
                         if mc_pass == 0 else
                         f"Large dealer: continuing lookups automatically (pass {mc_pass + 1})...")
            # Smallest dealers first: they're the cheapest to finish, so a
            # tight budget fully resolves as many dealers as possible
            # before it runs out (whole dealers beat everyone-half-done).
            for dom, items in sorted(pending.items(), key=lambda kv: len(kv[1])):
                cached = mc_cache.get(dom)
                if cached is not None and cached["age"] <= MC_CACHE_DAYS:
                    # Serve everything the memory knows at zero cost.
                    live_items = []
                    for url, v in items:
                        # Engine: the vehicle's cache key (its VIN, or its page ID
                        # for a dealer whose links carry no VIN).
                        vv = vehicle_key(v, url_key(url))
                        if vv in cached["active"]:
                            vdp_results[url] = "Available"
                            _pvin = cached["vins"].get(vv)
                            if _pvin and is_plausible_vin(_pvin):
                                HARVESTED_VINS[_vin_key(url)] = _pvin   # as a live match would
                        elif cached["complete"] or vv in cached["absent"]:
                            vdp_results[url] = "SOLD (Not in Market Inventory)"
                        else:
                            live_items.append((url, v))
                            continue
                        resolved += 1
                        cache_hits += 1
                    if not live_items:
                        continue
                    items = live_items   # only unknowns go to live lookups
                count_before = gov.count
                year_items = [(url, v, get_year(url)) for url, v in items]
                dom_out = {}
                mc_cache_out = {}
                try:
                    if not probed:
                        probed = True
                        gov.get(MC_PROBE_URL,
                                params={"api_key": mc_key, "source": dom, "rows": "1"},
                                timeout=15)
                    if routes.get(dom) == "vehicles":
                        _mc_resolve_vins(dom, year_items, mc_key, gov,
                                         cache_out=mc_cache_out, out=dom_out)
                    else:
                        resolve_dealer_marketcheck(dom, year_items, mc_key, gov,
                                                   cache_out=mc_cache_out,
                                                   out=dom_out)
                finally:
                    # A governor stop mid-dealer must never discard the
                    # answers already collected for this dealer.
                    for url, status in dom_out.items():
                        vdp_results[url] = status
                        resolved += 1
                    _remember(dom, mc_cache_out, dom_out, items)
                    _spent(gov.count - count_before, dom)
        except _MCStop as stop:
            stop_reason = stop.reason
        total_calls += gov.count
        # Anything still unresolved rolls into the next pass.
        new_pending = {}
        for dom, its in pending.items():
            left = [(url, v) for url, v in its
                    if str(vdp_results.get(url, "ERROR")).startswith("ERROR")]
            if left:
                new_pending[dom] = left
        pending = new_pending
        if not pending:
            break                       # everything resolved
        if stop_reason != "budget":
            break                       # real halt (limit/errors/monthly)
        if resolved == pass_start_resolved:
            break                       # zero progress: never loop-burn
        # Engine: other jobs may have spent since this run started.
        try:
            month_base = max(month_base, int(store.calls_this_month() or 0) - total_calls)
        except Exception:
            pass

    mc.calls_used = total_calls
    mc.resolved = resolved
    mc.leftover = total_unres - resolved
    mc.cache_hits = cache_hits
    mc.passes = mc_pass + 1
    mc.stop_reason = stop_reason
    mc.budget_stop = stop_reason == "budget"
    mc.monthly_stop = stop_reason == "monthly"
    err_detail = getattr(gov, "last_error", None)
    mc.last_error = redact_secrets(err_detail) if err_detail else None
    try:
        mc.calls_this_month_after = int(store.calls_this_month() or 0)
    except Exception:
        mc.calls_this_month_after = None


# ----------------------------------------------------------------------
# Engine: what would MarketCheck cost?
# ----------------------------------------------------------------------
def estimate_marketcheck(blocked, config, store, listing_counts=None, clock=None):
    """
    Calls MarketCheck would take for each blocked store, by both routes.

    blocked          {domain: viewed_vehicle_count} or {domain: [VIN or "id:<page id>", ...]}
                     (ScanSummary.blocked_domains / .blocked_vehicles). With VINs,
                     vehicles already answered in the store's cache are not charged.
    listing_counts   optional {domain: listings the dealer has live}. Unknown for a
                     domain = the pull's cost is unknown; finding out costs one
                     probe call for that domain.

    Routes per store:
      "pull"      the whole inventory, config.page_size listings per call
      "vehicles"  one lookup per viewed vehicle not already cached
    The cheaper known route is chosen ("pull" on a tie: it also answers every
    future report on that dealer for config.cache_days).

    Returns {
      "stores": {domain: {
          "viewed": int, "cached": int, "to_look_up": int, "no_vin": int | None,
          "vehicle_calls": int,
          "listing_count": int | None, "pull_calls": int | None,
          "pull_unknown": bool, "pull_probe_calls": 0 | 1, "pull_over_cap": bool,
          "route": "cached" | "pull" | "vehicles",
          "calls": int | None}},                    # None: needs a pull of unknown size
      "routes": {domain: "pull" | "vehicles"},     # pass to run_scan(marketcheck_routes=)
      "probe_calls": 0 | 1,                         # the run's one reachability call
      "total_calls": int,                           # known costs only
      "unknown_cost_stores": [domain],              # stores whose cost is not in total_calls
      "calls_this_month": int, "monthly_cap": int | None,
      "calls_left_this_month": int | None, "fits_this_month": bool | None,
      "run_budget": int, "fits_run_budget": bool | None}   # None while a cost is unknown
    """
    clock = clock or utcnow
    listing_counts = {str(d).replace('www.', '').lower(): n for d, n in (listing_counts or {}).items()}
    page_size = max(1, int(config.page_size or 1))
    cache_days = int(config.cache_days or 0)
    stores, routes = {}, {}
    for domain, viewed in blocked.items():
        dom = str(domain).replace('www.', '').lower()
        vins = None
        if isinstance(viewed, (int, float)):
            n = int(viewed)
        else:
            vins = [vehicle_key(v) or str(v).strip() for v in viewed]
            n = len(vins)
        view = None
        if cache_days > 0:
            try:
                view = inventory_view(store.get_inventory(dom), cache_days, clock())
            except Exception:
                view = None
        no_vin = None
        if view is not None and view["complete"]:
            cached = n
        elif vins is not None and view is not None:
            cached = sum(1 for v in vins if v in view["active"] or v in view["absent"])
        else:
            cached = 0
        to_look_up = n - cached
        if vins is not None:
            known = (view["active"] | view["absent"]) if view is not None else set()
            unknown = [v for v in vins if v not in known] if not (view and view["complete"]) else []
            no_vin = sum(1 for v in unknown if not is_plausible_vin(v))
            vehicle_calls = len(unknown) - no_vin       # a lookup is never spent on a page ID
        else:
            vehicle_calls = to_look_up
        listing_count = listing_counts.get(dom)
        pull_calls, pull_over_cap = None, False
        if listing_count is not None:
            listing_count = int(listing_count)
            if listing_count > int(config.page_cap or 0):
                pull_over_cap = True                    # sliced pulls: cost not predictable
            else:
                pull_calls = max(1, math.ceil(listing_count / page_size))
        entry = {"viewed": n, "cached": cached, "to_look_up": to_look_up, "no_vin": no_vin,
                 "vehicle_calls": vehicle_calls, "listing_count": listing_count,
                 "pull_calls": pull_calls, "pull_unknown": pull_calls is None,
                 "pull_probe_calls": 1 if listing_count is None else 0,
                 "pull_over_cap": pull_over_cap}
        # Most of the links carry page IDs: only a pull can match those (the
        # engine's own rule for such dealers).
        needs_pull = no_vin is not None and (len(unknown) - no_vin) < max(1, int(len(unknown) * 0.5))
        if to_look_up == 0:
            entry["route"], entry["calls"] = "cached", 0
        elif pull_calls is not None and (pull_calls <= vehicle_calls or needs_pull):
            entry["route"], entry["calls"] = "pull", pull_calls
        elif needs_pull:
            entry["route"], entry["calls"] = "pull", None      # the only route, size not known
        else:
            entry["route"], entry["calls"] = "vehicles", vehicle_calls
        if entry["route"] != "cached":
            routes[dom] = entry["route"]
        stores[dom] = entry
    unknown_cost = sorted(d for d, e in stores.items() if e["calls"] is None)
    live = sum(e["calls"] or 0 for e in stores.values())
    probe = 1 if (live or unknown_cost) else 0
    total = live + probe
    used = int(store.calls_this_month() or 0)
    cap = int(config.monthly_cap or 0) or None
    left = max(0, cap - used) if cap else None
    run_budget = int(config.budget or 0) * config.auto_passes()
    return {"stores": stores, "routes": routes, "probe_calls": probe, "total_calls": total,
            "unknown_cost_stores": unknown_cost,
            "calls_this_month": used, "monthly_cap": cap, "calls_left_this_month": left,
            "fits_this_month": None if unknown_cost else (True if left is None else total <= left),
            "run_budget": run_budget,
            "fits_run_budget": None if unknown_cost else total <= run_budget}


# ----------------------------------------------------------------------
# Engine: how big is each blocked store? (the pull route's cost)
# ----------------------------------------------------------------------
def probe_listing_counts(domains, config, store, session_factory=None, app=None, job_id=None):
    """
    One MarketCheck call per domain (one listing asked for) to learn how many
    listings the store has live, which is what a full pull costs. Every call
    goes through the governor (run budget, monthly cap) and is written to the
    ledger. Returns
      {"counts": {domain: listings}, "calls_used": int,
       "status": "ran" | "no_key" | "ledger_unavailable",
       "stop_reason": None | "budget" | "monthly" | "limit" | "errors",
       "last_error": str | None}
    A domain missing from "counts" was not answered.
    """
    out = {"counts": {}, "calls_used": 0, "status": "ran", "stop_reason": None, "last_error": None}
    key = config.marketcheck_key
    if not key:
        out["status"] = "no_key"
        return out
    try:
        month = int(store.calls_this_month() or 0)
    except Exception as e:
        out["status"] = "ledger_unavailable"
        out["last_error"] = redact_secrets(str(e))
        return out
    session = (session_factory or default_session)()
    gov = _MCGovernor(session, int(config.budget or 0), month_used=month,
                      month_cap=int(config.monthly_cap or 0))
    for dom in sorted({str(d).replace('www.', '').lower() for d in domains}):
        before = gov.count
        try:
            r = gov.get(config.marketcheck_endpoint,
                        params={"api_key": key, "source": dom, "rows": "1", "start": "0"},
                        timeout=15)
            if r is not None and r.status_code == 200:
                data = r.json()
                if "num_found" in data:
                    out["counts"][dom] = int(data.get("num_found") or 0)
        except _MCStop as stop:
            out["stop_reason"] = stop.reason
        except Exception as e:
            out["last_error"] = redact_secrets(f"{type(e).__name__}: {str(e)[:140]}")
        finally:
            spent = gov.count - before
            if spent > 0:
                out["calls_used"] += spent
                try:
                    store.record_calls(spent, domain=dom, app=app, job_id=job_id)
                except Exception as e:
                    out["last_error"] = redact_secrets(f"record_calls: {e}")
        if out["stop_reason"]:
            break
    if gov.last_error and not out["last_error"]:
        out["last_error"] = redact_secrets(gov.last_error)
    return out
