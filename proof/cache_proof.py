"""Cache and budget behaviour of the engine, on the recorded export with the
fake MarketCheck and one store shared across runs.

    python proof/cache_proof.py --export <xlsx|csv> --cassette <dir> --out <cache_proof.json>

No live network: pages replay from the cassette. Writes numbers only; the
caller decides where they go (they name real domains, so outside the repo).
"""
import argparse
import datetime
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--export", required=True)
    ap.add_argument("--cassette", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--stop-budget", type=int, default=40)
    a = ap.parse_args()

    import auto_analyst_engine as eng
    import auto_analyst_engine.marketcheck as mcmod
    from cassette import Cassette
    from drive_app import load_page_visits
    from fake_marketcheck import FakeMarketCheck

    mcmod.time.sleep = lambda s: None            # the governor's pacing; nothing real to pace
    df = load_page_visits(a.export)
    fake = FakeMarketCheck(df["Page Url"].tolist())
    cas = Cassette(a.cassette)
    cas.handlers.append((fake.is_marketcheck, fake.handle))
    cas.install("replay")

    eng.new_state()
    rows = eng.prepare_page_visits(df).rows
    pages = {}                                   # page-result cache shared by every run below
    now = [datetime.datetime(2026, 12, 1, 12, 0, tzinfo=datetime.timezone.utc)]
    clock = lambda: now[0]

    def config(**kw):
        base = dict(marketcheck_key="fake-key-for-the-proof", budget=5000, monthly_cap=0,
                    blocked_domain_breaker=None, per_domain_min_gap_seconds=0.0)
        base.update(kw)
        return eng.EngineConfig(**base)

    def run(store, cfg, **kw):
        eng.new_state()
        before = fake.calls
        r = eng.run_scan(rows, config=cfg, store=store, page_cache=pages, clock=clock,
                         app="cache-proof", **kw)
        m = r.summary.marketcheck
        errors = int(r.df["Sold_Status"].astype(str).str.startswith("ERROR").sum())
        return r, {"marketcheck_calls": fake.calls - before, "calls_used_reported": m.calls_used,
                   "cache_hits": m.cache_hits, "resolved": m.resolved, "leftover": m.leftover,
                   "stop_reason": m.stop_reason, "passes": m.passes,
                   "calls_by_domain": m.calls_by_domain,
                   "pages_fetched": r.summary.pages_fetched,
                   "pages_from_cache": r.summary.pages_from_cache,
                   "unverified_rows": errors, "ledger_month_total": store.calls_this_month(),
                   "store_errors": m.store_errors}

    def statuses(r):
        return dict(zip(r.df["Page Url"], r.df["Sold_Status"]))

    def known(store):
        recs = store.inventory
        return {"domains": len(recs),
                "active_vins": sum(len(x["active"]) for x in recs.values()),
                "sold_vins": sum(len(x["sold"]) for x in recs.values()),
                "complete_pulls": sum(1 for x in recs.values() if x["complete_at"])}

    out = {}
    # ---- 1. the same input twice against one store ----
    store = eng.InMemoryStore(clock=clock)
    r1, o1 = run(store, config())
    r2, o2 = run(store, config())
    out["twice"] = {"blocked_domains": r1.summary.blocked_domains,
                    "first_run": o1, "second_run": o2, "store_after": known(store),
                    "second_run_zero_calls": o2["marketcheck_calls"] == 0,
                    "same_statuses": statuses(r1) == statuses(r2)}
    full = statuses(r1)

    # ---- 2. the estimate, and running the routes it chose ----
    listing_counts = {d: len(fake.inventory.get(d, [])) for d in r1.summary.blocked_domains}
    est = eng.estimate_marketcheck(r1.summary.blocked_vehicles, config(), eng.InMemoryStore(),
                                   listing_counts=listing_counts)
    store_e = eng.InMemoryStore(clock=clock)
    r_e, o_e = run(store_e, config(), marketcheck_routes=est["routes"])
    out["estimate"] = {"per_store": est["stores"], "routes": est["routes"],
                       "estimated_total_calls": est["total_calls"], "actual": o_e,
                       "unknown_listing_counts": eng.estimate_marketcheck(
                           r1.summary.blocked_vehicles, config(), eng.InMemoryStore())["stores"]}

    # ---- 3. the governor stops on budget part-way ----
    s = eng.InMemoryStore(clock=clock)
    ra, oa = run(s, config(budget=a.stop_budget, auto_continue=0))
    learned = known(s)
    finished = sorted(d for d, rec in s.inventory.items() if rec["complete_at"])
    rb, ob = run(s, config())
    st_a, st_b = statuses(ra), statuses(rb)
    kept = sum(1 for u, v in st_a.items() if not str(v).startswith("ERROR") and st_b[u] == v)
    out["budget_stop"] = {
        "budget": a.stop_budget, "stopped_run": oa, "store_after_stop": learned,
        "dealers_finished_before_the_stop": finished,
        "next_run": ob, "store_after_next": known(s),
        "next_run_spent_nothing_on_finished_dealers":
            not (set(finished) & set(ob["calls_by_domain"])),
        "next_run_served_the_stopped_runs_answers_from_cache": ob["cache_hits"] >= oa["resolved"] > 0,
        "answers_from_stopped_run_unchanged": kept,
        "next_run_spent_less_than_a_cold_run": ob["marketcheck_calls"] < o1["marketcheck_calls"],
        "stopped_plus_next_calls": oa["marketcheck_calls"] + ob["marketcheck_calls"],
        "cold_run_calls": o1["marketcheck_calls"],
        "next_run_matches_a_cold_run": st_b == full}

    # ---- 4. expiry: sold stays, active is re-checked ----
    s = eng.InMemoryStore(clock=clock)
    rx, ox = run(s, config())
    blocked_urls = {u for u, v in statuses(rx).items()
                    if any(d in u for d in r1.summary.blocked_domains)}
    sx = statuses(rx)
    n_sold = sum(1 for u in blocked_urls if str(sx[u]).startswith("SOLD (Not in Market"))
    n_active = sum(1 for u in blocked_urls if sx[u] == "Available")
    now[0] += datetime.timedelta(days=8)                 # past cache_days = 7
    ry, oy = run(s, config())
    now[0] -= datetime.timedelta(days=8)
    out["expiry"] = {"cache_days": 7, "days_later": 8, "first_run": ox,
                     "viewed_vehicles_sold": n_sold, "viewed_vehicles_active": n_active,
                     "later_run": oy,
                     "sold_served_from_cache_after_expiry": oy["cache_hits"] == n_sold,
                     "active_rechecked_live": oy["marketcheck_calls"] > 0
                                              and oy["resolved"] - oy["cache_hits"] == n_active,
                     "same_statuses": statuses(rx) == statuses(ry)}

    out["cassette_misses"] = len(set(cas.misses))
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1)
    print(json.dumps({k: v for k, v in out.items() if k != "estimate"}, indent=1)[:3000])


if __name__ == "__main__":
    main()
