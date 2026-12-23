"""Page URLs: categorizing, page IDs, de-duplication, link repair.

Moved from app.py unchanged unless a comment says otherwise."""
import re
from urllib.parse import urlparse

import pandas as pd

from .vehicles import decode_vehicle_text, extract_vin, get_year
from .dealers import _dealer_domain, _domain_is_group_site, single_make_sites

# Ad servers / click trackers that occasionally appear in the export. Their rows
# are not dealer pages and must not count as an extra "dealer" (which would turn
# a single-store report into a group report).
AD_TRACKER_DOMAINS = (
    'simpli.fi', 'doubleclick.net', 'googleadservices.com', 'googlesyndication.com',
    'adsrvr.org', 'facebook.com', 'fb.com', 'google.com', 'bing.com', 'linktr.ee',
)

def is_ad_tracker_url(url):
    dom = urlparse(str(url)).netloc.lower()
    return any(dom == d or dom.endswith('.' + d) for d in AD_TRACKER_DOMAINS)

RESEARCH_PAGE_PATTERNS = (
    '/blog', '/blogs/', '/news/', '/article', '/research/', '-vs-', '-versus-',
    'comparison', 'trim-level', 'trim-guide', 'buyers-guide', 'buying-guide',
    '-review', '/reviews/', 'model-research', 'showroom/', '/research', '-research',
)

def is_model_landing_page(url):
    """Model brochure / SEO pages like '/2025-ford-f-150-baltimore-md.html' or
    '/shop/new/2025/ford/f-150': a year and a model but no specific vehicle -
    no VIN and no listing ID. Not inventory, so never a viewed vehicle."""
    u = str(url).lower().split('?')[0].split('#')[0]
    if extract_vin(u) != 'N/A':
        return False
    path = urlparse(u).path
    toks = re.split(r'[/\-._+]', path)
    if any(len(t) >= 8 and sum(c.isdigit() for c in t) >= 3 for t in toks):
        return False                       # carries a listing/page ID
    return bool(re.search(r'/(19|20)\d{2}-[a-z][a-z0-9-]*(\.html?)?/?$', path) or
                re.search(r'/shop/(new/|used/)?(19|20)\d{2}/[a-z-]+/[a-z0-9-]+/?$', path))

def model_landing_mask(df, max_share=0.5):
    """
    Rows that are model brochure pages, per site, with a safety valve: if the
    rule would flag more than max_share of a site's vehicle pages, that site's
    vehicle URLs simply don't carry IDs (an unusual platform), so the rule is
    switched off for that site rather than wiping out its inventory.
    """
    if df is None or df.empty or 'Page Url' not in df.columns:
        return pd.Series(False, index=getattr(df, 'index', None))
    cat = df['Category'].astype(str) if 'Category' in df.columns else pd.Series('', index=df.index)
    cand = cat.str.contains('VDP', na=False)
    landing = df['Page Url'].map(is_model_landing_page) & cand
    if not landing.any():
        return landing
    dom = df['Page Url'].map(_dealer_domain)
    share = landing.groupby(dom).sum() / cand.groupby(dom).sum().clip(lower=1)
    ok_doms = set(share[share <= max_share].index)
    return landing & dom.isin(ok_doms)

def is_research_page(url):
    """Blog posts, comparisons and model guides carry a year in the URL but are
    not vehicles - they must never be scanned as VDPs (a deleted post would read
    as a 'sale')."""
    if extract_vin(url) != 'N/A':
        return False                       # a page carrying a real VIN is a vehicle
    try:
        path = urlparse(str(url) if '://' in str(url) else 'http://' + str(url)).path.lower()
    except Exception:
        path = str(url).lower()
    return any(p in path for p in RESEARCH_PAGE_PATTERNS)

