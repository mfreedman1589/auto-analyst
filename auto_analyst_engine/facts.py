"""The facts JSON (schema v2) and the high-engagement figures it reports.

Moved from app.py unchanged unless a comment says otherwise."""
import datetime
import re

import pandas as pd
import pytz

from .vehicles import split_make_model, UNPRICED_TIER, fallback_priced
from .dealers import _dealer_domain, is_group_site_url, single_make_sites
from .pages import traffic_category

# The full report stays the primary view; vehicles that drew T+ campaign visits
# are layered on top as a conservative, complementary subset. Honesty guards:
#  - a look-to-book comparison is only drawn when both sides have enough viewed
#    vehicles, and only exported when the lift is real and holds like-for-like
#    (a lift that comes purely from the new/used mix is not shown to clients)
#  - exports skip the subset entirely when too few vehicles clear the bar
HE_MIN_GROUP_VIEWED = 20     # viewed vehicles needed on EACH side of a comparison
HE_MIN_LIFT_PTS = 5.0        # look-to-book points the T+ group must lead by (all vehicles)
HE_MIN_SOLD_FOR_EXPORT = 3   # fewer high-engagement sales than this -> exports skip it

def priced_tier_counts(frame):
    """Engine change: a frame's vehicles by price tier, unpriced vehicles
    (no reference price) left out. Every tier chart and table reads this."""
    tiers = frame['Price Tier']
    return tiers[tiers.astype(str) != UNPRICED_TIER].value_counts()


HYBRID_NOTE = "Model tables count hybrid and plug-in versions with the base model."


def has_hybrid_versions(frame):
    """True when any of the frame's vehicle names is a hybrid or plug-in
    version, so the model tables' roll-up note applies."""
    if frame is None or len(frame) == 0 or 'Vehicle Name' not in frame.columns:
        return False
    return bool(frame['Vehicle Name'].astype(str).str.contains(
        r'\b(?:hybrid|plug[ -]?in|phev)\b', case=False, regex=True).any())


