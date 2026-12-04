"""The store the engine is GIVEN: the monthly MarketCheck call ledger and the
dealer-inventory cache. The engine never builds one from secrets.

Interface (duck-typed; see MarketCheckStore):

    calls_this_month() -> int
    record_calls(n, domain=None, app=None, job_id=None) -> None
    get_inventory(domain) -> record | None
    put_inventory(domain, record) -> None

An inventory record is plain JSON, one per dealer domain:

    {"active": {KEY: iso_timestamp}, "sold": {KEY: iso_timestamp},
     "complete_at": iso_timestamp | None, "vins": {"id:<page id>": VIN}}

KEY identifies a vehicle: its VIN, or "id:<page id>" for a dealer whose
vehicle links carry a page ID instead of a VIN (vehicle_key()).

A store only keeps and returns records. What a record MEANS (expiry, merging)
is decided here, by inventory_view() and merge_inventory(), so every store
behaves the same.
"""
import datetime
import threading
from typing import Protocol

import requests

class StoreError(Exception):
    """A store could not be read or written."""


class MarketCheckStore(Protocol):
    def calls_this_month(self) -> int:
        """MarketCheck calls recorded since 00:00 UTC on the 1st of this month,
        across every app and job that shares the ledger."""

    def record_calls(self, n, domain=None, app=None, job_id=None) -> None:
        """Add one ledger row for n calls just spent (n <= 0: do nothing)."""

    def get_inventory(self, domain):
        """The domain's inventory record, or None."""

    def put_inventory(self, domain, record) -> None:
        """Replace the domain's inventory record."""


def utcnow():
    return datetime.datetime.now(datetime.timezone.utc)


def _iso(dt):
    return dt.astimezone(datetime.timezone.utc).isoformat()


def _parse(ts):
    if not ts:
        return None
    if isinstance(ts, datetime.datetime):
        dt = ts
    else:
        try:
            dt = datetime.datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt


def _age_days(ts, now):
    dt = _parse(ts)
    if dt is None:
        return None
    return (now - dt).total_seconds() / 86400.0


def empty_record():
    return {"active": {}, "sold": {}, "complete_at": None, "vins": {}}


def _clean(record):
    record = record or {}
    return {"active": dict(record.get("active") or {}),
            "sold": dict(record.get("sold") or {}),
            "complete_at": record.get("complete_at") or None,
            "vins": dict(record.get("vins") or {})}


PAGE_ID_PREFIX = "id:"


def vehicle_key(vin, page_id=None):
    """The cache key for a vehicle: its VIN (upper case) when it has one,
    else "id:<page id>" (the page ID exactly as url_key() returns it)."""
    v = str(vin or "").upper().strip()
    if len(v) == 17 and v != "N/A":
        return v
    return f"{PAGE_ID_PREFIX}{page_id}" if page_id else ""


def _key(k):
    k = str(k).strip()
    return k if k.startswith(PAGE_ID_PREFIX) else k.upper()


def merge_inventory(record, active=(), sold=(), complete=False, now=None, page_vins=None):
    """
    Fold new knowledge into a record and return the new record.

    active / sold: vehicle keys just seen listed / confirmed absent.
    complete=True: `active` is the dealer's WHOLE live inventory. Every key the
    record held as active that is not in it has left the lot, so it becomes
    sold; the complete-pull clock restarts.
    page_vins: {"id:<page id>": VIN} learned for page-ID vehicles.
    The newest answer wins: a key is in exactly one of active / sold.
    """
    now = now or utcnow()
    stamp = _iso(now)
    rec = _clean(record)
    active = {_key(v) for v in active if v}
    sold = {_key(v) for v in sold if v} - active
    for k, v in (page_vins or {}).items():
        if k and v:
            rec["vins"][_key(k)] = str(v).upper().strip()
    if complete:
        for v in list(rec["active"]):
            if v not in active:
                del rec["active"][v]
                rec["sold"][v] = stamp
        rec["complete_at"] = stamp
    for v in active:
        rec["active"][v] = stamp
        rec["sold"].pop(v, None)
    for v in sold:
        rec["sold"][v] = stamp
        rec["active"].pop(v, None)
    return rec


def inventory_view(record, cache_days, now=None):
    """
    What a record is worth right now, in the shape the scan uses:
    {"active": set, "absent": set, "complete": bool, "age": 0.0, "vins": dict},
    or None when it holds nothing usable.

    Expiry: a vehicle confirmed SOLD/absent never expires. A vehicle last seen
    ACTIVE, and the complete-pull marker, are trusted for cache_days only.
    cache_days <= 0 turns the cache off.
    """
    if not record or not cache_days or cache_days <= 0:
        return None
    now = now or utcnow()
    rec = _clean(record)

    def fresh(ts):
        age = _age_days(ts, now)
        return age is not None and 0 <= age <= cache_days

    active = {v for v, ts in rec["active"].items() if fresh(ts)}
    absent = set(rec["sold"]) - active
    complete = fresh(rec["complete_at"])
    if not active and not absent and not complete:
        return None
    return {"active": active, "absent": absent, "complete": complete, "age": 0.0,
            "vins": rec["vins"]}


