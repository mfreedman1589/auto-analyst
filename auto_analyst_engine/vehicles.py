"""Vehicle names, VINs and the valuation estimate.

Moved from app.py unchanged unless a comment says otherwise."""
import datetime
import re
from urllib.parse import urlparse, unquote

import pytz

# Trim/drivetrain tokens used to roll vehicle names up to Make + Model for the
# aggregated "Top Sold/Missed Models" views. Detail tables keep the full name.
TRIM_TOKENS = {
    'lt', 'ltz', 'ls', 'rs', 'ss', 'rst', 'z71', 'zr2', 'premier', 'custom',
    'high', 'denali', 'elevation', 'slt', 'sle', 'at4', 'pro', 'limited',
    'laramie', 'big', 'horn', 'tradesman', 'rebel', 'trx', 'sport', 'touring',
    'ex', 'lx', 'se', 'sel', 'sv', 'sl', 's', 'xle', 'xse', 'sr', 'sr5', 'trd',
    'platinum', 'lariat', 'xlt', 'xl', 'king', 'ranch', 'raptor', 'tremor',
    'wildtrak', 'badlands', 'willys', 'rubicon', 'sahara', 'overland',
    'summit', 'trailhawk', 'latitude', 'altitude', 'fwd', 'awd', 'rwd', '4wd',
    '4x4', '4x2', '2wd', 'front', 'rear', 'four', 'all', 'wheel', 'drive',
    'quad', 'crew', 'double', 'extended', 'regular', 'cab', 'ultimate',
    'reserve', 'signature', 'premium', 'work', 'truck', 'trail', 'boss',
    'activ', 'redline', 'midnight', 'north', 'edition', 'hybrid', 'plug-in',
    'phev', 'ev', 'diesel', 'turbo', 'plus', 'select', 'preferred', 'essence',
    'avenir', 'st', 'st-line', 'titanium', 'calligraphy', 'ultimate,',
}

# Dealer listing text that rides along in VDP URLs - not part of the model.
LISTING_TOKENS = {
    'clean', 'one', 'owner', 'carfax', 'certified', 'cpo', 'well', 'maintained',
    'pkg', 'package', 'heated', 'cooled', 'remote', 'start', 'camera', 'nav',
    'navigation', 'moonroof', 'sunroof', 'pano', 'panoramic', 'leather', 'blis',
    'sync', 'power', 'liftgate', 'bluecruise', 'co', 'pilot360', 'wireless',
    'carplay', 'hud', 'driver', 'assist', 'lkas', 'fordpass', 'exterior', 'upgrade',
    'recaro', 'seats', 'speakers', 'tech', 'technology', 'confidence', 'captains',
    'bench', 'row', '2nd', '3rd', 'passenger', 'dual', 'motor', 'long', 'range',
    'base', 'cargo', 'van', 'wb', 'medium', 'roof', 'ultra', 'dark', 'theme',
    'perform', 'performance', 'prestige', 'quattro', 'xdrive', 'sdrive', '4matic',
    'premiere', 'black', 'label', 'diamond', 'sasquatch', 'active', 'stx', 'lobo',
    'luxe', 'le', 'speed', 'dsg', 'hp', 'loaded', 'warranty', 'special', 'ii',
    'iii', 'hg', 'w', 'with', 'and', 'only', 'miles', 'low_miles',
    'xlstx', 'hse', 'autobiography', 'dynamic', 'awd4', 'hybrid4',
    'outer', 'banks', 'gt', 'ecoboost', 'stingray', '1lt', '2lt', '3lt', '1lz', '2lz',
    '3lz', 'wt', 'xg', 'luxury', 'rf', 'grand', 'hatchback', 'sportback', 'standard',
    'sterling', 'val', 'pure', 'blind', 'spot', 'warning', 'recharge', 'electr',
    'electric', 'momentum', 'advanced', 'advance', 'spec', 'plug', 'exposed', 'carbon',
    'fiber', 'glass', 'trim', 'level', 'guide', 't6', 't5', 't8', '2dr', '4dr', 'cpe',
    'research', 'researchl', '2rs', '1rs',
    'serving', 'owings', 'mills', 'i', 'force', 'scat', 'pack', 'rt', 'full', 'time',
    'engage', '4orce', 'free', 'wheeling', 'bend', 'laredo', 'at4x', 'dump', 'body',
    'box', 'srw', 'drw', 'chassis', 'service', 'levan', 'by', 'iconic', 'signature',
    'john', 'works', 'all4', 'line', 'upfit', 'stake', 'bed', 'flatbed', 'utility_body',
    'plaid', 'cta', 'mdl', 'ellicott', 'city', 'check', 'availability',
}
LISTING_PATTERNS = (
    re.compile(r'^\d{5,}$'),            # stock / ID numbers
    re.compile(r'^\d+wt$'),             # 1WT / 2WT
    re.compile(r'^\d{2}[tl]$'),         # 20T, 30L engines
    re.compile(r'^v\d{1,2}$'),          # V6 / V8
    re.compile(r'^b\d$'),               # Volvo B5/B6 powertrains
    re.compile(r'.*pkg.*'),              # PKG360, LOBOPKG
    re.compile(r'^[sx]drive\d*[a-z]?$'),  # BMW xDrive40i
)
# Model names that contain a word normally treated as a trim; keep them whole.
MULTIWORD_MODELS = [
    'LOW CAB FORWARD', 'GRAND WAGONEER', 'GRAND CHEROKEE', 'SANTA FE', 'SANTA CRUZ',
    'RANGE ROVER SPORT', 'RANGE ROVER EVOQUE', 'RANGE ROVER VELAR', 'RANGE ROVER',
    'TRANSIT CONNECT', 'E TRANSIT', 'MUSTANG MACH E', 'BRONCO SPORT', 'CROWN VICTORIA',
    'EXPRESS CUTAWAY', 'GRAND CARAVAN', 'TOWN COUNTRY', 'GRAND HIGHLANDER',
]