def high_engagement_stats(vdp_all, threshold):
    """
    Figures for the high-engagement subset of ALL viewed vehicles (vdp_all must
    be unfiltered). Returns None when there is no subset to describe.
    """
    try:
        t = int(threshold or 0)
    except Exception:
        return None
    if t < 2 or vdp_all is None or vdp_all.empty:
        return None
    vis = pd.to_numeric(vdp_all['Attributed Unique Visitors'], errors='coerce').fillna(0)
    sold = vdp_all['Is Sold'].astype(bool)
    hi = vis >= t
    val = pd.to_numeric(vdp_all['Est. Value'], errors='coerce').fillna(0)
    total_v, total_s = int(len(vdp_all)), int(sold.sum())
    hv, hs = int(hi.sum()), int((hi & sold).sum())
    lv, ls = total_v - hv, total_s - hs
    pct = lambda s, v: round(s / v * 100, 1) if v else None
    he = {
        'threshold': t,
        'total_viewed': total_v, 'total_sold': total_s,
        'viewed': hv, 'sold': hs, 'ltb': pct(hs, hv),
        'lo_viewed': lv, 'lo_sold': ls, 'lo_ltb': pct(ls, lv),
        'value_sold': float(val[hi & sold].sum()),
        'value_viewed': float(val[hi].sum()),
        'sold_share_pct': pct(hs, total_s),
    }
    he['lift_pts'] = (round(he['ltb'] - he['lo_ltb'], 1)
                      if he['ltb'] is not None and he['lo_ltb'] is not None else None)
    he_sold_rows = vdp_all[hi & sold]
    _hv_sold = vis[hi & sold]
    he['avg_visits_sold'] = round(float(_hv_sold.mean()), 1) if len(_hv_sold) else None
    he['sold_type_counts'] = {str(k): int(v) for k, v in he_sold_rows['Type'].value_counts().items()}
    _all_sold_rows = vdp_all[sold]
    he['all_type_counts'] = {str(k): int(v) for k, v in _all_sold_rows['Type'].value_counts().items()}
    he['all_tier_counts'] = {str(k): int(v) for k, v in priced_tier_counts(_all_sold_rows).items()}
    he['sold_tier_counts'] = {str(k): int(v) for k, v in priced_tier_counts(he_sold_rows).items()}

    # Comparison clusters: all vehicles, then like-for-like by condition.
    groups = []
    for label, mask in (("All viewed vehicles", pd.Series(True, index=vdp_all.index)),
                        ("New vehicles only", vdp_all['Type'] == 'New'),
                        ("Used vehicles only", vdp_all['Type'] == 'Used')):
        g_hv, g_hs = int((mask & hi).sum()), int((mask & hi & sold).sum())
        g_lv, g_ls = int((mask & ~hi).sum()), int((mask & ~hi & sold).sum())
        if g_hv < HE_MIN_GROUP_VIEWED or g_lv < HE_MIN_GROUP_VIEWED:
            continue
        if label != "All viewed vehicles" and g_hv == hv and g_lv == lv:
            continue                          # single-condition store: same as "All"
        groups.append({'label': label, 'hi_viewed': g_hv, 'hi_sold': g_hs, 'hi_ltb': pct(g_hs, g_hv),
                       'lo_viewed': g_lv, 'lo_sold': g_ls, 'lo_ltb': pct(g_ls, g_lv),
                       'lift_pts': round(pct(g_hs, g_hv) - pct(g_ls, g_lv), 1)})
    he['groups'] = groups
    # The all-vehicles comparison regardless of sample size (dashboard only).
    he['all_group'] = ({'label': "All viewed vehicles", 'hi_viewed': hv, 'hi_sold': hs,
                        'hi_ltb': he['ltb'], 'lo_viewed': lv, 'lo_sold': ls,
                        'lo_ltb': he['lo_ltb'], 'lift_pts': he['lift_pts']}
                       if hv and lv else None)
    all_g = next((g for g in groups if g['label'] == "All viewed vehicles"), None)
    he['comparison_ok'] = bool(
        all_g and all_g['lift_pts'] >= HE_MIN_LIFT_PTS
        and all(g['lift_pts'] > 0 for g in groups))
    he['export_ok'] = hs >= HE_MIN_SOLD_FOR_EXPORT
    return he

# Working benchmark: on average a vehicle draws at least this many qualified
# (attributed) VDP visitors before it sells. Used to flag the sold vehicles
# where campaign influence is most likely.
INFLUENCE_BENCHMARK_VISITS = 30
# High-influence bar: half the typical visits-to-sell. A sold vehicle with at
# least this many campaign visits had our campaign supply at least half of its
# typical demand — the sales we most likely influenced. Tune here only.
INFLUENCE_THRESHOLD_VISITS = INFLUENCE_BENCHMARK_VISITS // 2

FACTS_SCHEMA_VERSION = 2
APP_BUILD = "2026.12.23"   # bump on release; surfaced in the facts export

def _num(v):
    """Plain JSON number, or None. Never returns 0 for missing input."""
    try:
        if v is None:
            return None
        f = float(v)
        if f != f:      # NaN
            return None
        return int(f) if float(f).is_integer() else round(f, 2)
    except Exception:
        return None

def _slug(text):
    return re.sub(r'[^A-Za-z0-9]+', '-', str(text or "report")).strip('-').lower() or "report"

