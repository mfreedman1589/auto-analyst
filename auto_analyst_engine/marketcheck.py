"""MarketCheck resolution and the call governor.

MC_ENDPOINT / MC_PAGE_SIZE / MC_PAGE_CAP were module settings read from
st.secrets; here they come from the current EngineConfig (_cfg()).

Moved from app.py unchanged unless a comment says otherwise."""
import datetime
import re
import time
from collections import defaultdict

from .state import current_state, _cfg, HARVESTED_VINS
from .vehicles import is_plausible_vin
from .pages import _vin_key, url_key, normalize_vdp_url

def redact_secrets(text):
    """Strip credentials from any text before it is stored or shown: query
    parameters like api_key=..., and the configured MarketCheck key itself
    (exception messages from requests include the full request URL).
    Engine change: the key comes from the current EngineConfig."""
    t = str(text or '')
    t = re.sub(r'(?i)((?:api[_-]?key|apikey|key|token|secret|password|x-api-key)\s*[=:]\s*)[^&\s\'"<>]+',
               r'\1***', t)
    try:
        k = _cfg().marketcheck_key
        if k and len(str(k)) >= 8:
            t = t.replace(str(k), '***')
    except Exception:
        pass
    return t

# Sold-detection endpoint. CONFIRMED BY MARKETCHECK (Jul 2026):
#  - /v2/dealerships/inventory = "Dealer Inventory Syndication API": $1.00/call
#    on PAID tiers, but NO DATA FEES on the FREE tier (10 listings/page there).
#  - /v2/search/car/active = "Inventory Search API" ($0.002/call): officially
#    meant for zip/lat-long searches; source= filtering works in isolation but
#    is unsupported and flaky mid-run (per-VIN vin= fallback covers it).
# FREE-TIER CONFIG (the $0/month setup): set in settings —
#   MARKETCHECK_ENDPOINT = "https://api.marketcheck.com/v2/dealerships/inventory"
#   MARKETCHECK_PAGE_SIZE = 10, MARKETCHECK_PAGE_CAP = 500,
#   MARKETCHECK_BUDGET = 75, MARKETCHECK_MONTHLY_CAP = 450
# On PAID tiers keep the default below (search endpoint, pennies per run).
_MC_DEFAULT_ENDPOINT = "https://api.marketcheck.com/v2/search/car/active"

class _MCStop(Exception):
    """Raised by the governor to halt the market-lookup phase immediately."""
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason   # "budget" | "limit" | "errors"

class _MCGovernor:
    """
    Gatekeeper for every market lookup. Enforces the per-run budget, paces
    requests under the plan's rate limit, and halts the phase instantly on
    quota/auth refusals or repeated failures — so a run can never hang and can
    never drain the monthly allowance.
    """
    def __init__(self, session, budget, month_used=0, month_cap=0):
        self._s = session
        self.budget = budget
        self.month_used = int(month_used or 0)
        self.month_cap = int(month_cap or 0)
        self.count = 0
        self.stopped = None        # None, or the _MCStop reason
        self.last_error = None     # human-readable detail of the last failure
        self._fail_streak = 0

    def get(self, *a, **k):
        if self.stopped:
            raise _MCStop(self.stopped)
        if self.count >= self.budget:
            self.stopped = "budget"
            raise _MCStop("budget")
        if self.month_cap and (self.month_used + self.count) >= self.month_cap:
            self.stopped = "monthly"
            raise _MCStop("monthly")
        time.sleep(0.22)           # pace safely under 5 requests/second
        self.count += 1
        try:
            r = self._s.get(*a, **k)
        except _MCStop:
            raise
        except Exception as e:
            self.last_error = redact_secrets(f"{type(e).__name__}: {str(e)[:160]}")
            self._fail_streak += 1
            if self._fail_streak >= 3:
                self.stopped = "errors"
                raise _MCStop("errors")
            raise
        if r.status_code in (401, 403, 429):
            # Key rejected / quota exhausted / rate refusal: stop the whole
            # phase now rather than burning calls into a wall.
            self.stopped = "limit"
            raise _MCStop("limit")
        if r.status_code != 200:
            try:
                body = str(r.text)[:200]
            except Exception:
                body = ""
            self.last_error = redact_secrets(f"HTTP {r.status_code}: {body}")
            self._fail_streak += 1
            if self._fail_streak >= 3:
                self.stopped = "errors"
                raise _MCStop("errors")
        else:
            self._fail_streak = 0
        return r