def decode_vehicle_text(text):
    """URL-decode a vehicle name ('F%2B150' -> 'F 150', 'SANTA%2BFE' -> 'SANTA FE')."""
    t = unquote(str(text or ''))
    # Some sites drop the '%' from encoded characters: "F20150" (= "F%20150")
    # and "F2B150" (= "F%2B150") are an F-150.
    t = re.sub(r'(?i)\b(F)(?:20|2B)([1-7]50)', r'\1 \2', t)
    t = t.replace('+', ' ').replace('_', ' ')
    return re.sub(r'\s+', ' ', t).strip()

def _is_listing_token(tok):
    t = tok.lower().strip('.,')
    return t in LISTING_TOKENS or any(p.match(t) for p in LISTING_PATTERNS)

def normalize_model(name):
    """'2025 Chevrolet Silverado 1500 Rst Four Wheel...' -> 'Chevrolet Silverado 1500'.
    Also URL-decodes, and drops dealer listing text (stock numbers, 'Clean One
    Owner', package/feature lists) so variants merge into the base model."""
    s = re.sub(r'^\d{4}\s+', '', decode_vehicle_text(name)).strip()
    s = re.sub(r'[^\w\s\-\.]', ' ', s)          # stray symbols left by decoding
    s = re.sub(r'\s+', ' ', s).strip()
    s = re.sub(r'(?i)\bR T\b', 'RT', s)                    # Charger R/T
    s = re.sub(r'(?i)\bSuper Duty (?=[FE][ -]?\d)', '', s)  # "Super Duty F 350" -> "F 350"
    tokens = s.split()
    # "F 250 F 250" / "4Runner ... 4Runner": drop a repeated model token run
    dedup = []
    for t in tokens:
        if dedup and t.lower() == dedup[-1].lower():
            continue
        dedup.append(t)
    tokens = dedup
    # Protect multi-word model names ("Low Cab Forward") from trim truncation.
    up = ' '.join(tokens).upper().replace('-', ' ')
    make_len = 1
    for mw in MULTIWORD_MAKES:                     # "Land Rover", "Mercedes Benz"
        if up == mw or up.startswith(mw + ' '):
            make_len = len(mw.split())
            break
    protect = make_len
    up_rest = ' '.join(tokens[make_len:]).upper()
    for mm in MULTIWORD_MODELS:
        if up_rest == mm or up_rest.startswith(mm + ' '):
            protect = make_len + len(mm.split())
            break
    # Letter-code model names that collide with trim words: Lexus LX/LS/ES,
    # Mercedes "S Class", Acura/Infiniti/Genesis codes.
    if len(tokens) > make_len:
        first = tokens[make_len]
        nxt = tokens[make_len + 1].lower() if len(tokens) > make_len + 1 else ''
        code_make = up.split(' ')[0] in ('LEXUS', 'ACURA', 'INFINITI', 'GENESIS', 'CADILLAC', 'LINCOLN')
        if nxt == 'class':
            protect = max(protect, make_len + 2)
        elif code_make and re.match(r'^[A-Za-z]{2,3}$', first):
            protect = max(protect, make_len + 1)
    keep = []
    for i, t in enumerate(tokens):
        if i >= max(make_len, protect) and (t.lower().strip('.,') in TRIM_TOKENS or _is_listing_token(t)):
            break
        if i >= make_len + 1 and re.match(r'^\d{5,}$', t):
            break
        keep.append(t)
    # Model codes that collide with trim words ("Lexus LX 570"): keep the code
    # when a number follows it. A bare trim with nothing after ("Lincoln
    # Reserve") is not a model and is left out.
    if len(keep) == make_len and len(tokens) > make_len + 1 \
            and re.match(r'^\d{2,4}[a-zA-Z]{0,2}$', tokens[make_len + 1]) \
            and not _is_listing_token(tokens[make_len]):
        keep = tokens[:make_len + 2]
    while len(keep) > 2 and keep[-1].upper() == 'A':
        keep = keep[:-1]                           # "MDX A" (from "A-Spec")
    if len(keep) > 2 and keep[-1].lower() == 'series' and not keep[-2].isdigit():
        keep = keep[:-1]                           # "Grand Wagoneer Series II"
    # BMW "3 Series 330i" -> "3 Series"
    if len(keep) >= 4 and keep[2].lower() == 'series' and keep[1].isdigit():  # BMW
        keep = keep[:3]
    return ' '.join(keep) if keep else s

