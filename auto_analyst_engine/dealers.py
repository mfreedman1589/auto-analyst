"""Dealer names and group-site detection.

The DealerNames overrides the script read from st.session_state
(dealer_display_names, dealer_group_flags) are read from the current
ScanState instead; HARVESTED_DEALER_NAMES lives there too.

Moved from app.py unchanged unless a comment says otherwise."""
import json
import re
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from .state import current_state, HARVESTED_DEALER_NAMES

def smart_dealer_name(url, is_multi=False):
    u = str(url).lower()
    if not u.startswith('http'):
        u = 'http://' + u
    netloc = urlparse(u).netloc
    netloc = re.sub(r'^(www\.|shop\.|inventory\.|cars\.)', '', netloc)
    s = netloc.split('.')[0].replace('-', ' ')
    
    brands = ['honda', 'toyota', 'ford', 'chevrolet', 'chevy', 'nissan', 'jeep', 'chrysler', 'dodge', 'ram',
              'hyundai', 'kia', 'vw', 'volkswagen', 'bmw', 'mercedes', 'audi', 'lexus', 'acura',
              'infiniti', 'subaru', 'mazda', 'volvo', 'porsche', 'buick', 'gmc', 'cadillac', 'lincoln', 'mitsubishi',
              'ineos']
    
    modifiers = ['of', 'auto', 'group', 'cars', 'motors', 'dealers', 'cares', 'center', 'city', 'town', 'resale', 'classic', 'one', 'mile', 'superstore']
    
    for mod in modifiers:
        s = s.replace(mod, f" {mod} ")
        
    brands.sort(key=len, reverse=True)
    has_brand = False
    
    for brand in brands:
        if brand in s:
            if brand == 'ram' and ('paramus' in s or 'framingham' in s):
                continue
            if brand == 'ford' and ('oxford' in s or 'crawford' in s or 'stratford' in s):
                continue
            s = s.replace(brand, f" {brand} ")
            has_brand = True
            
    s = re.sub(r'\s+', ' ', s).strip().title()
    s = s.replace(" Vw", " VW").replace(" Bmw", " BMW").replace(" Gmc", " GMC")
    
    if is_multi and not has_brand:
        if any(x in s for x in ["Cares", "Community", "Gives"]):
            s += " (Community)"
        elif any(x in s for x in ["Resale", "Classic", "Used", "Preowned"]):
            pass 
        else:
            s += " (Group/Central Site)"
            
    return s

def _dealer_domain(url):
    u = str(url).lower()
    if not u.startswith('http'):
        u = 'http://' + u
    return re.sub(r'^(www\.)', '', urlparse(u).netloc)

_BRAND_WORDS = ['honda', 'toyota', 'ford', 'chevrolet', 'chevy', 'nissan', 'jeep', 'chrysler',
                'dodge', 'ram', 'hyundai', 'kia', 'vw', 'volkswagen', 'bmw', 'mercedes', 'audi',
                'lexus', 'acura', 'infiniti', 'subaru', 'mazda', 'volvo', 'porsche', 'buick', 'gmc',
                'cadillac', 'lincoln', 'mitsubishi', 'genesis', 'land rover', 'jaguar', 'mini',
                'ineos']

def single_make_sites(frame, min_pages=5, share=0.8):
    """Engine change: the domains whose own NEW vehicle pages are dominated by
    one make. Such a site is a rooftop, whatever its name looks like: a group
    site lists every store's makes. Needs `min_pages` new vehicle pages with a
    readable make, `share` of them one make. Returns a set of domains."""
    from .vehicles import clean_name_universal, extract_type, split_make_model
    if frame is None or len(frame) == 0 or 'Page Url' not in frame.columns:
        return set()
    col = next((c for c in ('Traffic Category', 'Category') if c in frame.columns), None)
    rows = frame[frame[col].astype(str).str.contains('VDP', na=False)] if col else frame
    makes = {}
    for url in rows['Page Url']:
        if extract_type(url) != 'New':
            continue
        make = split_make_model(clean_name_universal(url))[0]
        if make and make != 'UNKNOWN':
            by = makes.setdefault(_dealer_domain(url), {})
            by[make] = by.get(make, 0) + 1
    return {dom for dom, by in makes.items()
            if sum(by.values()) >= min_pages and max(by.values()) / sum(by.values()) >= share}