def normalize_report_frame(df):
    """Applied whenever a stored report is displayed or exported, so reports
    run before a fix get it too: research/blog pages are never vehicles, and
    vehicle names are URL-decoded ('F%2B150' -> 'F 150')."""
    if df is None or df.empty or 'Page Url' not in df.columns:
        return df
    df = df.copy()
    research = df['Page Url'].map(is_research_page) | model_landing_mask(df) | \
        df['Page Url'].astype(str).str.lower().str.contains('offerdetail', regex=False)
    if 'Category' in df.columns and research.any():
        df.loc[research & df['Category'].astype(str).str.contains('VDP', na=False), 'Category'] = 'Other'
        if 'Is Sold' in df.columns:
            df.loc[research, 'Is Sold'] = False
    if 'Vehicle Name' in df.columns:
        df['Vehicle Name'] = df['Vehicle Name'].map(
            lambda n: decode_vehicle_text(n).title() if isinstance(n, str) and '%' in n else n)
    df = dedupe_vehicles_by_vin(df)
    return df

_CTA_URL_RE = r'/cta\b|check-?availability|/form/|/inquiry|confirm-availability|/lead'

def traffic_category(frame):
    """Category to use for traffic-mix totals (falls back to Category)."""
    col = 'Traffic Category' if 'Traffic Category' in frame.columns else 'Category'
    return frame[col].rename('Category')

# Engine change: some platforms end each vehicle page in a 12-character listing
# ID instead of a VIN (/used/2023-make-model-trim-0a1b2c3d4e5f). The ID stays
# with the car when it moves between /new, /used and /cpo, and sister stores
# that share inventory list it under the same ID. Only this exact shape counts:
# the prefix, a name starting with a model year, a hyphen, 12 hex characters.
_LISTING_ID_RE = re.compile(r'^/(new|used|cpo)/(?:19|20)\d\d-[a-z0-9-]*?-([0-9a-f]{12})/?$', re.I)
_VIN_SHAPE = r'^[A-HJ-NPR-Z0-9]{17}$'

def listing_id(url):
    """The platform's listing ID for a /new, /used or /cpo vehicle page, else None."""
    try:
        m = _LISTING_ID_RE.match(urlparse(str(url).strip()).path)
        return m.group(2).lower() if m else None
    except Exception:
        return None

# Engine change: other platforms end each vehicle page in a 32-character page
# ID (.../2024-make-model-<city>-0b4e4a42ac184abdfb3c758d6119b630.htm). Like
# the listing ID it stays with the car across /used, /certified and sister
# stores' sites, and it is all a sold car's page has (the page is gone, so no
# VIN was read).
_PAGE_ID_RE = re.compile(r'-([0-9a-f]{32})(?:\.html?)?/?$', re.I)

def page_id(url):
    """The 32-character page ID a vehicle page's address ends in, else None."""
    try:
        m = _PAGE_ID_RE.search(urlparse(str(url).strip()).path)
        return m.group(1).lower() if m else None
    except Exception:
        return None

def listing_prefix_swaps(url):
    """The same listing under the other pre-owned prefix (/used <-> /cpo): a
    car that gets certified (or loses certification) moves, and the old
    address is not found while the car is still for sale."""
    try:
        p = urlparse(str(url).strip())
        m = _LISTING_ID_RE.match(p.path)
        if not m:
            return []
        pre = m.group(1).lower()
        alt = {'used': 'cpo', 'cpo': 'used'}.get(pre)
        if not alt:
            return []
        return [p._replace(path='/' + alt + p.path[len(pre) + 1:], query='', fragment='').geturl()]
    except Exception:
        return []

def vehicle_keys(df):
    """One key per row: its VIN, else - for a listing-ID or page-ID page that
    showed no VIN - the VIN any other copy of that listing showed, else
    "LID:<id>". None for every other row, which is counted as before (its own
    vehicle)."""
    vin = df['VIN'].astype(str).str.upper().str.strip() if 'VIN' in df.columns \
        else pd.Series('', index=df.index)
    has_vin = vin.str.match(_VIN_SHAPE)
    lid = df['Page Url'].map(lambda u: listing_id(u) or page_id(u))
    lid_vin = {}
    for l, v in zip(lid[has_vin & lid.notna()], vin[has_vin & lid.notna()]):
        lid_vin.setdefault(l, v)
    keys = pd.Series(None, index=df.index, dtype=object)
    keys[has_vin] = vin[has_vin]
    no_vin = ~has_vin & lid.notna()
    keys[no_vin] = lid[no_vin].map(lambda l: lid_vin.get(l) or f"LID:{l}")
    return keys