# Makes whose names are more than one word, so "make" can be split off the
# front of a normalized vehicle name correctly.
MULTIWORD_MAKES = [
    "MERCEDES BENZ", "LAND ROVER", "ALFA ROMEO", "ASTON MARTIN", "ROLLS ROYCE",
    "GENERAL MOTORS",
]

# Raw-slug make spellings -> the canonical form used for cross-source matching.
MAKE_ALIASES = {
    "MERCEDES BENZ": "MERCEDES-BENZ",
    "LAND ROVER": "LAND ROVER",
    "ALFA ROMEO": "ALFA ROMEO",
    "ROLLS ROYCE": "ROLLS-ROYCE",
    "ASTON MARTIN": "ASTON MARTIN",
    "CHEVY": "CHEVROLET",
    "VW": "VOLKSWAGEN",
    "MAZDA": "MAZDA",
    "GMC": "GMC",
    "BMW": "BMW",
}

def canonical_model(model_text):
    """
    Canonical model string for matching against Polk registrations and website
    page names: uppercase, single-spaced, and short alpha+numeric series
    hyphenated the way the industry writes them ("F 150" -> "F-150",
    "CX 5" -> "CX-5"). Longer words keep their space ("MODEL 3" stays).
    """
    s = re.sub(r'\s+', ' ', str(model_text or "")).strip().upper()
    if not s:
        return None
    s = re.sub(r'\b([A-Z]{1,2}) (\d{2,4}[A-Z]{0,2})\b', r'\1-\2', s)
    s = re.sub(r'\b([A-Z]{2}) (\d)\b', r'\1-\2', s)            # CX 5 -> CX-5
    s = re.sub(r'\b(CR|HR|BR|GR) ([A-Z])\b', r'\1-\2', s)        # CR V -> CR-V
    s = re.sub(r'\b([FE])(\d{3})(SD)?\b', r'\1-\2', s)     # F150 / F250SD -> F-150 / F-250
    s = re.sub(r'\b([FE]-\d{3}) SUPER DUTY\b', r'\1', s)  # F-250 SUPER DUTY -> F-250
    s = re.sub(r'\bSUPER DUTY ([FE]-\d{3})\b', r'\1', s)
    s = re.sub(r'\b(F-\d{3})SD\b', r'\1', s)          # F-250SD -> F-250 (all Super Duty)
    s = re.sub(r'\b(\d{4})HD\b', r'\1 HD', s)          # SILVERADO 2500HD -> 2500 HD
    s = re.sub(r'\b(\S+)(?: \1\b)+', r'\1', s)            # "F-250 F-250" -> "F-250"
    s = re.sub(r'\bF-(\d{3}) SD\b', r'F-\1', s)
    if not re.search(r'[A-Z0-9]', s.replace('-', '')):
        return None                                    # e.g. "MAZDA %2B" -> no model
    return s