def is_group_site_url(url, is_multi=False, rooftops=()):
    """
    True when this site is a group/central site rather than a single rooftop.
    Order of evidence:
      1. the "Is Group Site" column in the DealerNames tab, if filled in;
      2. the dealer's real name (sheet or its own website): a brand in the
         name means a rooftop ("QA-TEST Ford of Springfield"); "Group" or
         "Dealerships" means a group site; any other named store (a truck or
         collision center) is a rooftop;
      3. only with no name at all: a site in `rooftops` (single_make_sites:
         its own vehicle pages are one make) is a rooftop; else the old guess
         from the domain.
    """
    dom = _dealer_domain(url)
    flags = current_state().dealer_group_flags or {}
    if dom in flags:
        return bool(flags[dom])
    names = current_state().dealer_display_names or {}
    nm = names.get(dom) or HARVESTED_DEALER_NAMES.get(dom)
    if nm:
        low = nm.lower()
        if any(re.search(r'\b' + re.escape(b) + r'\b', low) for b in _BRAND_WORDS):
            return False
        return bool(re.search(r'\b(group|dealerships|auto group|automotive group)\b', low))
    if dom in (rooftops or ()):
        return False
    return "(Group/Central Site)" in smart_dealer_name(url, is_multi)

def dealer_display_name(url, is_multi=False):
    """
    Client-facing dealer name. Uses the DealerNames sheet tab when the domain is
    listed (spelled the way the client spells it); otherwise falls back to the
    name derived from the domain, WITHOUT the "(Group/Central Site)" marker —
    that's carried separately as is_group_site.
    """
    names = current_state().dealer_display_names or {}
    dom = _dealer_domain(url)
    keys = (dom, re.sub(r'^(shop\.|inventory\.|cars\.)', '', dom))
    for key in keys:                       # 1. DealerNames sheet override
        if key in names:
            return names[key]
    for key in keys:                       # 2. the dealer's own site
        if key in HARVESTED_DEALER_NAMES and not _looks_like_listing(HARVESTED_DEALER_NAMES[key]):
            return HARVESTED_DEALER_NAMES[key]
    # 3. derived from the domain, without the group-site marker
    return smart_dealer_name(url, is_multi).replace(" (Group/Central Site)", "").strip()

def harvest_names_for_unnamed(urls, session, timeout=8):
    """
    Dealers with traffic but no vehicle pages (a truck or service center) never
    had a page fetched during the scan, so there's nothing to read a name from.
    Fetch their homepage once. Skips any dealer already named by the sheet or
    the scan, so normal dealers cost nothing extra.
    """
    names = current_state().dealer_display_names or {}
    seen = set()
    for u in urls:
        dom = _dealer_domain(u)
        if not dom or dom in seen or dom in names or (
                dom in HARVESTED_DEALER_NAMES and not _looks_like_listing(HARVESTED_DEALER_NAMES[dom])):
            continue
        seen.add(dom)
        try:
            r = session.get(f"https://{dom}/", timeout=timeout, headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                              "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"})
            if r.status_code == 200 and r.text:
                nm = harvest_dealer_name_from_html(r.text, BeautifulSoup(r.text, 'html.parser'), dom)
                if nm:
                    HARVESTED_DEALER_NAMES[dom] = nm
        except Exception:
            continue