def _mc_request(domain, api_key, session, year=None, year_range=None, car_type=None, price_range=None, rows=50, start=0):
    """One MarketCheck dealer-inventory request. Returns (num_found, listings) or (None, None)."""
    on_search = (_cfg().marketcheck_endpoint == _MC_DEFAULT_ENDPOINT)
    if on_search:
        # The Inventory Search API hard-caps rows at 50 and 422s on more —
        # clamp here so a MARKETCHECK_PAGE_SIZE=200 setting (fine on the old
        # syndication endpoint) can't poison every request.
        try:
            rows = min(int(rows), 50)
        except Exception:
            rows = 50
    params = {"api_key": api_key, "source": domain, "rows": str(rows), "start": str(start)}
    if year:
        params["year"] = str(year)
    if year_range:
        translated = False
        if on_search:
            # The search endpoint has no year_range param; send a comma list
            # of years instead (equivalent filter, universally supported).
            try:
                lo, hi = (int(x) for x in str(year_range).split("-"))
                if 0 <= hi - lo <= 30:
                    params["year"] = ",".join(str(y) for y in range(lo, hi + 1))
                    translated = True
            except Exception:
                pass
        if not translated:
            params["year_range"] = year_range
    if car_type:
        params["car_type"] = car_type
    if price_range:
        params["price_range"] = price_range
    try:
        r = session.get(_cfg().marketcheck_endpoint, params=params, timeout=25)
        if r.status_code != 200:
            return (None, None)
        data = r.json()
        if "num_found" not in data:
            if hasattr(session, "last_error"):
                session.last_error = f"200 OK but unexpected body: {str(data)[:140]}"
            return (None, None)
        return (data.get("num_found", 0), data.get("listings", []))
    except _MCStop:
        raise   # governor halt: must reach the orchestrator, never swallowed
    except Exception as e:
        if hasattr(session, "last_error"):
            session.last_error = redact_secrets(f"response error: {type(e).__name__}: {str(e)[:140]}")
        return (None, None)

def _mc_pull(domain, api_key, session, year=None, year_range=None, car_type=None, price_range=None):
    """
    Pull a slice's VINs (and the dealer VDP URLs on those listings), paging in
    page_size steps. Aborts early (no paging) if the slice is over the
    free-tier cap, so an over-cap slice costs ONE call, not ten.
    Returns (vin_set, complete, num_found, url_set): complete means we got the
    whole slice (so an absent vehicle is genuinely sold). url_set lets us match
    dealers whose VDP links carry page IDs instead of VINs.
    """
    def _harvest(listings, vins, urls):
        """urls is a {normalized_vdp_url: vin} map so a URL match can also
        recover the real VIN for dealers whose links don't carry one."""
        for lst in listings:
            v = str(lst.get("vin", "")).upper().strip()
            if v:
                vins.add(v)
            for key in ("vdp_url", "vdp_url_full", "url"):
                u = lst.get(key)
                if u:
                    n = normalize_vdp_url(u)
                    if n:
                        urls[n] = v if is_plausible_vin(v) else urls.get(n)
                    break

    nf, listings = _mc_request(domain, api_key, session, year=year, year_range=year_range,
                               car_type=car_type, price_range=price_range, rows=_cfg().page_size, start=0)
    if nf is None:
        return (set(), False, None, {})
    vins, urls = set(), {}
    _harvest(listings, vins, urls)
    if nf > _cfg().page_cap:
        return (vins, False, nf, urls)   # over cap -> caller sub-slices
    start = len(listings)
    while start < nf and start < _cfg().page_cap:
        try:
            nf2, more = _mc_request(domain, api_key, session, year=year, year_range=year_range,
                                    car_type=car_type, price_range=price_range, rows=_cfg().page_size, start=start)
        except _MCStop:
            # Engine change: a governor stop mid-pull keeps the listings already
            # paid for (run_scan saves them to the store as active vehicles).
            current_state().partial_pulls.setdefault(domain, set()).update(vins)
            raise
        if nf2 is None or not more:
            break
        _harvest(more, vins, urls)
        start += len(more)
    return (vins, start >= nf, nf, urls)