def split_make_model(vehicle_name):
    """
    ('FORD', 'F-150', 'Ford F 150 Lariat 4Wd') from a report vehicle name.
    Uses normalize_model first so trims/drivetrain are already stripped.
    Returns (make, model, raw_normalized) with None where unknown.
    """
    raw = normalize_model(vehicle_name)
    up = re.sub(r'\s+', ' ', str(raw or "")).strip().upper()
    if not up:
        return (None, None, None)
    make = None
    for mw in MULTIWORD_MAKES:
        if up.startswith(mw + " ") or up == mw:
            make = mw
            up = up[len(mw):].strip()
            break
    if make is None:
        parts = up.split(" ", 1)
        make = parts[0]
        up = parts[1] if len(parts) > 1 else ""
    make = MAKE_ALIASES.get(make, make)
    return (make or None, canonical_model(up), raw or None)

# Engine change: names written one way whatever case the address gives them.
# One table for the vehicle name, the model tables and every app.
NAME_CASE = {
    'rav4': 'RAV4', 'wrx': 'WRX', 'brz': 'BRZ', 'ioniq': 'IONIQ', 'gle': 'GLE',
    'ineos': 'INEOS', 'infiniti': 'INFINITI', 'mini': 'MINI', 'bmw': 'BMW', 'gmc': 'GMC',
    'cr-v': 'CR-V', 'hr-v': 'HR-V', 'cx-30': 'CX-30', 'cx-5': 'CX-5', 'cx-50': 'CX-50',
    'cx-70': 'CX-70', 'cx-90': 'CX-90',
}
_PAIR_CASE = (
    (re.compile(r'(?i)\b(cr|hr) v\b'), lambda m: m.group(1).upper() + '-V'),
    (re.compile(r'(?i)\bcx (\d{1,2})\b'), lambda m: 'CX-' + m.group(1)),
)

def case_vehicle_name(name):
    """'2025 Honda Cr V' -> '2025 Honda CR-V', 'Subaru Wrx' -> 'Subaru WRX':
    the NAME_CASE spellings applied to a name, nothing else touched."""
    text = str(name or '')
    for pattern, fix in _PAIR_CASE:
        text = pattern.sub(fix, text)
    return ' '.join(NAME_CASE.get(t.lower(), t) for t in text.split(' '))

def display_model_name(vehicle_name):
    """Make + model for the aggregated model tables (dashboard, deck, PDF),
    from the same merge as the facts JSON: 'Ford F-250', 'Mercedes-Benz GLC 300',
    'Honda CR-V'. None when no real model decodes (row is left out)."""
    mk, md, _raw = split_make_model(vehicle_name)
    if not mk or not md:
        return None
    def _fmt(tok):
        if any(c.isdigit() for c in tok) or '-' in tok or len(tok) <= 3:
            return tok.upper()
        return tok.title()
    make = mk.title() if len(mk) > 3 else mk.upper()
    return case_vehicle_name(f"{make} {' '.join(_fmt(t) for t in md.split())}")

# Base MSRP used for the INEOS Grenadier (see estimate_value).
GRENADIER_MSRP = 71000

# What a vehicle whose model and make have no reference price is valued from
# (new: this figure; used: this figure depreciated by age like any other).
FALLBACK_PRICE = 35000

