"""The store: ledger, inventory cache semantics, and the scan's use of both."""
import datetime

import pytest

from conftest import FakeMarketCheck, FakeSession, FORD, eng, mc_config, rows_for, vdp, vin
from auto_analyst_engine.store import (inventory_view, merge_inventory, vehicle_key, PostgrestStore,
                                       StoreError)

T0 = datetime.datetime(2026, 11, 10, 12, 0, tzinfo=datetime.timezone.utc)
DAY = datetime.timedelta(days=1)
SOLD = "SOLD (Not in Market Inventory)"


# ---------------- record semantics ----------------
def test_sold_never_expires_active_does():
    rec = merge_inventory(None, active=["A" * 17], sold=["B" * 17], now=T0)
    v = inventory_view(rec, 7, T0 + 6 * DAY)
    assert v["active"] == {"A" * 17} and v["absent"] == {"B" * 17} and not v["complete"]
    v = inventory_view(rec, 7, T0 + 400 * DAY)
    assert v["active"] == set() and v["absent"] == {"B" * 17}


def test_complete_pull_marker_expires_and_moves_missing_vehicles_to_sold():
    rec = merge_inventory(None, active=["A" * 17, "C" * 17], now=T0)
    rec = merge_inventory(rec, active=["A" * 17], complete=True, now=T0 + DAY)
    assert set(rec["sold"]) == {"C" * 17}                 # was listed, gone from a full pull
    assert inventory_view(rec, 7, T0 + 2 * DAY)["complete"] is True
    late = inventory_view(rec, 7, T0 + 30 * DAY)
    assert late["complete"] is False and late["absent"] == {"C" * 17} and late["active"] == set()


def test_newest_answer_wins_and_cache_days_zero_is_off():
    rec = merge_inventory(None, sold=["A" * 17], now=T0)
    rec = merge_inventory(rec, active=["A" * 17], now=T0 + DAY)
    assert "A" * 17 in rec["active"] and "A" * 17 not in rec["sold"]
    assert inventory_view(rec, 0, T0 + DAY) is None
    assert inventory_view(None, 7, T0) is None


def test_vehicle_keys():
    assert vehicle_key("1hgtestvh00000001") == "1HGTESTVH00000001"
    assert vehicle_key("N/A", "0b4e4a42ac184abdfb3c758d6119b630") == "id:0b4e4a42ac184abdfb3c758d6119b630"
    assert vehicle_key("N/A") == ""
    rec = merge_inventory(None, active=["id:AbC"], page_vins={"id:AbC": "1hgtestvh00000001"}, now=T0)
    assert rec["active"] == {"id:AbC": rec["active"]["id:AbC"]}          # a page ID keeps its case
    assert inventory_view(rec, 7, T0)["vins"] == {"id:AbC": "1HGTESTVH00000001"}


def test_memory_ledger_counts_this_month_only():
    now = [T0]
    s = eng.InMemoryStore(clock=lambda: now[0])
    s.record_calls(5, domain=FORD, app="t", job_id="j1")
    s.record_calls(0)
    assert s.calls_this_month() == 5 and len(s.ledger) == 1
    now[0] = T0 + 30 * DAY                                 # next month
    assert s.calls_this_month() == 0
    s.record_calls(2)
    assert s.calls_this_month() == 2


# ---------------- the scan against one store ----------------
N = 30


def blocked_site(n=N):
    urls = [vdp(FORD, i) for i in range(n)]
    return urls, FakeMarketCheck(urls, filler=40)


def run(urls, fake, store, clock=None, **kw):
    eng.new_state()
    cfg = kw.pop("config", None) or mc_config()
    s = FakeSession(blocked={FORD}, marketcheck=fake)
    return eng.run_scan(rows_for(urls), config=cfg, store=store, session_factory=lambda: s,
                        clock=clock, app="tests", job_id="job-1", **kw)


def expected(fake, urls):
    live = {l["vin"] for l in fake.inventory[FORD]}
    return {u: ("Available" if eng.extract_vin(u) in live else SOLD) for u in urls}


def test_second_run_makes_zero_calls():
    urls, fake = blocked_site()
    store = eng.InMemoryStore()
    r1 = run(urls, fake, store)
    calls = fake.calls
    assert calls > 0 and r1.summary.marketcheck.calls_used == calls == store.calls_this_month()
    assert {u: r1.page_results[u] for u in urls} == expected(fake, urls)
    assert store.ledger[0]["app"] == "tests" and store.ledger[0]["domain"] == FORD
    r2 = run(urls, fake, store)
    assert fake.calls == calls                              # nothing spent
    assert r2.summary.marketcheck.calls_used == 0 and r2.summary.marketcheck.cache_hits == N
    assert {u: r2.page_results[u] for u in urls} == expected(fake, urls)


