"""estimate_marketcheck: both routes costed, the cheaper one chosen."""
from conftest import FORD, MOTORS, FakeMarketCheck, eng, vin
from auto_analyst_engine.store import merge_inventory

CFG = eng.EngineConfig(marketcheck_key="k")          # page_size 10, cap 500, monthly 450, budget 75


def test_pull_wins_when_the_store_is_small():
    est = eng.estimate_marketcheck({FORD: 120}, CFG, eng.InMemoryStore(), listing_counts={FORD: 85})
    e = est["stores"][FORD]
    assert (e["vehicle_calls"], e["pull_calls"], e["route"], e["calls"]) == (120, 9, "pull", 9)
    assert est["routes"] == {FORD: "pull"}
    assert est["probe_calls"] == 1 and est["total_calls"] == 10


def test_vehicles_win_when_few_were_viewed():
    est = eng.estimate_marketcheck({FORD: 12}, CFG, eng.InMemoryStore(), listing_counts={FORD: 480})
    e = est["stores"][FORD]
    assert (e["vehicle_calls"], e["pull_calls"], e["route"], e["calls"]) == (12, 48, "vehicles", 12)


def test_unknown_listing_count_is_reported_with_its_probe_cost():
    est = eng.estimate_marketcheck({FORD: 40}, CFG, eng.InMemoryStore())
    e = est["stores"][FORD]
    assert e["pull_unknown"] and e["pull_calls"] is None and e["pull_probe_calls"] == 1
    assert e["route"] == "vehicles" and e["calls"] == 40


def test_cached_vehicles_are_not_charged():
    store = eng.InMemoryStore()
    store.put_inventory(FORD, merge_inventory(None, active=[vin(1)], sold=[vin(2), vin(3)]))
    vins = [vin(i) for i in range(1, 11)]
    est = eng.estimate_marketcheck({FORD: vins}, CFG, store, listing_counts={FORD: 300})
    e = est["stores"][FORD]
    assert (e["viewed"], e["cached"], e["to_look_up"], e["vehicle_calls"]) == (10, 3, 7, 7)
    assert e["route"] == "vehicles" and e["calls"] == 7


def test_a_fresh_complete_pull_costs_nothing():
    store = eng.InMemoryStore()
    store.put_inventory(FORD, merge_inventory(None, active=[vin(1)], complete=True))
    est = eng.estimate_marketcheck({FORD: [vin(i) for i in range(50)]}, CFG, store)
    assert est["stores"][FORD]["route"] == "cached" and est["total_calls"] == 0
    assert est["probe_calls"] == 0 and est["routes"] == {}


def test_page_id_links_need_a_pull_and_over_cap_stores_do_not_get_one():
    ids = [f"id:{i:032x}" for i in range(30)] + [vin(1)]
    est = eng.estimate_marketcheck({FORD: ids, MOTORS: 20}, CFG, eng.InMemoryStore(),
                                   listing_counts={FORD: 400, MOTORS: 900})
    f, m = est["stores"][FORD], est["stores"][MOTORS]
    assert f["no_vin"] == 30 and f["vehicle_calls"] == 1 and f["route"] == "pull" and f["calls"] == 40
    assert m["pull_over_cap"] and m["pull_calls"] is None and m["route"] == "vehicles"


def test_cached_page_ids_are_not_charged():
    store = eng.InMemoryStore()
    ids = [f"id:{i:032x}" for i in range(10)]
    store.put_inventory(FORD, merge_inventory(None, active=ids[:4], sold=ids[4:6]))
    est = eng.estimate_marketcheck({FORD: ids}, CFG, store, listing_counts={FORD: 55})
    e = est["stores"][FORD]
    assert (e["cached"], e["to_look_up"], e["no_vin"], e["route"], e["calls"]) == (6, 4, 4, "pull", 6)


def test_page_id_dealer_with_unknown_size_has_no_per_vehicle_route():
    ids = [f"id:{i:032x}" for i in range(25)]
    est = eng.estimate_marketcheck({FORD: ids, MOTORS: 5}, CFG, eng.InMemoryStore())
    f = est["stores"][FORD]
    assert f["route"] == "pull" and f["calls"] is None and f["pull_probe_calls"] == 1
    assert est["unknown_cost_stores"] == [FORD] and est["routes"][FORD] == "pull"
    assert est["total_calls"] == 5 + 1 and est["fits_this_month"] is None


def test_totals_against_the_month_and_the_run_budget():
    store = eng.InMemoryStore()
    store.record_calls(430)
    est = eng.estimate_marketcheck({FORD: 30}, CFG, store, listing_counts={FORD: 600})
    assert est["calls_this_month"] == 430 and est["monthly_cap"] == 450
    assert est["calls_left_this_month"] == 20 and est["total_calls"] == 31
    assert est["fits_this_month"] is False and est["fits_run_budget"] is True
    assert est["run_budget"] == 300


def test_chosen_route_is_what_run_scan_executes():
    from conftest import FakeMarketCheck, FakeSession, rows_for, vdp, mc_config
    urls = [vdp(FORD, i) for i in range(12)]
    fake = FakeMarketCheck(urls, filler=400)                 # a big store: pulling it is dearer
    cfg = mc_config()
    blocked = eng.run_scan(rows_for(urls), config=cfg, marketcheck_domains=set(),
                           session_factory=lambda: FakeSession(blocked={FORD}))
    store = eng.InMemoryStore()
    est = eng.estimate_marketcheck(blocked.summary.blocked_vehicles, cfg, store,
                                   listing_counts={FORD: len(fake.inventory[FORD])})
    assert est["routes"] == {FORD: "vehicles"}
    eng.new_state()
    r = eng.run_scan(rows_for(urls), config=cfg, store=store,
                     session_factory=lambda: FakeSession(blocked={FORD}, marketcheck=fake),
                     marketcheck_domains=set(est["routes"]), marketcheck_routes=est["routes"])
    assert fake.calls == est["total_calls"] == 13 == r.summary.marketcheck.calls_used
    assert all("vin" in q or q.get("rows") == "1" for q in fake.log)


def test_probe_listing_counts_spends_one_call_a_store_and_obeys_the_monthly_cap():
    from conftest import FakeSession, vdp
    urls = [vdp(FORD, i) for i in range(30)] + [vdp(MOTORS, i) for i in range(12)]
    fake = FakeMarketCheck(urls)
    store = eng.InMemoryStore()
    got = eng.probe_listing_counts([FORD, MOTORS], CFG, store,
                                   session_factory=lambda: FakeSession(marketcheck=fake), app="t")
    assert got["status"] == "ran" and got["calls_used"] == 2 and fake.calls == 2
    assert set(got["counts"]) == {FORD, MOTORS} and all(n > 0 for n in got["counts"].values())
    assert store.calls_this_month() == 2
    # at the cap: nothing is sent
    store.record_calls(448)
    again = eng.probe_listing_counts([FORD], CFG, store,
                                     session_factory=lambda: FakeSession(marketcheck=fake))
    assert again["stop_reason"] == "monthly" and again["calls_used"] == 0 and fake.calls == 2
    assert eng.probe_listing_counts([FORD], eng.EngineConfig(), store)["status"] == "no_key"