def _mc_apply_by_url(out, items, url_set, min_match_rate=0.2):
    """
    Resolve vehicles by matching their VDP link against the dealer's live
    listings — for sites whose URLs carry page IDs instead of VINs.
    A match rate below min_match_rate means the two URL formats don't line up
    (MarketCheck may publish a different link style), so we resolve NOTHING
    rather than risk declaring live cars sold. Returns the match rate, or None
    if the attempt was rejected.
    """
    if not url_set or not items:
        return None
    # Match on the page ID rather than the whole path: these sites serve the
    # SAME vehicle under several slugs (.../2025-Honda-Pilot-Macon-<id> and
    # .../2025-Honda-Pilot-Macon-Georgia-<id>), and MarketCheck publishes only
    # one of them. Full-path matching marked the other variant sold.
    id_map = {}
    for n, v in (url_set.items() if isinstance(url_set, dict)
                 else ((x, None) for x in url_set)):
        k = url_key(n)
        if k:
            id_map[k] = v if v else id_map.get(k)
    normed = [(u, url_key(u), normalize_vdp_url(u)) for u, _v in items]
    hits = sum(1 for _u, k, n in normed
               if (k and k in id_map) or (n and n in url_set))
    rate = hits / max(len(normed), 1)
    if rate < min_match_rate:
        return None
    for u, k, n in normed:
        matched = (k and k in id_map) or (n and n in url_set)
        if matched:
            out[u] = "Available"
            # Recover the real VIN from the matched listing (these dealers'
            # links don't contain one).
            real = id_map.get(k) if k in id_map else (
                url_set.get(n) if isinstance(url_set, dict) else None)
            if real and is_plausible_vin(real):
                HARVESTED_VINS[_vin_key(u)] = real
        else:
            out[u] = "SOLD (Not in Market Inventory)"
    return rate

def _mc_apply(out, items, vin_set, complete):
    """Assign Available/Sold to report items from a pulled slice."""
    for url, vin in items:
        if vin.upper().strip() in vin_set:
            out[url] = "Available"
        elif complete:
            out[url] = "SOLD (Not in Market Inventory)"
        # partial slice -> leave the car's original result (no false sold)

def _mc_pull_priced(domain, api_key, session, year, car_type, lo, hi, depth=0, parent_nf=None):
    """
    Pull a car_type slice within a price band [lo, hi]. If that band is STILL over
    the cap, split it at the midpoint and recurse — so any distribution eventually
    fits. Stops splitting if a narrower band doesn't actually shrink the results
    (filter ignored by the data), so calls are never wasted on useless recursion.
    Returns (vin_set, complete).
    """
    vins, complete, nf, _u = _mc_pull(domain, api_key, session, year=year,
                                  car_type=car_type, price_range=f"{lo}-{hi}")
    if nf is None:
        return (set(), False)
    if complete:
        return (vins, True)
    if parent_nf is not None and nf >= parent_nf:
        return (vins, False)   # band didn't narrow anything -> splitting is futile
    if depth >= 4 or (hi - lo) <= 1000:
        return (vins, False)   # can't split further -> partial (never false-sold)
    mid = (lo + hi) // 2
    v1, c1 = _mc_pull_priced(domain, api_key, session, year, car_type, lo, mid, depth + 1, nf)
    v2, c2 = _mc_pull_priced(domain, api_key, session, year, car_type, mid, hi, depth + 1, nf)
    return (vins | v1 | v2, c1 and c2)

# Starting price bands for a car_type slice that's over the cap (tuned for autos;
# any band still too large is split further by _mc_pull_priced).
MC_PRICE_BANDS = [(0, 45000), (45000, 60000), (60000, 80000), (80000, 100000000)]

def _mc_resolve_year(domain, api_key, session, year, yr_items, out):
    """Resolve one model year; if over the cap, split by car_type, then by price."""
    vins, complete, nf, _u = _mc_pull(domain, api_key, session, year=year)
    if nf is None:
        return
    if complete:
        _mc_apply(out, yr_items, vins, True)
        return
    # Over cap -> split by car_type (each piece usually fits under the cap).
    merged = set(vins)
    all_complete = True
    for ct in ("new", "used", "certified"):
        vs, cp, nf2, _u2 = _mc_pull(domain, api_key, session, year=year, car_type=ct)
        if nf2 is None:
            all_complete = False
            continue
        if cp:
            merged |= vs
        else:
            # A single car_type still over the cap (e.g. 694 new units) -> split
            # it by price band, recursing on any band that's itself too large.
            for lo, hi in MC_PRICE_BANDS:
                pvs, pcp = _mc_pull_priced(domain, api_key, session, year, ct, lo, hi,
                                           parent_nf=nf2)
                merged |= pvs
                all_complete = all_complete and pcp
    _mc_apply(out, yr_items, merged, all_complete)