# --- THE VALUATION ENGINE ---
def estimate_value(row, _basis=False):
    """`_basis=True` (engine change) returns "model", "make" or "fallback":
    where the value comes from, instead of the value."""
    # Engine change: names may now carry a hyphen ("CR-V"); prices are matched
    # on the spaced form they always were, so no existing value moves.
    name = str(row['Vehicle Name']).lower().replace('-', ' ')
    vehicle_type = str(row['Type']).lower()
    MODEL_PRICES = {
        'f-150': 60000, 'f 150': 60000, 'f150': 60000, 'super duty': 80000,
        'ranger': 40000, 'maverick': 28000, 'bronco': 50000, 'explorer': 48000,
        'expedition': 70000, 'edge': 40000, 'escape': 32000, 'mustang': 45000,
        'mach-e': 55000, 'silverado': 55000, 'sierra': 62000, 'colorado': 38000,
        'tahoe': 72000, 'suburban': 78000, 'yukon': 78000, 'escalade': 110000,
        'corvette': 90000, 'camaro': 42000, 'blazer': 40000, 'equinox': 32000,
        'traverse': 42000, 'malibu': 28000, 'grand cherokee': 55000, 'wagoneer': 80000,
        'wrangler': 48000, 'gladiator': 50000, 'ram 1500': 60000, 'durango': 50000,
        'charger': 40000, 'challenger': 45000, 'pacifica': 45000, 'compass': 30000,
        'tundra': 58000, 'tacoma': 42000, '4runner': 50000, 'sequoia': 75000,
        'highlander': 45000, 'rav4': 35000, 'camry': 30000, 'corolla': 25000,
        'prius': 32000, 'sienna': 48000, 'pilot': 48000, 'passport': 42000,
        'cr-v': 36000, 'odyssey': 45000, 'civic': 28000, 'accord': 32000,
        '3 series': 50000, '5 series': 65000, 'x3': 55000, 'x5': 75000, 'x7': 90000,
        'c-class': 52000, 'e-class': 70000, 'gle': 75000, 'gls': 95000,
        'rx': 58000, 'nx': 48000, 'es': 48000, 'gx': 70000, 'lx': 100000,
        'gv80': 70000, 'gv70': 55000, 'telluride': 48000, 'palisade': 50000,
        'lyriq': 65000, 'optiq': 54000, 'ct4': 40000, 'ct5': 50000, 'xt4': 40000, 'xt5': 50000,
        'grenadier': GRENADIER_MSRP
    }
    BRAND_DEFAULTS = {
        'cadillac': 65000, 'mercedes': 70000, 'bmw': 65000, 'audi': 60000,
        'lexus': 60000, 'lincoln': 65000, 'land rover': 85000, 'porsche': 100000,
        'ford': 45000, 'chevrolet': 40000, 'gmc': 55000, 'ram': 55000,
        'jeep': 45000, 'dodge': 40000, 'toyota': 38000, 'honda': 35000,
        'nissan': 32000, 'hyundai': 30000, 'kia': 30000, 'subaru': 32000,
        'volkswagen': 32000, 'mazda': 32000, 'volvo': 55000
    }
    baseline = FALLBACK_PRICE
    found_model = False
    basis = "fallback"
    sorted_models = sorted(MODEL_PRICES.keys(), key=len, reverse=True)
    for model in sorted_models:
        if re.search(r'\b' + re.escape(model) + r'\b', name):
            baseline = MODEL_PRICES[model]
            found_model = True
            basis = "model"
            break
    if not found_model:
        for brand, price in BRAND_DEFAULTS.items():
            if brand in name:
                baseline = price
                basis = "make"
                break
    if _basis:
        return basis
    if 'new' in vehicle_type:
        return int(baseline)
    
    eastern = pytz.timezone('US/Eastern')
    year_match = re.search(r'\d{4}', name)
    year = int(year_match.group(0)) if year_match else 2025
    current_year = datetime.datetime.now(eastern).year + 1
    age = current_year - year
    if age <= 0:
        value = baseline
    else:
        value = baseline * 0.85
        for _ in range(age - 1):
            value = value * 0.90
    return int(value)

def fallback_priced(frame):
    """Engine change: a True/False Series, True where the row's vehicle has no
    reference price for its model or make and is valued from FALLBACK_PRICE.
    For the rep's notes and the facts file; the value itself is unchanged."""
    return frame.apply(lambda r: estimate_value(r, _basis=True) == "fallback", axis=1) \
        if len(frame) else frame.index.to_series().astype(bool)

UNPRICED_TIER = "Unpriced"

def get_price_tier(price):
    if price is None or price != price:
        return UNPRICED_TIER
    if price < 30000: return "Budget (<$30k)"
    if price < 60000: return "Core ($30k-$60k)"
    return "Premium ($60k+)"

# --- THE SCANNING HELPERS ---
def get_year(url):
    match = re.search(r'(?:^|[^0-9])((?:19|20)\d{2})(?:$|[^0-9])', str(url))
    return match.group(1) if match else None

# ISO 3779 VIN check-digit transliteration (position 9 validates the whole VIN).
_VIN_TRANS = {**{str(d): d for d in range(10)},
              **dict(zip("ABCDEFGHJKLMNPRSTUVWXYZ",
                         [1, 2, 3, 4, 5, 6, 7, 8, 1, 2, 3, 4, 5, 7, 9, 2, 3, 4, 5, 6, 7, 8, 9]))}