def _he_facts(scope_vdp, threshold):
    """high_engagement block: the T+ campaign-visit subset of the viewed
    vehicles, with the below-threshold group for comparison. Counts of 0 are
    measured findings and are emitted; rates with no denominator are omitted."""
    he = high_engagement_stats(scope_vdp, threshold)
    if not he:
        return None
    blk = {
        'threshold_visits': he['threshold'],
        'viewed': he['viewed'],
        'sold': he['sold'],
        'look_to_book_pct': he['ltb'],
        'est_value_sold': _num(he['value_sold']) if he['sold'] else None,
        'est_value_viewed': _num(he['value_viewed']) if he['viewed'] else None,
        'share_of_sold_pct': he['sold_share_pct'],
        'avg_visits_per_sale': he.get('avg_visits_sold'),
        'below_threshold': {k: v for k, v in {
            'viewed': he['lo_viewed'], 'sold': he['lo_sold'],
            'look_to_book_pct': he['lo_ltb']}.items() if v is not None},
        'lift_pts': he['lift_pts'],
        # True only when the comparison is big enough on both sides, the T+
        # group leads by HE_MIN_LIFT_PTS, and it holds within New and Used.
        'comparison_holds': he['comparison_ok'],
        'min_group_viewed': HE_MIN_GROUP_VIEWED,
    }
    vis = pd.to_numeric(scope_vdp['Attributed Unique Visitors'], errors='coerce').fillna(0)
    sold = scope_vdp['Is Sold'].astype(bool)
    hi = vis >= he['threshold']
    conds = []
    for cond in ('New', 'Used'):
        m = scope_vdp['Type'] == cond
        hv, hs = int((m & hi).sum()), int((m & hi & sold).sum())
        lv, ls = int((m & ~hi).sum()), int((m & ~hi & sold).sum())
        if not (hv or lv):
            continue
        row = {'condition': cond.upper(), 'viewed': hv, 'sold': hs,
               'look_to_book_pct': round(hs / hv * 100, 1) if hv else None,
               'below_viewed': lv, 'below_sold': ls,
               'below_look_to_book_pct': round(ls / lv * 100, 1) if lv else None}
        conds.append({k: v for k, v in row.items() if v is not None})
    blk['by_condition'] = conds or None
    tiers = he.get('sold_tier_counts') or {}
    blk['sold_by_price_tier'] = [
        {'tier': _slug(k).upper().replace('-', '_'), 'label': k, 'count': v}
        for k, v in tiers.items()] or None
    return {k: v for k, v in blk.items() if v is not None}

