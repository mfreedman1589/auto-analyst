"""Vehicle counts for a group and its stores, from a scan's vehicle pages.

Engine addition (not moved from app.py). One set of rules for every app:

  * A vehicle is its key (VIN, or listing ID - see pages.vehicle_keys); a
    page with no key is its own vehicle.
  * A keyed vehicle is sold only when no site still lists it.
  * The group counts each vehicle once, across store sites only.
  * A store counts every vehicle viewed on its own site(s), so store rows can
    add up to more than the group; `stores_exceed_group` says when they do.
  * A group site shows vehicles viewed and never a sold figure.
  * Optionally, a site where every vehicle page reads sold failed its check:
    no figures, out of the group, named in `failed`.
"""
import pandas as pd

from .dealers import _dealer_domain
from .pages import (is_research_page, listing_id, model_landing_mask, vehicle_keys,
                    _VIN_SHAPE)
from .vehicles import extract_type

LISTING_KEY_PREFIX = "LID:"


def page_state(status):
    """"S" sold, "A" still listed, "E" not read."""
    text = str(status or "")
    return "S" if text.startswith("SOLD") else "A" if text.startswith("Available") else "E"


def vehicle_pages(frame, model_of=None, with_label=False):
    """A scan frame's vehicle pages as compact rows,
    [domain, key, state, type, model, visits]: key "" when the page has none,
    type "N" new or "U" used. Reads what each page IS ('Traffic Category'
    when the frame has been de-duplicated), so no copy is lost; research and
    model-landing pages are not vehicles. `model_of(url)` names the model;
    `with_label` appends the frame's row label as a seventh item."""
    if frame is None or len(frame) == 0:
        return []
    col = 'Traffic Category' if 'Traffic Category' in frame.columns else 'Category'
    rows = frame[frame[col].astype(str).str.contains('VDP', na=False)]
    if rows.empty:
        return []
    research = (rows['Page Url'].map(is_research_page) | model_landing_mask(rows)
                | rows['Page Url'].astype(str).str.lower().str.contains('offerdetail', regex=False))
    rows = rows[~research]
    keys = vehicle_keys(rows)
    statuses = rows['Sold_Status'] if 'Sold_Status' in rows.columns else [None] * len(rows)
    visits = pd.to_numeric(rows['Attributed Unique Visitors'], errors='coerce').fillna(0)
    out = []
    for label, url, key, status, n in zip(rows.index, rows['Page Url'], keys, statuses, visits):
        out.append([_dealer_domain(url), key if isinstance(key, str) else "", page_state(status),
                    "N" if extract_type(url) == "New" else "U",
                    model_of(url) if model_of else "", int(n)] + ([label] if with_label else []))
    return out


def _figures(vehicles, skip_model=None):
    """Counts for a list of (type, model, sold, has_vin, read) vehicles."""
    out = {"viewed": len(vehicles), "sold": 0, "new_viewed": 0, "new_sold": 0,
           "used_viewed": 0, "used_sold": 0, "no_vin": 0, "unread": 0}
    models = {}
    for kind, model, sold, has_vin, read in vehicles:
        word = "new" if kind == "N" else "used"
        out[f"{word}_viewed"] += 1
        out["no_vin"] += 0 if has_vin else 1
        out["unread"] += 0 if read else 1
        if sold:
            out["sold"] += 1
            out[f"{word}_sold"] += 1
        if model and not (skip_model and skip_model(model)):
            entry = models.setdefault(model, [0, 0])
            entry[0] += 1
            entry[1] += int(sold)
    out["models"] = [{"model": m, "viewed": v, "sold": sd} for m, (v, sd) in
                     sorted(models.items(), key=lambda kv: (-kv[1][1], -kv[1][0], kv[0]))]
    return out


def _status_sets(pages):
    """(keys some site still lists, keys some site could read)."""
    return ({p[1] for p in pages if p[1] and p[2] == "A"},
            {p[1] for p in pages if p[1] and p[2] != "E"})


def _pick(rows, listed, read):
    """One entry per vehicle among `rows`, most-visited page first:
    (type, model, sold, has_vin, read, page row). The one place that decides
    which page stands for a vehicle and whether it is sold."""
    seen, out = set(), []
    for row in sorted(rows, key=lambda r: -r[5]):
        _dom, key, state, kind, model = row[:5]
        if key:
            if key in seen:
                continue
            seen.add(key)
            out.append((kind, model, key in read and key not in listed,
                        not key.startswith(LISTING_KEY_PREFIX), key in read, row))
        else:
            out.append((kind, model, state == "S", False, state != "E", row))
    return out