_VIN_WEIGHTS = [8, 7, 6, 5, 4, 3, 2, 10, 0, 9, 8, 7, 6, 5, 4, 3, 2]

def vin_check_digit_ok(vin):
    """True if the VIN satisfies the North American check digit (position 9)."""
    try:
        vin = str(vin).upper()
        if len(vin) != 17 or re.search(r'[IOQ]', vin):
            return False
        total = sum(_VIN_TRANS[c] * _VIN_WEIGHTS[i] for i, c in enumerate(vin))
        rem = total % 11
        return vin[8] == ("X" if rem == 10 else str(rem))
    except Exception:
        return False

def is_plausible_vin(candidate):
    """
    Guards against 17-char slices of hex page IDs (some dealer platforms use
    32-char GUIDs in VDP URLs, e.g. .../2024-Acura-MDX-Macon-0b4e...b630.htm).
    Such a slice looks VIN-shaped but is not a VIN, and treating it as one
    makes every vehicle look SOLD. Accept only if the candidate passes the
    check digit, or contains a letter that hex IDs cannot have (G-Z except
    I/O/Q). Real VINs satisfy at least one of these; GUID slices satisfy
    neither.
    """
    c = str(candidate).upper()
    if len(c) != 17 or re.search(r'[IOQ]', c) or not re.fullmatch(r'[A-HJ-NPR-Z0-9]{17}', c):
        return False
    if vin_check_digit_ok(c):
        return True
    return bool(re.search(r'[G-HJ-NP-Z]', c))   # non-hex letter => not a hex ID

def extract_vin(url):
    try:
        path = urlparse(str(url)).path.upper().strip('/')
        match = re.search(r'(?:^|[-/])([A-HJ-NPR-Z0-9]{17})(?:[-/\.]|$)', path)
        if match and is_plausible_vin(match.group(1)):
            return match.group(1)
        # Fallback: only standalone 17-char tokens, and only if they look like
        # real VINs. A slice out of a longer alphanumeric run (page GUID) is
        # NOT a VIN — grabbing it would cause false "SOLD" results, so we
        # return N/A and let the year-based logic handle it instead.
        for token in re.split(r'[^A-HJ-NPR-Z0-9]+', path):
            if len(token) == 17 and is_plausible_vin(token):
                return token
        return "N/A"
    except:
        return "N/A"

# Engine change: the address path says what a vehicle is. /new/ is new;
# these are pre-owned, whatever the model year.
_USED_SEGMENTS = {'used', 'certified', 'cpo', 'exotic-used', 'wholesale-used',
                  'pre-owned', 'preowned', 'certified-used', 'certified-pre-owned'}

def path_condition(url):
    """'New' or 'Used' when a path segment says so, else None."""
    try:
        u = str(url).strip().lower()
        path = urlparse(u if '://' in u else 'http://' + u).path
    except Exception:
        return None
    for seg in path.split('/'):
        if seg == 'new':
            return 'New'
        if seg in _USED_SEGMENTS:
            return 'Used'
    return None

def extract_type(url):
    by_path = path_condition(url)
    if by_path:
        return by_path
    u = str(url).lower()
    if 'used' in u and 'new' not in u: return 'Used'
    if 'new' in u and 'used' not in u: return 'New'
    if '/used' in u or '-used-' in u or '=used' in u or 'preowned' in u: return 'Used'
    if '/new' in u or '-new-' in u or '=new' in u: return 'New'
    return 'New' if re.search(r'202[5-7]', u) else 'Used'

_ID_TOKEN = re.compile(r'^[0-9a-f]{12,}$', re.I)
_PAGE_ID_END = re.compile(r'-[0-9a-f]{12,}(?:[.]html?)?/?$', re.I)

def _slug_tokens(url):
    """Lower-case tokens of a vehicle page's last path piece, the trailing
    page ID (and .htm) left off."""
    try:
        path = unquote(urlparse(str(url)).path).rstrip('/')
    except Exception:
        return []
    slug = re.sub(r'\.html?$', '', path.split('/')[-1], flags=re.I)
    toks = [t for t in re.split(r'[-+_ ]+', slug.lower()) if t]
    while toks and _ID_TOKEN.match(toks[-1]):
        toks.pop()
    return toks