def split_joined_urls(df):
    """Engine change: some exports join several addresses into one row with
    encoded line breaks ("...-0a1b2c3d4e5f%0Ahttps:/www.site.com/used/...").
    Checked as one address it is not found and reads as a sale. Each address
    becomes its own row with the row's visitor count (the export counts a
    visitor on every page they viewed); an address that already has a row is
    merged into it. Returns (frame, joined rows found)."""
    if df is None or df.empty or 'Page Url' not in df.columns:
        return df, 0
    urls = df['Page Url'].astype(str)
    joined = urls.str.contains(r'%0a|%0d|[\r\n]', case=False, regex=True)
    if not joined.any():
        return df, 0
    def _parts(u):
        out = []
        for piece in re.split(r'(?:%0d)?%0a|%0d|[\r\n]+', str(u), flags=re.I):
            piece = re.sub(r'^(https?:)/(?!/)', r'\1//', piece.strip(), flags=re.I)
            if piece.lower().startswith('http'):
                out.append(piece)
        return out
    columns = list(df.columns)
    df = df.copy()
    df['Page Url'] = [(_parts(u) or [u]) if j else [u] for u, j in zip(urls, joined)]
    df = df.explode('Page Url', ignore_index=True)
    if 'Attributed Unique Visitors' in df.columns:
        agg = {c: 'first' for c in df.columns if c != 'Page Url'}
        agg['Attributed Unique Visitors'] = 'sum'
        df = df.groupby('Page Url', sort=False, as_index=False).agg(agg)[columns]
    else:
        df = df.drop_duplicates('Page Url')
    return df, int(joined.sum())