def count_vehicles(pages, store_sites, group_sites=(), failed_min_pages=None, skip_model=None):
    """Group and store figures from `vehicle_pages` rows.

    `store_sites` is {domain: store key} (several domains may share a key);
    `group_sites` the group's own site(s). A site in neither is counted
    nowhere. `failed_min_pages`: a site with at least this many vehicle pages
    where every one reads sold is left out (None = no such rule).
    `skip_model(model)` leaves a model name out of the model lists.

    Returns {"group": figures, "stores": {key: figures}, "group_sites":
    {domain: {"viewed", "models"}}, "failed": [domain], "store_sum":
    {"viewed", "sold"}, "stores_exceed_group": bool}."""
    pages = [list(p) for p in pages or []]
    group_sites = set(group_sites or ())
    by_domain = {}
    for page in pages:
        by_domain.setdefault(page[0], []).append(page)
    failed = [] if failed_min_pages is None else sorted(
        d for d, rows in by_domain.items()
        if len(rows) >= failed_min_pages and all(r[2] == "S" for r in rows))
    trusted = [p for p in pages if p[0] not in failed]
    listed, read = _status_sets(trusted)

    def vehicles(rows):
        return [v[:5] for v in _pick(rows, listed, read)]

    stores = {}
    for domain, key in (store_sites or {}).items():
        if domain in by_domain and domain not in failed and domain not in group_sites:
            stores.setdefault(key, []).extend(by_domain[domain])
    store_figures = {key: _figures(vehicles(rows), skip_model) for key, rows in stores.items()}
    group = _figures(vehicles([p for rows in stores.values() for p in rows]), skip_model)
    sites = {}
    for domain in group_sites:
        if domain in by_domain:
            figures = _figures(vehicles(by_domain[domain]), skip_model)
            sites[domain] = {"viewed": figures["viewed"],
                             "models": [{"model": m["model"], "viewed": m["viewed"]}
                                        for m in sorted(figures["models"],
                                                        key=lambda m: -m["viewed"])]}
    store_sum = {"viewed": sum(f["viewed"] for f in store_figures.values()),
                 "sold": sum(f["sold"] for f in store_figures.values())}
    return {"group": group, "stores": store_figures, "group_sites": sites, "failed": failed,
            "store_sum": store_sum,
            "stores_exceed_group": (store_sum["viewed"] > group["viewed"]
                                    or store_sum["sold"] > group["sold"])}


def store_frame(frame, store_col='Dealer'):
    """The scan's vehicles as each store sees them, for store tables that
    need more than counts (values, lists): one row per store and vehicle, the
    store's most-visited page of it, with 'Category' what the page is and
    'Is Sold' by the group rule (sold only when no site still lists it). The
    same choice `count_vehicles` makes, so the two always agree. A store is
    the frame's `store_col` value (the page's site when there is none)."""
    if frame is None or len(frame) == 0:
        return frame
    pages = vehicle_pages(frame, with_label=True)
    if store_col in frame.columns:
        store_of = frame[store_col].to_dict()
        for p in pages:
            p[0] = store_of.get(p[6], p[0])
    listed, read = _status_sets(pages)
    by_store = {}
    for p in pages:
        by_store.setdefault(p[0], []).append(p)
    labels, sold = [], []
    for store in sorted(by_store, key=str):
        for v in _pick(by_store[store], listed, read):
            labels.append(v[5][6])
            sold.append(bool(v[2]))
    out = frame.loc[labels].copy()
    if 'Traffic Category' in out.columns:
        out['Category'] = out['Traffic Category']
    out['Is Sold'] = sold
    return out


def unconfirmed_404_sites(sold_rows):
    """Stores where more than half of the sold vehicles are listing-ID pages
    that were not found and never showed a VIN: the sale rests on "page not
    found" alone, so it is worth a spot check. Only listing-ID pages count;
    other sites are left to the scan's own sanity guard. A flag for the app to
    show as it chooses; it changes no figure.

    Returns [{"dealer", "not_found_no_vin", "sold"}], in dealer order."""
    out = []
    if sold_rows is None or len(sold_rows) == 0 or 'Sold_Status' not in sold_rows.columns:
        return out
    vin = sold_rows['VIN'].astype(str).str.upper().str.strip() if 'VIN' in sold_rows.columns \
        else pd.Series('', index=sold_rows.index)
    bare = (sold_rows['Sold_Status'].astype(str).str.startswith('SOLD (404')
            & ~vin.str.match(_VIN_SHAPE) & sold_rows['Page Url'].map(listing_id).notna())
    by = sold_rows['Dealer'] if 'Dealer' in sold_rows.columns \
        else sold_rows['Page Url'].map(_dealer_domain)
    for dealer, grp in sold_rows.groupby(by, sort=True):
        n, k = len(grp), int(bare[grp.index].sum())
        if n and k / n > 0.5:
            out.append({"dealer": str(dealer), "not_found_no_vin": k, "sold": n})
    return out