def resolve_dealer_names(urls, is_multi=False):
    """
    domain -> display name for a run. If two different domains resolve to the
    same name (e.g. a group site and a rooftop both self-describe as the
    group), those domains fall back to their domain-derived names so the
    stores are never merged into one row.
    """
    by_dom = {}
    for u in urls:
        d = _dealer_domain(u)
        if d and d not in by_dom:
            by_dom[d] = (u, dealer_display_name(u, is_multi))
    counts = {}
    for _d, (_u, n) in by_dom.items():
        counts[n] = counts.get(n, 0) + 1
    out = {}
    for d, (u, n) in by_dom.items():
        if counts[n] > 1:
            n = smart_dealer_name(u, is_multi).replace(" (Group/Central Site)", "").strip()
        out[d] = n
    return out

def _domain_is_group_site(dom, dealer_name=None, rooftops=()):
    """Group/central site vs. single store, for dedupe ownership. Uses the
    DealerNames flag, then the dealer's real name (a brand in it = a store),
    then the app's usual detection."""
    flags = current_state().dealer_group_flags or {}
    if dom in flags:
        return bool(flags[dom])
    nm = str(dealer_name or '').lower()
    if nm:
        if any(re.search(r'\b' + re.escape(b) + r'\b', nm) for b in _BRAND_WORDS):
            return False
        if re.search(r'\b(group|dealerships|auto group|automotive group)\b', nm):
            return True
    try:
        return bool(is_group_site_url(f"https://{dom}/", True, rooftops))
    except Exception:
        return False

_GENERIC_NAMES = {"home", "homepage", "new inventory", "used inventory", "inventory",
                  "vehicle details", "dealer.com", "dealer inspire", "dealerinspire",
                  "cars.com", "dealeron", "page not found", "404", "search results"}
_DEALER_TYPES = {"autodealer", "automotivebusiness", "localbusiness", "organization",
                 "cardealer", "autorepair"}

def _name_matches_domain(name, domain):
    """A real dealer name shares a distinctive word with its own domain
    ("QA-TEST Ford of Springfield" ~ qatestspringfield.test). Stops us picking up
    a platform name, an OEM name, or page furniture instead."""
    core = re.sub(r'[^a-z0-9]', '', domain.split('.')[0].lower())
    # 4+ letter words, plus route/highway numbers ("Ford of 495", "Route 22 Honda").
    words = [w for w in re.findall(r'[a-z0-9]+', name.lower())
             if len(w) >= 4 or (w.isdigit() and len(w) >= 2)]
    skip = {"ford", "chevrolet", "toyota", "honda", "nissan", "lincoln", "acura", "lexus",
            "subaru", "hyundai", "mazda", "dodge", "chrysler", "jeep", "cadillac", "buick",
            "motors", "auto", "automotive", "group", "cars", "sales", "dealer", "dealership"}
    return any(w in core for w in words if w not in skip)

def _clean_dealer_name(n):
    n = re.sub(r'\s+', ' ', str(n or '')).strip(' |-–—:')
    # Vehicle pages often append the VIN or a stock number to the dealer name in
    # the title ("QA-TEST Chevrolet 1HGTESTVH00000001"). Drop any token that
    # mixes letters and digits and is 6+ characters long — no real dealer name
    # has one ("Route 1 Toyota" and "Ford of 495" are unaffected).
    toks = [t for t in n.split(' ')
            if not (len(t) >= 6 and re.search(r'\d', t) and re.search(r'[A-Za-z]', t))]
    n = ' '.join(toks).strip(' |-–—:#')
    n = re.sub(r'\s*(?:stock|stk|vin)\s*#?\s*$', '', n, flags=re.IGNORECASE).strip(' |-–—:#')
    if n.isupper() and len(n) > 4:
        n = n.title()
    return n

_GENERIC_NAME_WORDS = {
    'of', 'the', 'and', 'auto', 'autos', 'automotive', 'motor', 'motors', 'group', 'dealer',
    'dealers', 'dealership', 'dealerships', 'cars', 'car', 'sales', 'center', 'superstore',
    'inc', 'llc', 'company', 'family', 'store', 'stores', 'mall', 'world', 'country', 'truck',
    'trucks', 'collision', 'service', 'certified', 'preowned', 'pre', 'owned', 'chevy',
}