def dedupe_vehicles_by_vin(df):
    """
    One vehicle, one row - so no car is counted twice. A vehicle is its VIN,
    or its listing ID when the page showed none (vehicle_keys).

    1. Same site: a dealer site gives one car several URLs (the VDP, its /cta
       "check availability" page, re-titled listings, tracking variants). Rows
       on one site sharing a VIN collapse to the copy with the most campaign
       visits (the main VDP on ties).
    2. Across sites in a group report: group sites and sister stores re-list
       each other's cars. Each VIN is counted once in the group, credited to a
       STORE (never the group site) - the store whose copy drew the most
       campaign visits. It counts as sold only if every checked copy says
       sold; if any site still lists it, it is Available (never a false sale).
       The vehicle keeps the visit count of its most-visited copy (no adding
       across pages, so engagement is never inflated).

    Extra copies are kept as traffic ('Other' pages), so visit totals never
    change; they just stop counting as extra vehicles. If the kept row couldn't
    be checked but a copy was, the copy's status is used.
    """
    need = {'VIN', 'Category', 'Page Url', 'Attributed Unique Visitors'}
    if df is None or df.empty or not need <= set(df.columns):
        return df
    keys = vehicle_keys(df)
    is_vdp = df['Category'].astype(str).str.contains('VDP', na=False) & keys.notna()
    if is_vdp.sum() < 2:
        return df
    sub = df.loc[is_vdp, ['Page Url', 'Attributed Unique Visitors']].copy()
    sub['_vin'] = keys[is_vdp]
    sub['_dom'] = sub['Page Url'].map(_dealer_domain)
    sub['_v'] = pd.to_numeric(sub['Attributed Unique Visitors'], errors='coerce').fillna(0)
    sub['_cta'] = sub['Page Url'].astype(str).str.lower().str.contains(_CTA_URL_RE, regex=True)
    sub = sub.sort_values(['_v', '_cta'], ascending=[False, True], kind='mergesort')
    same_site_dupes = sub.duplicated(['_dom', '_vin'], keep='first')
    multi_site = sub['_dom'].nunique() > 1
    cross_dupes_any = multi_site and sub[~same_site_dupes].duplicated('_vin').any()
    if not same_site_dupes.any() and not cross_dupes_any:
        return df

    df = df.copy()
    has_status = 'Sold_Status' in df.columns
    has_sold = 'Is Sold' in df.columns
    checked = lambda i: has_status and str(df.at[i, 'Sold_Status']).startswith(('SOLD', 'Available'))

    def _take_status(keep_i, src_i):
        df.at[keep_i, 'Sold_Status'] = df.at[src_i, 'Sold_Status']
        if has_sold:
            df.at[keep_i, 'Is Sold'] = bool(df.at[src_i, 'Is Sold'])

    def _resolve_status(keep_i, ordered):
        """Never report a false sale: if ANY checked copy is still listed, the
        car is Available; it is sold only when every checked copy says sold.
        `ordered` lists the copies in order of preference (stores first)."""
        if not has_status:
            return
        chk = [i for i in ordered if checked(i)]
        if not chk:
            return
        avail = [i for i in chk if str(df.at[i, 'Sold_Status']).startswith('Available')]
        src = avail[0] if avail else chk[0]
        if src != keep_i:
            _take_status(keep_i, src)

    if 'Traffic Category' not in df.columns:
        # What each page IS for the traffic mix. A duplicate vehicle page stops
        # counting as an extra vehicle, but its visits are still vehicle-page
        # traffic.
        df['Traffic Category'] = df['Category']
    drop = set()
    # --- 1. same site ---
    if same_site_dupes.any():
        for _k, grp in sub[sub.duplicated(['_dom', '_vin'], keep=False)].groupby(['_dom', '_vin'], sort=False):
            keep_i = grp.index[0]
            _resolve_status(keep_i, list(grp.index))
            drop.update(grp.index[1:])

    # --- 2. across sites (group reports) ---
    if multi_site:
        kept = sub[~sub.index.isin(drop)]
        multi = kept[kept.duplicated('_vin', keep=False)]
        if not multi.empty:
            dealer_of = df['Dealer'] if 'Dealer' in df.columns else pd.Series('', index=df.index)
            dom_name = {}
            for i in multi.index:
                dom_name.setdefault(multi.at[i, '_dom'], dealer_of.get(i, ''))
            rooftops = single_make_sites(df)
            is_group = {d: _domain_is_group_site(d, n, rooftops) for d, n in dom_name.items()}
            for _vin, grp in multi.groupby('_vin', sort=False):
                keep_i = grp.index[0]                          # most-visited copy
                stores = [i for i in grp.index if not is_group.get(grp.at[i, '_dom'], False)]
                owner_i = stores[0] if stores else keep_i      # most-visited STORE copy
                if owner_i != keep_i and 'Dealer' in df.columns:
                    df.at[keep_i, 'Dealer'] = df.at[owner_i, 'Dealer']   # credit the store
                _resolve_status(keep_i, stores + [i for i in grp.index if i not in stores])
                drop.update(i for i in grp.index if i != keep_i)

    if drop:
        idx = list(drop)
        df.loc[idx, 'Category'] = 'Other'
        if has_sold:
            df.loc[idx, 'Is Sold'] = False
    return df

# Engine change: these inventory searches are pre-owned searches whatever
# else the address says.
_USED_SEARCH_RE = re.compile(
    r'/(certified|bargain|wholesale-used|exotic-used|cpo)(-[a-z]+)*-inventory(/|$)')

def _search_category(u):
    """Which search a search page is (u is lower case)."""
    try:
        path = urlparse(u if '://' in u else 'http://' + u).path
    except Exception:
        path = u
    if _USED_SEARCH_RE.search(path):
        return 'Used Car Search'
    if 'new' in u: return 'New Car Search'
    if 'used' in u or 'preowned' in u: return 'Used Car Search'
    return 'General Search'