def place_tokens(urls, min_pages=10, min_models=3, max_tokens=4):
    """Engine change: {domain: (tokens)} for sites that write their city (and
    state) into every vehicle address just before the page ID
    (".../2026-make-model-<city>-<st>-<id>.htm"). The tokens are whatever
    every vehicle page on the domain ends with; a site needs `min_pages`
    pages, and the word before those tokens must take `min_models` different
    values, so a one-model lot's model is never mistaken for a place."""
    by_dom = {}
    for u in urls:
        if not get_year(u) or not _PAGE_ID_END.search(str(u).split('?')[0].split('#')[0]):
            continue                       # only pages that end in a page ID
        toks = _slug_tokens(u)
        if toks:
            by_dom.setdefault(re.sub(r'^www\.', '', urlparse(str(u)).netloc.lower()), []).append(toks)
    out = {}
    for dom, rows in by_dom.items():
        if len(rows) < min_pages:
            continue
        tail = []
        for i in range(1, max_tokens + 1):
            last = {r[-i] if len(r) >= i else None for r in rows}
            if len(last) != 1 or None in last:
                break
            tok = last.pop()
            if not tok.isalpha():
                break
            tail.insert(0, tok)
        if not tail:
            continue
        before = {r[-len(tail) - 1] for r in rows if len(r) > len(tail)}
        if len(before) >= min_models:
            out[dom] = tuple(tail)
    return out

def clean_name_universal(url, places=()):
    """`places` (engine change): the site's own city/state tokens
    (place_tokens), dropped from the end of the name."""
    year = get_year(url)
    if not year: return "Unknown Vehicle"
    
    parsed = urlparse(str(url))
    path_str = parsed.path + (("?" + parsed.query) if parsed.query else "")
    path_str = unquote(path_str)          # "F%2B150" -> "F+150"
    
    brands = ['Jeep', 'Ford', 'Gmc', 'Toyota', 'Dodge', 'Ram', 'Chrysler', 'Chevrolet', 'Honda', 'Nissan', 'Hyundai', 'Kia', 'Bmw', 'Lexus', 'Volvo', 'Volkswagen', 'Subaru', 'Mazda', 'Mercedes', 'Audi', 'Cadillac', 'Buick', 'Acura', 'Infiniti', 'Lincoln', 'Land Rover', 'Jaguar', 'Porsche', 'Mini', 'Ineos']
    make = ""
    # Engine change: "Land-Rover" in an address is the make "Land Rover".
    hay = re.sub(r'[-_+]', ' ', path_str.lower())
    for b in brands:
        if b.lower() in path_str.lower() or (' ' in b and b.lower() in hay):
            make = b.title()
            break
            
    parts = path_str.split(str(year), 1)
    rest = parts[-1] if len(parts) > 1 else path_str
    
    rest = rest.replace('/', ' ').replace('-', ' ').replace('+', ' ').replace('.htm', '').replace('.html', '')
    tokens = rest.split()
    # Engine change: the page ID, then the site's own city/state, come off the end.
    while tokens and _ID_TOKEN.match(tokens[-1]):
        tokens.pop()
    places = [str(p).lower() for p in (places or ())]
    if places and [t.lower() for t in tokens[-len(places):]] == places:
        tokens = tokens[:-len(places)]
    
    junk = ['Baltimore', 'Ephrata', 'Md', 'Maryland', 'Heritage', 'Twin', 'Pine', 'Wholesale', 'New', 'Used', 'Preowned', 'Inventory', 'Parts', 'Service', 'Finance', 'Global', 'Incentives', 'Offers', 'Suv', 'Truck', 'Coupe', 'Sedan', 'Vehicle', 'Vehicles']
    clean_tokens = [t for t in tokens if not (len(t) > 10 and any(c.isdigit() for c in t)) and t.title() not in junk and t.title() != make]
    
    clean_tokens = [t for t in clean_tokens if t != str(year)]
    # Engine change: a make written again in front of the model
    # ("Land Rover Land Rover Range Rover") is dropped.
    make_words = make.lower().split()
    while len(make_words) > 1 and [t.lower() for t in clean_tokens[:len(make_words)]] == make_words:
        clean_tokens = clean_tokens[len(make_words):]
    
    name = f"{year} {make} {' '.join(clean_tokens)}".title().strip()
    return case_vehicle_name(re.sub(r' {2,}', ' ', name))
