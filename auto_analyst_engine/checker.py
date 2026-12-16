"""The page checker: reads a vehicle page and decides Available / SOLD / ERROR.

Moved from app.py unchanged unless a comment says otherwise."""
import random
import re
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

from .state import HARVESTED_VINS, HARVESTED_DEALER_NAMES, current_state
from .vehicles import extract_vin, get_year, is_plausible_vin
from .dealers import _dealer_domain, _looks_like_listing, harvest_dealer_name_from_html
from .pages import _vin_key, url_key, clean_scan_url, listing_prefix_swaps

def scan_url(url, session, ignored_domains=None, ignore_lock=None, vin_status=None):
    """
    Decide a VDP's status.

    This is the engine's page checker. The Dealer Inspire / Algolia credential
    vault is NOT part of the engine: the Streamlit app keeps its own vault-aware
    scan_url and passes it to run_scan as `page_checker`. Here a caller may only
    hand in the vault pre-pass's answers (`vin_status`, {domain: {vin or page
    id: status}}), which are used when they cover the vehicle; everything else
    is read off the page itself. `ignored_domains` / `ignore_lock` are accepted
    for signature compatibility and unused.
    """
    domain = urlparse(str(url)).netloc.replace('www.', '').lower()
    pre = (vin_status or {}).get(domain)
    if pre:
        vin = extract_vin(url)
        k = url_key(url) if vin == "N/A" else vin
        if k in pre:
            return pre[k]
    return check_universal_status(url, session)

# --- THE UNIVERSAL VISUAL SCRAPER ---------------------------------------
# VIN markers on a VDP, most authoritative first. A page usually repeats its
# own vehicle's VIN in several of these; "similar vehicles" blocks mention
# other VINs once or twice, so frequency breaks ties in the fallback.
_VIN_PATTERNS = [
    r'vehicleIdentificationNumber["\']?\s*[:=]\s*["\']([A-HJ-NPR-Z0-9]{17})["\']',
    r'data-vin\s*=\s*["\']([A-HJ-NPR-Z0-9]{17})["\']',
    r'["\']vin["\']\s*:\s*["\']([A-HJ-NPR-Z0-9]{17})["\']',
    r'\bVIN\b[\s:#]*([A-HJ-NPR-Z0-9]{17})\b',
]

def harvest_vin_from_html(text, soup=None):
    """
    Pull the vehicle's VIN out of a VDP's HTML. Used for dealer platforms whose
    URLs carry a page ID instead of a VIN, so the report can still show one.
    Returns a validated VIN or None — never a guess.
    """
    try:
        for pat in _VIN_PATTERNS:
            for m in re.finditer(pat, text, re.IGNORECASE):
                cand = m.group(1).upper()
                if is_plausible_vin(cand):
                    return cand
        # Fallback: the most-repeated plausible VIN on the page, which is the
        # page's own vehicle. A single lone hit is accepted; a tie is not.
        counts = {}
        for m in re.finditer(r'\b([A-HJ-NPR-Z0-9]{17})\b', text.upper()):
            c = m.group(1)
            if is_plausible_vin(c):
                counts[c] = counts.get(c, 0) + 1
        if not counts:
            return None
        ranked = sorted(counts.items(), key=lambda kv: -kv[1])
        if len(ranked) == 1 or ranked[0][1] > ranked[1][1]:
            return ranked[0][0]
    except Exception:
        pass
    return None

# Sold messages the NabThat platform shows ON the vehicle page (it stays up,
# HTTP 200, price removed). Matched only in text a visitor can see - never inside
# scripts or templates, where an available car's page may carry the message pre-loaded.
VISIBLE_SOLD_PHRASES = (
    "no longer in stock",                 # NabThat: "Sorry, the vehicle is no longer in stock."
    "no longer in our inventory",
    "this vehicle has sold",
    "this vehicle has been sold",
    "has already been sold",
    "vehicle is no longer available",
)

def _visible_text_lower(html_lower):
    t = re.sub(r'<(script|style|noscript|template)\b.*?</\1\s*>', ' ', html_lower, flags=re.S)
    t = re.sub(r'<[^>]+>', ' ', t)
    return re.sub(r'\s+', ' ', t)

def _take_recheck():
    """One recheck from this report's allowance, or None when it is off or
    used up (counted as over_limit). Returns (session, timeout)."""
    state = current_state()
    limit = int(getattr(state.config, 'recheck_limit', 0) or 0)
    if limit <= 0:
        return None
    with state.recheck_lock:
        if state.recheck['used'] >= limit:
            state.recheck['over_limit'] += 1
            return None
        state.recheck['used'] += 1
        if state.recheck_session is None:
            state.recheck_session = requests.Session()   # no retry adapter: one try
        return state.recheck_session, state.config.recheck_timeout

def _recheck_other_prefix(url):
    """Engine change: a listing-ID page that is not found is looked for once
    under the other pre-owned prefix on the same site. True when the car is
    still listed there."""
    state = current_state()
    for alt in listing_prefix_swaps(url):
        got = _take_recheck()
        if got is None:
            return False
        try:
            result = check_universal_status(alt, got[0], _swap=False, _timeout=got[1])
        except Exception:
            result = "ERROR (Recheck Failed)"
        with state.recheck_lock:
            if str(result).startswith('Available'):
                state.recheck['flipped'] += 1
            elif str(result).startswith('ERROR'):
                state.recheck['refused'] += 1
        if str(result).startswith('Available'):
            ak, uk = _vin_key(alt), _vin_key(url)
            if ak in HARVESTED_VINS and uk:
                HARVESTED_VINS[uk] = HARVESTED_VINS[ak]
            return True
    return False