def test_budget_stop_keeps_what_was_learned_per_vehicle():
    urls, fake = blocked_site()
    store = eng.InMemoryStore()
    r1 = run(urls, fake, store, config=mc_config(budget=11, auto_continue=0),
             marketcheck_routes={FORD: "vehicles"})
    m1 = r1.summary.marketcheck
    assert m1.budget_stop and m1.calls_used == 11 and m1.resolved == 10     # 1 probe + 10 vehicles
    rec = store.get_inventory(FORD)
    assert len(rec["active"]) + len(rec["sold"]) == 10
    r2 = run(urls, fake, store, marketcheck_routes={FORD: "vehicles"})
    m2 = r2.summary.marketcheck
    assert m2.cache_hits == 10 and m2.calls_used == 1 + (N - 10)            # only the unknown 20
    assert store.calls_this_month() == 11 + 21 == fake.calls
    assert {u: r2.page_results[u] for u in urls} == expected(fake, urls)


def test_interrupted_store_pull_keeps_the_listings_it_saw():
    urls, fake = blocked_site()
    store = eng.InMemoryStore()
    r1 = run(urls, fake, store, config=mc_config(budget=4, auto_continue=0))
    assert r1.summary.marketcheck.budget_stop and r1.summary.marketcheck.resolved == 0
    rec = store.get_inventory(FORD)
    assert len(rec["active"]) == 30 and rec["complete_at"] is None          # 3 pages of 10
    r2 = run(urls, fake, store)
    assert store.get_inventory(FORD)["complete_at"] is not None
    assert {u: r2.page_results[u] for u in urls} == expected(fake, urls)


def test_sold_is_served_after_cache_days_and_active_is_rechecked():
    urls, fake = blocked_site()
    now = [T0]
    clock = lambda: now[0]
    store = eng.InMemoryStore(clock=clock)
    run(urls, fake, store, clock=clock)
    want = expected(fake, urls)
    n_sold = sum(1 for s in want.values() if s == SOLD)
    n_active = N - n_sold
    assert n_sold and n_active
    before = fake.calls
    now[0] = T0 + 8 * DAY                                    # past cache_days=7
    r = run(urls, fake, store, clock=clock, marketcheck_routes={FORD: "vehicles"})
    m = r.summary.marketcheck
    assert m.cache_hits == n_sold                            # sold: still served, no expiry
    assert fake.calls - before == 1 + n_active               # active: each looked up again
    assert {u: r.page_results[u] for u in urls} == want


def page_id_url(i):
    import hashlib
    return (f"https://www.{FORD}/inventory/2024-Ford-Escape-Springfield-"
            f"{hashlib.md5(str(i).encode()).hexdigest()}.htm")


def test_page_id_dealer_is_remembered_too():
    """A dealer whose links carry a page ID instead of a VIN is matched by link.
    The second run must cost nothing and give the same statuses and VINs."""
    urls = [page_id_url(i) for i in range(N)]
    assert eng.extract_vin(urls[0]) == "N/A"
    fake = FakeMarketCheck(urls, filler=20)
    store = eng.InMemoryStore()
    r1 = run(urls, fake, store)
    calls = fake.calls
    st1 = dict(zip(r1.df["Page Url"], r1.df["Sold_Status"]))
    n_avail = sum(1 for v in st1.values() if v == "Available")
    assert calls > 0 and 0 < n_avail < N and SOLD in st1.values()
    vin1 = dict(zip(r1.df["Page Url"], r1.df["VIN"]))
    assert sum(1 for v in vin1.values() if v != "N/A") == n_avail      # VINs came from the listings
    rec = store.get_inventory(FORD)
    assert rec["complete_at"] and len(rec["vins"]) >= n_avail
    r2 = run(urls, fake, store)
    assert fake.calls == calls and r2.summary.marketcheck.cache_hits == N
    assert dict(zip(r2.df["Page Url"], r2.df["Sold_Status"])) == st1
    assert dict(zip(r2.df["Page Url"], r2.df["VIN"])) == vin1
    assert r1.summary.blocked_vehicles[FORD][0].startswith("id:")


def test_page_id_answers_from_a_sliced_pull_are_not_remembered():
    """Over the page cap the store is pulled in slices and matched by VIN, which
    can never match a page-ID link. Those answers must not be cached as sold."""
    urls = [page_id_url(i) for i in range(N)]
    fake = FakeMarketCheck(urls, filler=20, big_domain=FORD, big_size=620)
    store = eng.InMemoryStore()
    run(urls, fake, store)
    rec = store.get_inventory(FORD) or {"sold": {}, "active": {}}
    assert not [k for k in list(rec["sold"]) + list(rec["active"]) if k.startswith("id:")]