def _name_fits_domain_strict(name, domain):
    """For names read off VEHICLE pages: every distinctive word must appear in
    the site's own domain. A group or sister-store page can carry the seller
    markup of another rooftop ('QA-TEST Ford of Springfield' on
    qatestshelbyville.test); that must not become this site's name."""
    core = re.sub(r'[^a-z0-9]', '', str(domain).split('.')[0].lower())
    brands = {b.lower() for b in _BRAND_WORDS}
    for w in re.findall(r'[a-z0-9]+', str(name).lower()):
        if len(w) < 4 or w in _GENERIC_NAME_WORDS or w in brands:
            continue
        if w not in core:
            return False
    return True

_LISTING_NAME_RE = re.compile(
    r"(?i)(\b(19|20)\d{2}\b|\bfor sale\b|^\s*(used|pre[- ]?owned|certified pre[- ]?owned|cpo)\b|"
    r"^\s*new\s+(19|20)\d{2}\b|\bvin\b|\bstock\s*#|\bmsrp\b)")

def _looks_like_listing(name):
    """'Used 2026 Dodge Charger For Sale Baltimore MD' is a vehicle page's
    title, not a dealership name."""
    return bool(_LISTING_NAME_RE.search(str(name or '')))

def harvest_dealer_name_from_html(text, soup, domain, allow_title=True):
    """
    The dealership's own name from its page, most authoritative source first:
    schema.org dealer/seller markup, then og:site_name, then the <title>.
    allow_title=False for vehicle pages: their <title> describes the vehicle
    ("Used 2026 Dodge Charger For Sale Baltimore MD"), so only site-wide markup
    is trusted there; the homepage pass may use the title.
    Returns a validated name or None — never a guess.
    """
    cands = []
    try:
        if soup is not None:
            for tag in soup.find_all('script', type='application/ld+json'):
                try:
                    blob = json.loads(tag.string or tag.get_text() or '')
                except Exception:
                    continue
                stack = blob if isinstance(blob, list) else [blob]
                while stack:
                    node = stack.pop()
                    if isinstance(node, list):
                        stack.extend(node); continue
                    if not isinstance(node, dict):
                        continue
                    t = node.get('@type')
                    types = {str(x).lower() for x in (t if isinstance(t, list) else [t])}
                    if types & _DEALER_TYPES and node.get('name'):
                        cands.append(node['name'])
                    for k in ('seller', 'offers', '@graph', 'provider', 'brand'):
                        if k in node:
                            stack.append(node[k])
            og = soup.find('meta', attrs={'property': 'og:site_name'})
            if og and og.get('content'):
                cands.append(og['content'])
            if allow_title and soup.title and soup.title.string:
                for seg in re.split(r'\s[|\-–—:]\s', soup.title.string):
                    cands.append(seg)
    except Exception:
        pass
    # Pick the candidate that explains the MOST of the domain, not merely the
    # first one sharing a word with it: in "Commercial Trucks | QA-TEST Truck
    # Center" both touch qatesttrucks.test, but only the second is the name.
    core = re.sub(r'[^a-z0-9]', '', domain.split('.')[0].lower())
    best, best_score = None, 0
    for c in cands:
        n = _clean_dealer_name(c)
        low = n.lower()
        if not (3 <= len(n) <= 60) or low in _GENERIC_NAMES or '.com' in low or 'www.' in low:
            continue
        if _looks_like_listing(n):
            continue
        if not allow_title and not _name_fits_domain_strict(n, domain):
            continue
        if not _name_matches_domain(n, domain):
            continue
        score = sum(len(w) for w in re.findall(r'[a-z0-9]+', low) if len(w) >= 3 and w in core)
        if score > best_score:          # strict: earlier (more authoritative) wins ties
            best, best_score = n, score
    return best