def check_universal_status(url, session, _swap=True, _timeout=5):
    url = clean_scan_url(url) # STRIP INVISIBLE SPACES + REPAIR MANGLED EXPORT LINKS
    year = get_year(url)
    vin = extract_vin(url)
    if not year: return "N/A"

    # WAF EVASION HEADERS
    user_agents = [
        'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36',
        'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36',
        'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:123.0) Gecko/20100101 Firefox/123.0'
    ]

    try:
        headers = {
            'User-Agent': random.choice(user_agents),
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8',
            'Accept-Language': 'en-US,en;q=0.5',
            'Connection': 'keep-alive',
            'Upgrade-Insecure-Requests': '1',
            'Sec-Fetch-Dest': 'document',
            'Sec-Fetch-Mode': 'navigate',
            'Sec-Fetch-Site': 'none',
            'Sec-Fetch-User': '?1'
        }

        response = session.get(url, headers=headers, timeout=_timeout, allow_redirects=True)

        if response.status_code in [403, 406, 429]:
            return f"ERROR (Website Firewall Blocked Scan: {response.status_code})"
            
        if response.status_code in [404, 410]:
            if _swap and _recheck_other_prefix(url):
                return "Available"
            return "SOLD (404 Error)"
            
        orig_base = url.lower().split('?')[0].rstrip('/').replace('https://', '').replace('http://', '').replace('www.', '')
        final_base = response.url.lower().split('?')[0].rstrip('/').replace('https://', '').replace('http://', '').replace('www.', '')
        
        if orig_base != final_base:
            if vin != "N/A" and vin.lower() not in final_base: return "SOLD (HTTP Redirect)"
            if year not in final_base: return "SOLD (HTTP Redirect)"

        text = response.text 
        text_lower = text.lower()
        soup = BeautifulSoup(text, 'html.parser')
        page_title = soup.title.string.strip().lower() if soup.title else ""

        # The dealership's own name, read once per domain from a page we already
        # fetched — so reports show the name the dealer uses, not a URL slug.
        try:
            _dom = _dealer_domain(url)
            if _dom and (_dom not in HARVESTED_DEALER_NAMES
                         or _looks_like_listing(HARVESTED_DEALER_NAMES[_dom])):
                _nm = harvest_dealer_name_from_html(text, soup, _dom, allow_title=False)
                if _nm:
                    HARVESTED_DEALER_NAMES[_dom] = _nm
        except Exception:
            pass

        # This dealer's links don't carry a VIN: take it off the page itself so
        # the report can still show one. Done before the status checks so a
        # vehicle sold behind an "out of stock" overlay gets its VIN too.
        if vin == "N/A":
            found_vin = harvest_vin_from_html(text, soup)
            if found_vin:
                HARVESTED_VINS[_vin_key(url)] = found_vin
        
        # --- SOFT-SOLD / OVERLAY / JSON SCANNER ---
        soft_sold_phrases = [
            "no longer available",
            "this vehicle is sold",
            "vehicle has been sold",
            "currently out of stock",
            "schema.org/outofstock",     
            "schema.org/soldout",        
            '"inventorystatus":"sold"',  
            '"inventorystatus": "sold"', 
            '"vehiclestatus":"sold"',    
            '"vehiclestatus": "sold"',
            '"isavailable":false',
            '"isavailable": false'
        ]
        if any(phrase in text_lower for phrase in soft_sold_phrases):
            return "SOLD (Out of Stock Overlay)"
        # Scoped to the NabThat platform (footer links nabthat.com), where sold
        # cars stay up as normal pages. Every other dealer site is checked
        # exactly as before, so their reports don't shift.
        if 'nabthat' in text_lower:
            _visible = _visible_text_lower(text_lower)
            if any(phrase in _visible for phrase in VISIBLE_SOLD_PHRASES):
                return "SOLD (No Longer in Stock)"
        # ----------------------------------------
        
        bot_titles = ['just a moment', 'attention required', 'verify you are human', 'access denied', 'pardon our interruption', 'security check']
        if any(b in page_title for b in bot_titles): return "ERROR (Cloudflare Bot Block)"
            
        meta_refresh = soup.find('meta', attrs={'http-equiv': re.compile(r'^refresh$', re.I)})
        if meta_refresh and meta_refresh.get('content'):
            content = meta_refresh['content']
            match = re.search(r'url=([^"\'>\s]+)', content, re.IGNORECASE)
            if match:
                meta_url = match.group(1).lower()
                if vin != "N/A" and vin.lower() not in meta_url:
                    return "SOLD (Meta Refresh Redirect)"
                    
        js_redirects = re.findall(r'window\.location\.(?:replace|href|assign)\s*=\s*["\']([^"\'>]+)["\']', text, re.IGNORECASE)
        for js_url in js_redirects:
            if vin != "N/A" and vin.lower() not in js_url.lower():
                return "SOLD (JS Redirect)"

        if 'not found' in page_title or '404' in page_title or 'error' in page_title: return "SOLD (Page Not Found)"
            
        search_indicators = ['search', 'results', 'all vehicles', 'inventory']
        if any(x in page_title for x in search_indicators) and year not in page_title: return "SOLD (Soft Redirect)"
            
        return "Available"
        
    except requests.exceptions.Timeout: return "ERROR (Timeout)"
    except requests.exceptions.ConnectionError: return "ERROR (Connection Blocked)"
    except Exception as e: return "Available"