def _mc_band(domain, api_key, session, band_items, out):
    """
    Resolve a group of older report years as ONE year_range band (cheap when the
    years are sparse). If the band is over the cap, fall back to per-year.
    band_items = [(url, vin, year_int)].
    """
    if not band_items:
        return
    years = [y for _, _, y in band_items]
    lo, hi = min(years), max(years)
    vins, complete, nf, _u = _mc_pull(domain, api_key, session, year_range=f"{lo}-{hi}")
    if nf is None:
        return
    if complete:
        _mc_apply(out, [(u, v) for u, v, _ in band_items], vins, True)
        return
    # Band over the cap -> resolve each year on its own.
    per_year = defaultdict(list)
    for u, v, y in band_items:
        per_year[str(y)].append((u, v))
    for yr, its in per_year.items():
        _mc_resolve_year(domain, api_key, session, yr, its, out)

def _mc_vin_batch(chunk, api_key, session, domain=None):
    """
    One vins= batch lookup for [(url, vin)]. Returns ({url: status}, error).
    error is None on success; a string when the filter isn't honored or the
    call fails (caller decides whether to fall back).
    """
    params = {"api_key": api_key, "vins": ",".join(v for _, v in chunk),
              "rows": "50", "start": "0"}
    if domain:
        params["source"] = domain
    r = session.get(_cfg().vehicle_endpoint(), params=params, timeout=25)
    if r.status_code != 200:
        try:
            body = str(r.text)[:160]
        except Exception:
            body = ""
        return ({}, f"vins= batch: HTTP {r.status_code}: {body}")
    data = r.json()
    nf = int(data.get("num_found", 0) or 0)
    listings = data.get("listings", [])
    # Same VIN can be listed by a few sources, but num_found beyond ~20x the
    # batch means the vins filter was ignored (national results). Refuse to
    # interpret that — never risk a false Sold.
    if nf > len(chunk) * 20:
        return ({}, f"vins= filter not honored (num_found={nf} for {len(chunk)} VINs)")
    active = set()
    for lst in listings:
        vv = str(lst.get("vin", "")).upper().strip()
        if vv:
            active.add(vv)
    start = len(listings)
    while start < nf and start < 400:
        r2 = session.get(_cfg().vehicle_endpoint(), params={**params, "start": str(start)}, timeout=25)
        if r2.status_code != 200:
            break
        more = r2.json().get("listings", [])
        if not more:
            break
        for lst in more:
            vv = str(lst.get("vin", "")).upper().strip()
            if vv:
                active.add(vv)
        start += len(more)
    return ({u: ("Available" if v in active else "SOLD (Not in Market Inventory)")
             for u, v in chunk}, None)

def _mc_vin_single(url, vin, api_key, session, domain=None):
    """
    One vin= lookup, scoped to the dealer's domain. The free plan REQUIRES a
    source/dealer scope on this endpoint (a bare vin= is rejected with 400),
    and scoping is sharper anyway: "this VIN at this dealer".
    Returns (status_or_None, error). num_found for a single VIN must be tiny;
    a huge count means the filter is ignored -> error.
    """
    params = {"api_key": api_key, "vin": vin, "rows": "10", "start": "0"}
    if domain:
        params["source"] = domain
    r = session.get(_cfg().vehicle_endpoint(), params=params, timeout=25)
    if r.status_code != 200:
        try:
            body = str(r.text)[:160]
        except Exception:
            body = ""
        return (None, f"vin= single: HTTP {r.status_code}: {body}")
    data = r.json()
    nf = int(data.get("num_found", 0) or 0)
    if nf > 50:
        return (None, f"vin= filter not honored (num_found={nf} for 1 VIN)")
    active = any(str(l.get("vin", "")).upper().strip() == vin
                 for l in data.get("listings", []))
    return ("Available" if active else "SOLD (Not in Market Inventory)", None)