def _facts_block(scope_df, scope_vdp, scope_sold, scope_missed, he_threshold=None):
    """
    The metrics block for one scope (a single site, or the whole group).
    Every figure here is computed from the same frames that feed the deck.
    Missing data is None or an omitted key — never 0.
    """
    block = {}
    shopped = len(scope_vdp)
    sold_n = len(scope_sold)
    block['vehicles_shopped'] = shopped if shopped else None
    block['vehicles_sold'] = sold_n if sold_n else None
    block['look_to_book_pct'] = round(sold_n / shopped * 100, 1) if shopped else None

    for label, cond in (('new', 'New'), ('used', 'Used')):
        pool = scope_vdp[scope_vdp['Type'] == cond]
        hit = scope_sold[scope_sold['Type'] == cond]
        block[f'look_to_book_pct_{label}'] = (round(len(hit) / len(pool) * 100, 1)
                                              if len(pool) else None)
        block[f'vehicles_sold_{label}'] = len(hit) if len(hit) else None

    # New vs Used sell-through gap, for the report builder to state in prose.
    # Signed percentage POINTS (used minus new); only when both sides exist.
    _n, _u = block.get('look_to_book_pct_new'), block.get('look_to_book_pct_used')
    if _n is not None and _u is not None:
        block['look_to_book_gap_pts'] = round(_u - _n, 1)
        block['faster_condition'] = ('USED' if _u - _n >= 1.0 else
                                     'NEW' if _n - _u >= 1.0 else 'EVEN')
        # Same value, clearer name: look-to-book is a sell-through share, not a
        # time measure. faster_condition is kept for older readers.
        block['higher_sell_through_condition'] = block['faster_condition']
    # Engine change: vehicles whose model and make have no reference price are
    # valued from the flat fallback. Counted here for the rep; the dollar
    # figures below include them, as they always have.
    _fallback = int(fallback_priced(scope_vdp).sum()) if shopped else 0
    block['fallback_priced_vehicles'] = _fallback or None
    block['est_revenue_sold'] = _num(scope_sold['Est. Value'].sum()) if sold_n else None
    block['est_pipeline_value'] = _num(scope_vdp['Est. Value'].sum()) if shopped else None
    # v2: the part of the shopped value still listed for sale. Unconfirmed
    # vehicles are excluded — we don't know they're still on the lot.
    _still_listed = scope_vdp[scope_vdp['Sold_Status'].astype(str) == 'Available']
    block['est_unsold_value'] = (_num(_still_listed['Est. Value'].sum())
                                 if len(_still_listed) else None)
    block['avg_sold_price_est'] = _num(scope_sold['Est. Value'].mean()) if sold_n else None
    # days_on_lot / body_style are not computed by this app -> intentionally absent

    visits = _num(scope_df['Attributed Unique Visitors'].sum())
    block['visits_total'] = visits if visits else None

    if sold_n:
        makes = {}
        models = {}
        for _, r in scope_sold.iterrows():
            mk, md, raw = split_make_model(r.get('Vehicle Name'))
            if mk:
                makes[mk] = makes.get(mk, 0) + 1
            if mk and md:
                key = (mk, md)
                ent = models.setdefault(key, {'count': 0, 'raw': raw})
                ent['count'] += 1
        block['sold_by_make'] = [{'make': k, 'count': v}
                                 for k, v in sorted(makes.items(), key=lambda kv: -kv[1])] or None
        rows = []
        for (mk, md), ent in sorted(models.items(), key=lambda kv: -kv[1]['count']):
            row = {'make': mk, 'model': md, 'label': f"{mk} {md}", 'count': ent['count']}
            if ent['raw'] and ent['raw'].upper() != f"{mk} {md}":
                row['raw_name'] = ent['raw']
            rows.append(row)
        block['sold_by_make_model'] = rows or None
        block['top_sellers'] = rows[:5] or None

        tiers = priced_tier_counts(scope_sold)
        block['sold_by_price_tier'] = [
            {'tier': _slug(k).upper().replace('-', '_'), 'label': str(k), 'count': int(v)}
            for k, v in tiers.items()] or None
    else:
        block['sold_by_make'] = None
        block['sold_by_make_model'] = None
        block['top_sellers'] = None
        block['sold_by_price_tier'] = None

    # ---- v2: what the audience SHOPPED (not just what sold) ----
    if shopped:
        tiers_all = priced_tier_counts(scope_vdp.assign(
            **{'Price Tier': scope_vdp['Price Tier'].fillna('Unknown').astype(str)}))
        block['shopped_by_price_tier'] = [
            {'tier': _slug(k).upper().replace('-', '_'), 'label': str(k), 'count': int(v)}
            for k, v in tiers_all.items()] or None
        shop_models = {}
        for _, r in scope_vdp.iterrows():
            mk, md, raw = split_make_model(r.get('Vehicle Name'))
            if mk and md:
                ent = shop_models.setdefault((mk, md), {'count': 0, 'raw': raw})
                ent['count'] += 1
        rows_s = []
        for (mk, md), ent in sorted(shop_models.items(), key=lambda kv: -kv[1]['count']):
            row = {'make': mk, 'model': md, 'label': f"{mk} {md}", 'count': ent['count']}
            if ent['raw'] and ent['raw'].upper() != f"{mk} {md}":
                row['raw_name'] = ent['raw']
            rows_s.append(row)
        block['shopped_by_make_model'] = rows_s or None

    # ---- v2: look-to-book by attributed-visit band (JSON only, no display) ----
    # Tests over time whether more campaign visits go with faster selling. Same
    # definition as the headline LTB: sold / all viewed vehicles in the band.
    # Empty bands are omitted, never reported as 0.
    if shopped:
        _vis = pd.to_numeric(scope_vdp['Attributed Unique Visitors'], errors='coerce')
        _is_sold = scope_vdp['Is Sold'].astype(bool)
        _bands = []
        for _label, _lo, _hi in (("1", 1, 1), ("2-4", 2, 4), ("5-9", 5, 9), ("10+", 10, None)):
            _m = (_vis >= _lo) & ((_vis <= _hi) if _hi is not None else True)
            _n = int(_m.sum())
            if not _n:
                continue
            _s = int((_m & _is_sold).sum())
            _row = {'band': _label, 'min_visits': _lo, 'viewed': _n, 'sold': _s,
                    'look_to_book_pct': round(_s / _n * 100, 1)}
            if _hi is not None:
                _row['max_visits'] = _hi
            _bands.append(_row)
        block['look_to_book_by_visit_band'] = _bands or None

    # ---- v2: influence evidence on the sold units ----
    if sold_n:
        sv = pd.to_numeric(scope_sold['Attributed Unique Visitors'], errors='coerce').dropna()
        # A measured count: 0 here means "no sold vehicle reached the benchmark",
        # which is a real finding, so it's emitted rather than omitted.
        block['sold_above_benchmark'] = int((sv >= INFLUENCE_BENCHMARK_VISITS).sum())
        # High-influence: at least half the typical visits-to-sell came from us.
        block['sold_high_influence'] = int((sv >= INFLUENCE_THRESHOLD_VISITS).sum())
        if len(sv):
            block['sold_visits_distribution'] = {
                'min': _num(sv.min()), 'median': _num(sv.median()), 'max': _num(sv.max())}
        top = scope_sold.assign(_v=pd.to_numeric(scope_sold['Attributed Unique Visitors'],
                                                 errors='coerce')).sort_values('_v', ascending=False).head(10)
        units = []
        for _, r in top.iterrows():
            mk, md, raw = split_make_model(r.get('Vehicle Name'))
            u = {'make': mk, 'model': md,
                 'label': f"{mk} {md}" if mk and md else (raw or None),
                 'attributed_visits': _num(r.get('Attributed Unique Visitors')),
                 'est_value': _num(r.get('Est. Value'))}
            vin = str(r.get('VIN') or '').strip()
            if vin and vin.upper() not in ('N/A', 'NAN'):
                u['vin'] = vin
            units.append({k: v for k, v in u.items() if v is not None})
        block['top_sold_units'] = units or None

    # Status of the shopped vehicles only — NOT the dealer's full inventory.
    statuses = scope_vdp['Sold_Status'].astype(str)
    avail = int((statuses == 'Available').sum())
    unver = int(statuses.str.startswith('ERROR').sum())
    block['shopped_vehicle_status'] = {
        'available': avail or None,
        'sold': sold_n or None,
        'unverified': unver or None,
    } if shopped else None

    traffic = (scope_df.groupby(traffic_category(scope_df))['Attributed Unique Visitors'].sum()
               .sort_values(ascending=False))
    block['traffic_mix'] = [
        {'category': _slug(k).upper().replace('-', '_'), 'label': str(k), 'visits': int(v)}
        for k, v in traffic.items() if int(v) > 0] or None

    if scope_missed is not None and not scope_missed.empty:
        veh = []
        for _, r in scope_missed.iterrows():
            mk, md, raw = split_make_model(r.get('Vehicle Name'))
            av = _num(r.get('Attributed Unique Visitors'))
            item = {'make': mk, 'model': md,
                    'label': f"{mk} {md}" if mk and md else (raw or None),
                    'visits': av,               # v1 name, kept for v1 readers
                    'attributed_visits': av,
                    'est_value': _num(r.get('Est. Value'))}
            vin = str(r.get('VIN') or '').strip()
            if vin and vin.upper() not in ('N/A', 'NAN'):
                item['vin'] = vin
            veh.append({k: v for k, v in item.items() if v is not None})
        block['missed_opportunities'] = {'count': len(veh), 'vehicles': veh}
    else:
        block['missed_opportunities'] = None

    if he_threshold and shopped:
        block['high_engagement'] = _he_facts(scope_vdp, he_threshold)

    return {k: v for k, v in block.items() if v is not None}