def _month_start(now=None):
    now = (now or utcnow()).astimezone(datetime.timezone.utc)
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


class InMemoryStore:
    """Process-memory store, for tests and as a fallback. `clock` (a callable
    returning an aware datetime) lets a test move time."""

    def __init__(self, clock=None):
        self._clock = clock or utcnow
        self._lock = threading.Lock()
        self.ledger = []        # [{"called_at", "app", "domain", "calls", "job_id"}]
        self.inventory = {}     # domain -> record

    def calls_this_month(self):
        start = _month_start(self._clock())
        with self._lock:
            return sum(int(r["calls"]) for r in self.ledger if r["called_at"] >= start)

    def record_calls(self, n, domain=None, app=None, job_id=None):
        n = int(n or 0)
        if n <= 0:
            return
        with self._lock:
            self.ledger.append({"called_at": self._clock(), "app": app, "domain": domain,
                                "calls": n, "job_id": job_id})

    def get_inventory(self, domain):
        with self._lock:
            rec = self.inventory.get(domain)
            return _clean(rec) if rec is not None else None

    def put_inventory(self, domain, record):
        with self._lock:
            self.inventory[domain] = _clean(record)


class PostgrestStore:
    """
    The same store on Supabase, over its REST API (PostgREST) with plain
    `requests`. Tables: marketcheck_calls, marketcheck_inventory_cache (SQL in
    this package's README). Use the service-role key: both tables have row
    level security on and no policies.

    Every failure raises StoreError. run_scan treats an unreadable ledger as
    "do not spend" and an unreadable/unwritable cache as "no cache".
    """

    LEDGER = "marketcheck_calls"
    CACHE = "marketcheck_inventory_cache"

    def __init__(self, url, service_key, timeout=15, session=None):
        self._base = str(url).rstrip("/") + "/rest/v1/"
        self._headers = {"apikey": service_key, "Authorization": f"Bearer {service_key}",
                         "Content-Type": "application/json"}
        self._timeout = timeout
        self._session = session or requests

    def _request(self, method, table, params=None, json=None, prefer=None):
        headers = dict(self._headers)
        if prefer:
            headers["Prefer"] = prefer
        try:
            r = self._session.request(method, self._base + table, params=params, json=json,
                                      headers=headers, timeout=self._timeout)
        except Exception as e:
            raise StoreError(f"{table}: {type(e).__name__}") from None
        if r.status_code >= 300:
            raise StoreError(f"{table}: HTTP {r.status_code}: {str(r.text)[:200]}")
        return r

    def calls_this_month(self):
        start = _month_start().strftime("%Y-%m-%dT%H:%M:%SZ")
        total, offset, page = 0, 0, 1000
        while True:
            r = self._request("GET", self.LEDGER, params={
                "select": "calls", "called_at": f"gte.{start}", "order": "called_at.asc,id.asc",
                "limit": str(page), "offset": str(offset)})
            try:
                rows = r.json()
            except Exception:
                raise StoreError(f"{self.LEDGER}: unreadable response") from None
            total += sum(int(row.get("calls") or 0) for row in rows)
            if len(rows) < page:
                return total
            offset += page

    def record_calls(self, n, domain=None, app=None, job_id=None):
        n = int(n or 0)
        if n <= 0:
            return
        self._request("POST", self.LEDGER, prefer="return=minimal",
                      json={"app": app, "domain": domain, "calls": n,
                            "job_id": str(job_id) if job_id is not None else None})

    def get_inventory(self, domain):
        r = self._request("GET", self.CACHE, params={
            "select": "active,sold,complete_at,vins", "domain": f"eq.{domain}", "limit": "1"})
        try:
            rows = r.json()
        except Exception:
            raise StoreError(f"{self.CACHE}: unreadable response") from None
        return _clean(rows[0]) if rows else None

    def put_inventory(self, domain, record):
        rec = _clean(record)
        self._request("POST", self.CACHE, params={"on_conflict": "domain"},
                      prefer="resolution=merge-duplicates,return=minimal",
                      json={"domain": domain, "active": rec["active"], "sold": rec["sold"],
                            "complete_at": rec["complete_at"], "vins": rec["vins"],
                            "updated_at": _iso(utcnow())})


_SHARED_MEMORY_STORE = None
_SHARED_LOCK = threading.Lock()


def shared_memory_store():
    """One InMemoryStore for the whole process: the fallback when no real store
    is configured. It lasts until the process restarts."""
    global _SHARED_MEMORY_STORE
    with _SHARED_LOCK:
        if _SHARED_MEMORY_STORE is None:
            _SHARED_MEMORY_STORE = InMemoryStore()
        return _SHARED_MEMORY_STORE