def test_never_spends_past_the_monthly_cap_but_still_serves_the_cache():
    urls, fake = blocked_site()
    store = eng.InMemoryStore()
    store.record_calls(448)
    r = run(urls, fake, store, config=mc_config(monthly_cap=450))
    assert r.summary.marketcheck.monthly_stop and fake.calls == 2
    assert store.calls_this_month() == 450
    r = run(urls, fake, store, config=mc_config(monthly_cap=450))
    assert fake.calls == 2 and r.summary.marketcheck.calls_used == 0
    # a vehicle already in the cache is answered even with the cap reached
    store.put_inventory(FORD, merge_inventory(None, sold=[vin(0)]))
    r = run(urls, fake, store, config=mc_config(monthly_cap=450))
    assert r.page_results[urls[0]] == SOLD and fake.calls == 2 and r.summary.marketcheck.cache_hits == 1


def test_marketcheck_domains_empty_set_never_spends():
    urls, fake = blocked_site()
    r = run(urls, fake, eng.InMemoryStore(), marketcheck_domains=set())
    assert fake.calls == 0 and r.summary.marketcheck.status == "not_selected"
    assert r.summary.blocked_domains == {FORD: N}
    assert r.summary.blocked_vehicles[FORD][0] == vin(0)
    r = run(urls, fake, eng.InMemoryStore(), marketcheck_domains={"www." + FORD})
    assert fake.calls > 0 and r.summary.marketcheck.status == "ran"


def test_no_key_and_unreadable_ledger_spend_nothing():
    urls, fake = blocked_site()
    r = run(urls, fake, eng.InMemoryStore(), config=eng.EngineConfig())
    assert r.summary.marketcheck.status == "no_key" and fake.calls == 0

    class Broken(eng.InMemoryStore):
        def calls_this_month(self):
            raise StoreError("down")
    r = run(urls, fake, Broken())
    assert r.summary.marketcheck.status == "ledger_unavailable" and fake.calls == 0


# ---------------- PostgrestStore, against a fake HTTP layer ----------------
class Http:
    def __init__(self, answers):
        self.answers, self.sent = list(answers), []

    def request(self, method, url, params=None, json=None, headers=None, timeout=None):
        self.sent.append({"method": method, "url": url, "params": params, "json": json,
                          "headers": headers})
        status, body = self.answers.pop(0)
        return type("R", (), {"status_code": status, "text": str(body),
                              "json": staticmethod(lambda: body)})()


def test_postgrest_ledger_pages_and_sums():
    http = Http([(200, [{"calls": 1}] * 1000), (200, [{"calls": 2}] * 3)])
    s = PostgrestStore("https://example.test/", "svc", session=http)
    assert s.calls_this_month() == 1006
    first = http.sent[0]
    assert first["url"] == "https://example.test/rest/v1/marketcheck_calls"
    assert first["params"]["called_at"].startswith("gte.") and first["params"]["offset"] == "0"
    assert http.sent[1]["params"]["offset"] == "1000"
    assert first["headers"]["apikey"] == "svc" and first["headers"]["Authorization"] == "Bearer svc"


def test_postgrest_writes_and_reads():
    http = Http([(201, ""), (200, [{"active": {"A" * 17: "2026-11-10T12:00:00+00:00"}, "sold": None,
                                    "complete_at": None}]), (201, ""), (200, [])])
    s = PostgrestStore("https://example.test", "svc", session=http)
    s.record_calls(3, domain=FORD, app="a", job_id=7)
    assert http.sent[0]["json"] == {"app": "a", "domain": FORD, "calls": 3, "job_id": "7"}
    rec = s.get_inventory(FORD)
    assert rec == {"active": {"A" * 17: "2026-11-10T12:00:00+00:00"}, "sold": {}, "complete_at": None,
                   "vins": {}}
    assert http.sent[1]["params"]["domain"] == f"eq.{FORD}"
    assert http.sent[1]["params"]["select"] == "active,sold,complete_at,vins"
    s.put_inventory(FORD, rec)
    put = http.sent[2]
    assert put["method"] == "POST" and put["params"] == {"on_conflict": "domain"}
    assert "resolution=merge-duplicates" in put["headers"]["Prefer"]
    assert put["json"]["domain"] == FORD and put["json"]["active"] == rec["active"]
    assert s.get_inventory("nobody.test") is None
    s.record_calls(0)
    assert len(http.sent) == 4


def test_postgrest_failure_raises_store_error():
    s = PostgrestStore("https://example.test", "svc", session=Http([(500, "nope")]))
    with pytest.raises(StoreError):
        s.calls_this_month()
