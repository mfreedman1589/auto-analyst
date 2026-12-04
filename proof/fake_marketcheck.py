"""A deterministic stand-in for the MarketCheck API.

Each dealer domain gets a fixed inventory derived from the vehicle links in the
upload: a vehicle whose VIN (or, for links that carry a page ID instead of a
VIN, whose link) hashes under `active_pct` is listed, plus filler listings, so
the same question always gets the same answer. A page-ID vehicle is listed
under its own link with a made-up VIN, which is how the engine matches such
dealers. It understands
the parameters the engine sends: source, rows, start, vin, vins, year,
year_range, car_type, price_range.
"""
import hashlib
import re
import threading
from urllib.parse import urlparse, parse_qs

from cassette import json_response

_VIN_RE = re.compile(r'(?:^|[-/])([A-HJ-NPR-Z0-9]{17})(?:[-/.]|$)')
_YEAR_RE = re.compile(r'(?:^|[^0-9])((?:19|20)\d{2})(?:$|[^0-9])')
_ALPHABET = "ABCDEFGHJKLMNPRSTUVWXYZ0123456789"


def _h(text):
    return int(hashlib.sha1(text.encode("utf-8")).hexdigest(), 16)


def _filler_vin(domain, i):
    n = _h(f"{domain}#{i}")
    out = ["K"]                      # a letter no hex page ID has: reads as a VIN
    for _ in range(16):
        n, r = divmod(n, len(_ALPHABET))
        out.append(_ALPHABET[r])
    return "".join(out)


class FakeMarketCheck:
    def __init__(self, urls, active_pct=60, filler=40, big_domain=None, big_size=620):
        """urls: every page URL in the upload. big_domain: one domain padded past
        the page cap so the sliced-pull path runs."""
        self.calls = 0
        self.log = []
        self.lock = threading.Lock()
        self.inventory = {}
        by_dom = {}
        for u in urls:
            p = urlparse(str(u))
            dom = p.netloc.replace("www.", "").lower()
            if not dom:
                continue
            m = _VIN_RE.search(p.path.upper().strip("/"))
            if m:
                by_dom.setdefault(dom, {})[m.group(1)] = (str(u), m.group(1))
            elif _YEAR_RE.search(p.path):                 # a vehicle link with a page ID
                by_dom.setdefault(dom, {})[_filler_vin(dom, str(u))] = (str(u), str(u))
        for dom, vins in by_dom.items():
            listings = []
            for vin, (u, seed) in sorted(vins.items()):
                if _h(seed) % 100 >= active_pct:
                    continue
                y = _YEAR_RE.search(u)
                low = u.lower()
                listings.append({"vin": vin, "year": int(y.group(1)) if y else 2024,
                                 "car_type": "new" if "new" in low and "used" not in low else "used",
                                 "price": 15000 + _h(vin) % 70000, "vdp_url": u})
            n_fill = filler if dom != big_domain else max(filler, big_size - len(listings))
            for i in range(n_fill):
                v = _filler_vin(dom, i)
                listings.append({"vin": v, "year": 2016 + _h(v) % 12,
                                 "car_type": ("new", "used", "certified")[_h(v) % 3],
                                 "price": 12000 + _h(v) % 90000,
                                 "vdp_url": f"https://www.{dom}/inventory/{v}"})
            self.inventory[dom] = listings

    def is_marketcheck(self, request):
        return "api.marketcheck.com" in request.url

    def handle(self, request):
        q = {k: v[0] for k, v in parse_qs(urlparse(request.url).query).items()}
        with self.lock:
            self.calls += 1
            self.log.append({k: v for k, v in q.items() if k != "api_key"})
        rows = self.inventory.get(str(q.get("source", "")).replace("www.", "").lower(), [])
        if "vin" in q:
            rows = [r for r in rows if r["vin"] == q["vin"].upper()]
        if "vins" in q:
            want = set(q["vins"].upper().split(","))
            rows = [r for r in rows if r["vin"] in want]
        if "year" in q:
            years = {int(y) for y in q["year"].split(",")}
            rows = [r for r in rows if r["year"] in years]
        if "year_range" in q:
            lo, hi = (int(x) for x in q["year_range"].split("-"))
            rows = [r for r in rows if lo <= r["year"] <= hi]
        if "car_type" in q:
            rows = [r for r in rows if r["car_type"] == q["car_type"]]
        if "price_range" in q:
            lo, hi = (int(x) for x in q["price_range"].split("-"))
            rows = [r for r in rows if lo <= r["price"] <= hi]
        start = int(q.get("start", 0) or 0)
        n = int(q.get("rows", 10) or 10)
        return json_response(request, {"num_found": len(rows), "listings": rows[start:start + n]})