def categorize(u):
    u = str(u).lower()
    if is_research_page(u):
        return 'Other'
    
    if any(x in u for x in ['thank', 'confirm', 'success']):
        return 'Online Conversions'
        
    if u.endswith('.com/') or u.endswith('.com'): return 'Homepage'
    if any(x in u for x in ['incentive', 'offers', 'offerdetail', 'specials', 'promotions', 'rebate']):
        return 'Incentives/Offers'
    # A URL carrying a real VIN is a vehicle page, even when the vehicle itself
    # mentions a service body ("F-350 XL DRW Service Body").
    if get_year(u) and extract_vin(u) != 'N/A':
        return 'VDP'
    if any(x in u for x in ['service', 'parts', 'collision', 'appointment', 'maintenance']): return 'Service'
    
    if any(x in u for x in ['incentive', 'offers', 'specials', 'promotions', 'rebate']): 
        return 'Incentives/Offers'
        
    if 'index.htm' in u or u.endswith('searchnew.aspx') or u.endswith('searchused.aspx') or u.endswith('searchall.aspx'):
        return _search_category(u)
        
    if get_year(u): return 'VDP'
    
    if any(x in u for x in ['search', 'inventory', 'vehicles']):
        return _search_category(u)
        
    return 'Other'

def _vin_key(url):
    """Key for HARVESTED_VINS: the dealer's domain plus the page ID - or the
    whole path when the link has no ID - so two cars can never share a key
    (".../123/details" and ".../456/details" are different cars), and one
    dealer's pages never pick up another dealer's VIN."""
    try:
        dom = _dealer_domain(url)
        k = url_key(url)
        if not re.search(r'[0-9a-fA-F]{16,}', k or ''):
            k = urlparse(str(url)).path.rstrip('/').lower()
        return f"{dom}|{k}"
    except Exception:
        return ""

def url_key(url):
    """
    The identifying token from a VDP link, for dealers whose URLs carry a page
    ID instead of a VIN (e.g. .../2024-Acura-MDX-Macon-0b4e4a42ac18...b630.htm
    -> '0b4e4a42ac184abdfb3c758d6119b630'). Falls back to the last path slug.
    """
    try:
        path = urlparse(str(url)).path.rstrip('/')
        slug = re.sub(r'\.html?$', '', path.split('/')[-1])
        m = re.findall(r'[0-9a-fA-F]{16,}', slug)
        if m:
            return m[-1]
        return slug
    except Exception:
        return ""

def normalize_vdp_url(url):
    """
    Canonical form of a VDP link for matching our report URLs against the
    dealer's live listings: host without www, lowercase path, no query string,
    no trailing slash or .htm/.html suffix.
    """
    try:
        p = urlparse(str(url).strip().lower())
        host = p.netloc.replace("www.", "")
        path = re.sub(r'\.html?$', '', p.path.rstrip('/'))
        if not host and not path:
            return ""
        return f"{host}{path}"
    except Exception:
        return ""

def clean_scan_url(url):
    """Repair links the attribution export sometimes mangles before checking
    them, so a broken link never reads as a 'sold' car:
      - the dealer's address doubled ("https://site.com/https:/site.com/inventory/...")
      - ad-tracking text encoded into the path ("...-5fnyg1h45tb076802%3F_gl%3D1*...&gclid...")"""
    u = str(url).strip()
    starts = [m.start() for m in re.finditer(r'https?:/', u, flags=re.I)]
    if len(starts) > 1:
        u = u[starts[-1]:]
    u = re.sub(r'^(https?:)/(?!/)', r'\1//', u, flags=re.I)
    i = u.lower().find('%3f')                 # an encoded "?" = tracking junk in the path
    if i > 0:
        u = u[:i]
    return u.split('#')[0]