def _mc_resolve_vins(domain, items, api_key, session, cache_out=None, out=None):
    """
    VIN-based resolution for the search endpoint: ask the market about the
    exact VINs in the report instead of pulling the dealer's whole store.
    Adaptive: tries a vins= batch first (~40 VINs per call); if that filter
    isn't honored by this account, falls back to per-VIN vin= lookups (one
    call each). If neither filter works, every failure detail is recorded
    and the dealer is left unresolved — never guessed.
    items = [(url, vin, year)]. Returns {url: status}. Pass a dict as `out`
    to keep partial results if a governor stop interrupts the loop mid-dealer.
    """
    out = {} if out is None else out
    valid = []
    for u, v, _y in items:
        vv = str(v or "").upper().strip()
        if is_plausible_vin(vv):     # never spend a lookup on a page-ID slice
            valid.append((u, vv))
    if not valid:
        return out
    CHUNK = 40
    # vins= is disabled: the 7/20 diagnostic returned num_found=211 for a
    # SINGLE VIN (wrong semantics — likely matching historical listings),
    # while vin= returned exactly 1. Per-VIN is production-proven; the batch
    # machinery is kept below in case MarketCheck fixes the param.
    mode = "single"
    batch_err = None
    for i in range(0, len(valid), CHUNK):
        chunk = valid[i:i + CHUNK]
        if mode in (None, "batch"):
            try:
                res, err = _mc_vin_batch(chunk, api_key, session, domain=domain)
            except _MCStop:
                raise
            except Exception as e:
                res, err = {}, f"vins= batch: {type(e).__name__}"
            if err is None:
                mode = "batch"
                out.update(res)
                continue
            if mode == "batch":
                # Batch worked earlier but failed now: transient — skip chunk.
                if hasattr(session, "last_error"):
                    session.last_error = err
                continue
            batch_err = err   # first chunk failed -> try per-VIN fallback
            mode = "single"
        # Per-VIN mode (fallback)
        for u, v in chunk:
            try:
                status, err = _mc_vin_single(u, v, api_key, session, domain=domain)
            except _MCStop:
                raise
            except Exception as e:
                status, err = None, f"vin= single: {type(e).__name__}"
            if err is not None:
                if hasattr(session, "last_error"):
                    session.last_error = (err if not batch_err
                                          else f"{batch_err} | then {err}")
                if "not honored" in err or "HTTP 4" in err:
                    break   # systemic: stop burning calls on this dealer
                continue
            out[u] = status
            # Remember each answer AS IT ARRIVES, so a budget/kill-switch stop
            # mid-dealer can never throw away knowledge already paid for.
            if cache_out is not None:
                entry = cache_out.setdefault(domain, {"active": set(),
                                                      "absent": set(),
                                                      "complete": False})
                if status == "Available":
                    entry["active"].add(v)
                elif str(status).startswith("SOLD"):
                    entry["absent"].add(v)
    return out