def _site_data_status(site_rows):
    """data_status for one site:
      'ok'            - vehicle pages were viewed and checked
      'no_vehicle_data' - campaign traffic reached the site, but only non-vehicle
                        pages (homepage, service, staff...), so there is no
                        inventory to report; traffic_mix/visits_total still apply
      'no_data'       - no campaign traffic rows at all"""
    if site_rows is None or site_rows.empty:
        return {'data_status': 'no_data',
                'data_note': 'No campaign traffic to this site in the uploaded report.'}
    n_vdp = int(site_rows['Category'].astype(str).str.contains('VDP', na=False).sum())
    if n_vdp == 0:
        visits = int(pd.to_numeric(site_rows['Attributed Unique Visitors'], errors='coerce').fillna(0).sum())
        cats = ', '.join(sorted(set(site_rows['Category'].astype(str).str.lower())))
        return {'data_status': 'no_vehicle_data',
                'data_note': f"{visits} campaign visits, all to non-vehicle pages ({cats}); "
                             f"no vehicle detail pages were viewed, so there is no inventory to report."}
    return {'data_status': 'ok'}

def build_facts_json(df, vdp_df, sold_df, missed_df, metrics, report_id,
                     dealer_group=None, report_ctx=None, report_month=None,
                     store_vdp_df=None, store_sold_df=None, group_name=None):
    """
    Machine-readable facts export: the same figures the deck presents, as data.
    Built from the frames that feed the charts and tables, so the file cannot
    disagree with the deck. Numbers and labels only — no narrative.

    Engine change: `store_vdp_df` / `store_sold_df` are the store frames the
    deck's store rows are built from (counting.store_frame, filtered the same
    way); when given, each site's block is built from them, so a store's
    figures here are the deck's. `group_name` is the name a rep entered.
    """
    report_ctx = report_ctx or {}
    try:
        scan_dt = datetime.datetime.now(pytz.timezone("US/Eastern"))
    except Exception:
        scan_dt = datetime.datetime.now()

    # analysis_period is REQUIRED: the report builder aligns this file against
    # the website attribution and Polk periods, and a facts file without it
    # cannot be safely combined. No report month -> no facts file.
    rm = report_month     # engine change: always passed in, never read from session state
    if not rm:
        return None
    y, mo = int(rm[0]), int(rm[1])
    start = datetime.date(y, mo, 1)
    nxt = datetime.date(y + (mo == 12), (mo % 12) + 1, 1)
    period = {
        'start': start.isoformat(),
        'end': (nxt - datetime.timedelta(days=1)).isoformat(),
        'source': 'rep_entered_report_month',
    }

    rooftops = single_make_sites(df)
    sites = []
    for dealer in sorted(df['Dealer'].dropna().unique()):
        d_rows = df[df['Dealer'] == dealer]
        # The dealer's own site = its most common domain (a car re-credited to
        # this store from the group site must not make the group's domain look
        # like the store's).
        domain = None
        try:
            _doms = d_rows['Page Url'].map(_dealer_domain)
            _doms = _doms[_doms.astype(bool)]
            if not _doms.empty:
                domain = _doms.value_counts().index[0]
        except Exception:
            domain = None
        d_sold = sold_df[sold_df['Dealer'] == dealer] if not sold_df.empty else sold_df
        brands = []
        if not d_sold.empty:
            seen = {}
            for _, r in d_sold.iterrows():
                mk, _md, _raw = split_make_model(r.get('Vehicle Name'))
                if mk:
                    seen[mk] = seen.get(mk, 0) + 1
            brands = [m for m, _c in sorted(seen.items(), key=lambda kv: -kv[1])]
        site = {'site_id': _slug(dealer), 'dealer_name': str(dealer)}
        site.update(_site_data_status(d_rows))
        if domain:
            site['domain'] = domain
            site['url'] = f"https://www.{domain}/"
            site['is_group_site'] = bool(is_group_site_url(
                f"https://{domain}/", df['Dealer'].nunique() > 1, rooftops))
        if brands:
            # Derived from the makes actually sold in this report, not a
            # franchise list the app holds.
            site['brands_observed'] = brands
        sites.append(site)

    is_group = df['Dealer'].nunique() > 1
    meta = {
        'generated_at': scan_dt.isoformat(),
        'app_build': APP_BUILD,
        'report_id': str(report_id),
        'is_group': bool(is_group),
        'site_count': int(df['Dealer'].nunique()),
        'inventory_scanned_at': scan_dt.date().isoformat(),
        'analysis_period': period,
        'vdp_visit_threshold': _num(metrics.get('min_visitors')),
        # 'highlight': full report, T+ visit vehicles reported as a subset
        #              (high_engagement blocks); 'filter': every figure is
        #              already limited to vdp_visit_threshold+ vehicles.
        'vdp_filter_mode': metrics.get('vdp_mode') or 'filter',
        'high_engagement_threshold_visits': (_num(metrics.get('he_threshold'))
                                             if metrics.get('vdp_mode') == 'highlight' else None),
        'influence_benchmark_visits': INFLUENCE_BENCHMARK_VISITS,
        'influence_threshold_visits': INFLUENCE_THRESHOLD_VISITS,
    }
    if is_group:
        # Engine change: the name a rep entered, else the name of the one real
        # group site. Never a name guessed from the stores (it was the report
        # name, which could be a store's).
        _group_sites = [s['dealer_name'] for s in sites if s.get('is_group_site')]
        meta['group_name'] = (str(group_name).strip() if group_name and str(group_name).strip()
                              else _group_sites[0] if len(_group_sites) == 1 else None)
    # lookback_days was removed: it is only inventory_scanned_at minus
    # analysis_period.end, both already in meta.
    meta = {k: v for k, v in meta.items() if v is not None}

    _het = metrics.get('he_threshold') if metrics.get('vdp_mode') == 'highlight' else None
    totals = _facts_block(df, vdp_df, sold_df, missed_df, he_threshold=_het)
    uv = report_ctx.get('unique_visitors')
    if uv:
        totals['unique_visitors'] = int(uv)
        if report_ctx.get('avg_pages'):
            totals['avg_pages_per_visitor'] = float(report_ctx['avg_pages'])

    facts = {
        'schema_version': FACTS_SCHEMA_VERSION,
        'meta': meta,
        'sites': sites,
        'totals': totals,
    }

    if is_group:
        by_site = {}
        for dealer in sorted(df['Dealer'].dropna().unique()):
            s_df = df[df['Dealer'] == dealer]
            s_vdp = vdp_df[vdp_df['Dealer'] == dealer]
            s_sold = sold_df[sold_df['Dealer'] == dealer] if not sold_df.empty else sold_df
            if store_vdp_df is not None:
                s_vdp = store_vdp_df[store_vdp_df['Dealer'] == dealer]
                _ss = store_sold_df if store_sold_df is not None \
                    else store_vdp_df[store_vdp_df['Is Sold'].astype(bool)]
                s_sold = _ss[_ss['Dealer'] == dealer]
            s_missed = (missed_df[missed_df['Dealer'] == dealer]
                        if missed_df is not None and not missed_df.empty else None)
            blk = _facts_block(s_df, s_vdp, s_sold, s_missed, he_threshold=_het)
            # Every site gets an entry: a site with no vehicle pages is marked,
            # never left as a near-empty block the reader has to interpret.
            blk.update(_site_data_status(s_df))
            by_site[_slug(dealer)] = blk
        if by_site:
            facts['by_site'] = by_site

    return facts

def facts_filename(report_id, facts):
    period = (facts.get('meta') or {}).get('analysis_period') or {}
    start = period.get('start') or (facts.get('meta') or {}).get('inventory_scanned_at')
    end = period.get('end') or (facts.get('meta') or {}).get('inventory_scanned_at')
    return f"{_slug(report_id)}_{start}_{end}_facts.json"