def resolve_dealer_marketcheck(domain, items, api_key, session, cache_out=None, out=None):
    """
    Resolve one locked dealer's unresolved cars against MarketCheck, minimizing
    calls. items = [(url, vin, year)]. Each slice is size-checked as it's pulled
    (aborting after one call if it's over the cap) so we never waste pages:
      • Small dealers (under the cap): the whole store in one pass.
      • Big dealers, tiered by age: newest years individually (dense; split by
        car_type if a single year is over the cap), older years bundled into bands.
    Returns {url: "Available" | "SOLD (Not in Market Inventory)"}.
    """
    out = {} if out is None else out
    # On the search endpoint: store-pull first (the 7/20 diagnostic confirmed
    # source= is honored there — one dealer returned num_found=75, dealer-sized),
    # which resolves a whole dealer in ceil(inventory/50) calls. The VIN path
    # (proven in production 7/20: exact match to baseline) is the fallback for
    # errors, unfiltered-looking responses, and whatever a partial pull left.
    if _cfg().marketcheck_endpoint == _MC_DEFAULT_ENDPOINT:
        vins_s, complete_s, nf_s, urls_s = _mc_pull(domain, api_key, session)
        # Does this report even have VINs to match on? Some dealer platforms
        # publish page IDs instead (e.g. .../2024-Acura-MDX-Macon-0b4e...b630.htm).
        _usable_vins = sum(1 for _u, v, _y in items if is_plausible_vin(v))
        _vinless = _usable_vins < max(1, int(len(items) * 0.5))
        if nf_s is not None and 0 <= nf_s <= 25000:
            if complete_s:
                if _vinless:
                    # No VINs on our side: match on the dealer's own VDP links.
                    rate = _mc_apply_by_url(out, [(u, v) for u, v, _ in items], urls_s)
                    if rate is not None:
                        # Engine change: remember the pull for page-ID dealers too.
                        if cache_out is not None:
                            cache_out[domain] = {"active": set(vins_s), "absent": set(),
                                                 "complete": True, "page_ids": _page_ids(urls_s)}
                        return out
                    if hasattr(session, "last_error"):
                        session.last_error = (
                            f"{domain}: no VINs in the report URLs and the live listing "
                            f"links didn't match either - left unresolved rather than "
                            f"guessing")
                    return out
                if cache_out is not None:
                    cache_out[domain] = {"active": set(vins_s), "absent": set(),
                                         "complete": True}
                _mc_apply(out, [(u, v) for u, v, _ in items], vins_s, True)
                return out
            # Partial pull (over the page cap): found VINs are safely
            # Available; resolve the remainder per-VIN.
            _mc_apply(out, [(u, v) for u, v, _ in items], vins_s, False)
            if cache_out is not None and vins_s:
                cache_out[domain] = {"active": set(vins_s), "absent": set(),
                                     "complete": False}
            remaining = [(u, v, y) for u, v, y in items if u not in out]
            _mc_resolve_vins(domain, remaining, api_key, session,
                             cache_out=cache_out, out=out)
            return out
        if nf_s is not None and nf_s > 25000 and hasattr(session, "last_error"):
            session.last_error = (f"source filter returned num_found={nf_s} for "
                                  f"{domain} — falling back to VIN lookups")
        _mc_resolve_vins(domain, items, api_key, session,
                         cache_out=cache_out, out=out)
        return out
    # Try the whole store; if it's over the cap this aborts after one call.
    vins, complete, nf, urls_s = _mc_pull(domain, api_key, session)
    if nf is None:
        return out
    if nf > 25000:
        # No dealership has 25k cars: the source filter isn't filtering.
        # Stop this dealer at ONE call instead of sub-slicing into a storm.
        if hasattr(session, "last_error"):
            session.last_error = (f"source filter not honored for {domain} "
                                  f"(num_found={nf}) — dealer left unresolved")
        return out
    if complete:
        _usable = sum(1 for _u, v, _y in items if is_plausible_vin(v))
        if _usable < max(1, int(len(items) * 0.5)):
            rate = _mc_apply_by_url(out, [(u, v) for u, v, _ in items], urls_s)
            if rate is None and hasattr(session, "last_error"):
                session.last_error = (f"{domain}: no VINs in the report URLs and the live "
                                      f"listing links didn't match either - left unresolved")
            # Engine change: remember the pull for page-ID dealers too.
            if rate is not None and cache_out is not None:
                cache_out[domain] = {"active": set(vins), "absent": set(),
                                     "complete": True, "page_ids": _page_ids(urls_s)}
            return out
        if cache_out is not None:
            cache_out[domain] = {"active": set(vins), "absent": set(),
                                 "complete": True}
        _mc_apply(out, [(u, v) for u, v, _ in items], vins, True)
        return out

    # Big dealer: tier by vehicle age.
    try:
        current_year = datetime.datetime.now().year
    except Exception:
        current_year = max((int(y) for _, _, y in items if str(y).isdigit()), default=2025)
    recent_cut = current_year - 2   # newest 3 model years -> individual
    mid_cut = current_year - 9       # 4-9 years old -> mid band; older -> old band

    recent = defaultdict(list)   # "year" -> [(url, vin)]
    mid_items = []               # [(url, vin, year_int)]
    old_items = []
    for url, vin, year in items:
        if not (year and str(year).isdigit()):
            continue   # no reliable year on a >cap dealer -> leave unresolved (rare)
        y = int(year)
        if y >= recent_cut:
            recent[str(y)].append((url, vin))
        elif y >= mid_cut:
            mid_items.append((url, vin, y))
        else:
            old_items.append((url, vin, y))

    for year, yr_items in recent.items():
        _mc_resolve_year(domain, api_key, session, year, yr_items, out)
    _mc_band(domain, api_key, session, mid_items, out)
    _mc_band(domain, api_key, session, old_items, out)
    return out


def _page_ids(urls):
    """Engine: {page id: VIN or None} for a pull's listings, keyed the way
    _mc_apply_by_url matches them (url_key of the listing's link)."""
    out = {}
    for n, v in (urls or {}).items():
        k = url_key(n)
        if k:
            out[k] = v if v else out.get(k)
    return out
